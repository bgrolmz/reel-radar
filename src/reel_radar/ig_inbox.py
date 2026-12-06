"""Read the radar Creator account's DMs through the official Instagram Graph API and queue shared reels.

Why polling (not webhooks): no public server is needed; a scheduled `pipeline poll` every 15-30 min is enough.

Flow: conversations -> messages (oldest first) -> reel links + the sender's first text right after (the note)
-> allow-list check by username -> queue.add(sender="label:username").
Privacy: only allow-listed senders are queued; everything else is only counted. Whether a note may reach
the LLM is decided later in the pipeline from the sender label (only "ben" notes go to the LLM).
"""
import json
import re
import sqlite3
from datetime import datetime, timedelta, timezone

import httpx

from . import queue as q

GRAPH = "https://graph.facebook.com/v24.0"
REEL_URL = re.compile(r"https?://(?:www\.)?instagram\.com/(?:reel|reels|p|tv)/[A-Za-z0-9_-]+/?")
NOTE_WINDOW = timedelta(minutes=10)
FIELDS_FULL = "id,created_time,from,message,attachments,shares"
FIELDS_MIN = "id,created_time,from,message,attachments"

SEEN_SCHEMA = "CREATE TABLE IF NOT EXISTS ig_seen (msg_id TEXT PRIMARY KEY, seen_at TEXT)"


class InboxError(RuntimeError):
    pass


def parse_senders(spec: str) -> dict[str, str]:
    """'owner.account=ben, second.account=ben, deniz_x=deniz' -> {username: label}. Usernames lower-cased."""
    out = {}
    for part in (spec or "").split(","):
        if "=" in part:
            user, label = part.split("=", 1)
            if user.strip() and label.strip():
                out[user.strip().lstrip("@").lower()] = label.strip().lower()
    return out


def _time(s: str) -> datetime:
    # Graph returns e.g. 2026-11-29T11:42:10+0000
    return datetime.strptime(s, "%Y-%m-%dT%H:%M:%S%z")


def links_in(msg: dict) -> list[str]:
    """Every instagram post/reel URL anywhere in the message (text, shares, attachments)."""
    blob = json.dumps({k: v for k, v in msg.items() if k != "from"}, ensure_ascii=False).replace("\\/", "/")
    seen, out = set(), []
    for m in REEL_URL.finditer(blob):
        code = q.shortcode(m.group(0))
        if code not in seen:
            seen.add(code)
            out.append(m.group(0))
    return out


def messages_to_items(messages: list[dict], senders: dict[str, str], own: str) -> tuple[list[dict], int]:
    """messages oldest-first -> ([{url, note, sender, sent_at}], ignored_count).

    A note is the same sender's first text message within 10 minutes after the reel."""
    items, ignored, last = [], 0, {}
    own = (own or "").lower()
    for m in messages:
        user = ((m.get("from") or {}).get("username") or "").lower()
        if not user or user == own:
            continue
        label = senders.get(user)
        links = links_in(m)
        text = (m.get("message") or "").strip()
        if label is None:
            ignored += 1 if links else 0
            continue
        t = _time(m["created_time"])
        if links:
            recs = [{"url": u, "note": "", "sender": f"{label}:{user}",
                     "sent_at": t.astimezone(timezone.utc).isoformat(timespec="seconds")} for u in links]
            if text and not REEL_URL.search(text):
                for r in recs:
                    r["note"] = text
            items.extend(recs)
            last[user] = (t, recs)
        elif text and user in last:
            t0, recs = last.pop(user)
            if t - t0 <= NOTE_WINDOW:
                for r in recs:
                    r["note"] = (r["note"] + " " + text).strip()
    return items, ignored


class GraphClient:
    def __init__(self, token: str, http: httpx.Client | None = None):
        if not token:
            raise InboxError("INSTAGRAM_TOKEN missing in .env")
        self.token = token
        self.http = http or httpx.Client(timeout=30)

    def _get(self, url: str, params: dict | None = None) -> dict:
        p = dict(params or {})
        if "access_token=" not in url:
            p["access_token"] = self.token
        # params=None, not {}: httpx replaces the URL's own query with `params`, so an empty dict silently
        # dropped the paging cursor and token from "next" links (500 on page 2, found 2 Dec 2026)
        r = self.http.get(url if url.startswith("http") else f"{GRAPH}/{url}", params=p or None)
        data = r.json()
        if r.status_code != 200 or "error" in data:
            err = data.get("error", {})
            raise InboxError(f"Graph API {r.status_code}: {err.get('message', data)} (code {err.get('code')})")
        return data

    def _paged(self, path: str, params: dict, max_pages: int = 20) -> list[dict]:
        out, data = [], self._get(path, params)
        for _ in range(max_pages):
            out.extend(data.get("data", []))
            nxt = (data.get("paging") or {}).get("next")
            if not nxt:
                break
            try:
                data = self._get(nxt)
            except InboxError as exc:
                # Pages run newest -> oldest: if an older page fails, the newest messages still count.
                print(f"warning: stopped paging {path} after {len(out)} items: {str(exc)[:120]}")
                break
        return out

    def conversations(self, ig_id: str) -> list[dict]:
        return self._paged(f"{ig_id}/conversations", {"platform": "instagram", "fields": "id,updated_time"})

    def messages(self, conv_id: str) -> list[dict]:
        """All messages of a conversation, oldest first."""
        try:
            msgs = self._paged(f"{conv_id}/messages", {"fields": FIELDS_FULL})
        except InboxError as exc:
            if "(code 100)" not in str(exc):
                raise
            msgs = self._paged(f"{conv_id}/messages", {"fields": FIELDS_MIN})
        return sorted(msgs, key=lambda m: m["created_time"])

    def username(self, ig_id: str) -> str:
        return self._get(ig_id, {"fields": "username"}).get("username", "")


def poll(con: sqlite3.Connection, client: GraphClient, ig_id: str, senders: dict[str, str],
         now: datetime | None = None) -> dict:
    """Queue new reels from all conversations. Messages younger than the note window wait for the next poll,
    so a reel and its note are always read together. Returns counts."""
    con.execute(SEEN_SCHEMA)
    now = now or datetime.now(timezone.utc)
    own = client.username(ig_id)
    stats = {"conversations": 0, "new": 0, "repeats": 0, "ignored": 0, "waiting": 0}
    for conv in client.conversations(ig_id):
        stats["conversations"] += 1
        msgs = client.messages(conv["id"])
        settled, fresh = [], 0
        for m in msgs:
            if now - _time(m["created_time"]) < NOTE_WINDOW:
                fresh += 1
            else:
                settled.append(m)
        stats["waiting"] += fresh
        unseen = {m["id"] for m in settled
                  if not con.execute("SELECT 1 FROM ig_seen WHERE msg_id=?", (m["id"],)).fetchone()}
        if not unseen:
            continue
        # build items from all settled messages (so a note can follow an already-seen reel), keep only new ones
        items, ignored = messages_to_items(settled, senders, own)
        new_reel_msgs = {m["id"] for m in settled if m["id"] in unseen and links_in(m)}
        new_urls = {u for m in settled if m["id"] in new_reel_msgs for u in links_in(m)}
        stats["ignored"] += ignored if new_reel_msgs else 0
        for it in items:
            if it["url"] in new_urls:
                if q.add(con, it["url"], it["note"], it["sender"], it["sent_at"]):
                    stats["new"] += 1
                else:
                    stats["repeats"] += 1
        con.executemany("INSERT OR IGNORE INTO ig_seen VALUES (?, ?)",
                        [(i, now.isoformat(timespec="seconds")) for i in unseen])
        con.commit()
    return stats
