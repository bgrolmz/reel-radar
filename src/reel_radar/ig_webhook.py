"""Collect reels that Meta pushed to the webhook mailbox (Cloudflare Worker, see webhook/worker.js).

Why: shared reels (share button) come through the Conversations API as `is_unsupported` with no content;
Meta delivers them only as webhook events (attachment type `ig_reel`).

Flow: GET /events -> parse messaging events -> sender IGSID -> username (Graph, cached) -> allow-list
-> reel + the sender's first text within 10 min (note) -> queue.add -> POST /ack.
Events younger than the note window stay in the mailbox for the next pull, so reel and note are read together.
"""
import json
import sqlite3
from datetime import datetime, timedelta, timezone

import httpx

from pathlib import Path

from . import queue as q
from .download import DownloadError, download_direct, is_direct_video
from .ig_inbox import NOTE_WINDOW, REEL_URL, GraphClient

REEL_TYPES = {"ig_reel", "reel", "ig_post"}  # share button sends reels as ig_post (seen 29 Nov 2026)
USERS_SCHEMA = "CREATE TABLE IF NOT EXISTS ig_users (igsid TEXT PRIMARY KEY, username TEXT)"


class Mailbox:
    def __init__(self, base_url: str, pull_token: str, http: httpx.Client | None = None):
        if not base_url or not pull_token:
            raise RuntimeError("WEBHOOK_URL / WEBHOOK_PULL_TOKEN missing in .env")
        self.base = base_url.rstrip("/")
        self.headers = {"Authorization": f"Bearer {pull_token}"}
        self.http = http or httpx.Client(timeout=30)

    def events(self) -> list[dict]:
        r = self.http.get(f"{self.base}/events", headers=self.headers)
        r.raise_for_status()
        return r.json()["events"]

    def ack(self, keys: list[str]) -> None:
        if keys:
            self.http.post(f"{self.base}/ack", headers=self.headers, json={"keys": keys}).raise_for_status()


def messaging_items(event_body: str) -> list[dict]:
    """Raw webhook body -> flat list of {mid, sender, recipient, ts, text, reels:[{url, title, code}]}."""
    out = []
    data = json.loads(event_body)
    for entry in data.get("entry", []):
        for m in entry.get("messaging", []):
            msg = m.get("message") or {}
            if not msg or msg.get("is_echo") or msg.get("is_deleted"):
                continue
            reels = []
            for att in msg.get("attachments") or []:
                p = att.get("payload") or {}
                url = p.get("url") or ""
                if att.get("type") in REEL_TYPES or REEL_URL.search(url):
                    link = REEL_URL.search(url)
                    if link:
                        reels.append({"url": link.group(0), "title": p.get("title") or "", "code": None})
                    elif url:
                        vid = p.get("reel_video_id") or p.get("ig_post_media_id") or msg.get("mid", "")[-12:]
                        reels.append({"url": url, "title": p.get("title") or "", "code": f"v{vid}"})
            text = (msg.get("text") or "").strip()
            for link in REEL_URL.finditer(text):  # pasted links also work
                reels.append({"url": link.group(0), "title": "", "code": None})
            out.append({"mid": msg.get("mid", ""), "sender": (m.get("sender") or {}).get("id", ""),
                        "ts": int(m.get("timestamp") or 0), "text": "" if REEL_URL.search(text) else text,
                        "reels": reels})
    return out


def username_of(con: sqlite3.Connection, graph: GraphClient, igsid: str) -> str:
    con.execute(USERS_SCHEMA)
    row = con.execute("SELECT username FROM ig_users WHERE igsid=?", (igsid,)).fetchone()
    if row:
        return row["username"]
    name = graph._get(igsid, {"fields": "username"}).get("username", "").lower()
    con.execute("INSERT OR REPLACE INTO ig_users VALUES (?, ?)", (igsid, name))
    con.commit()
    return name


def late_note(con, sender: str, ts_ms: int, text: str) -> bool:
    """A note whose reel was queued in an earlier pull: attach it if the reel is still pending."""
    row = con.execute("SELECT shortcode, note, sent_at FROM reels WHERE sender=? AND status='pending' "
                      "ORDER BY sent_at DESC LIMIT 1", (sender,)).fetchone()
    if not row or not row["sent_at"] or row["note"]:
        return False
    delta = ts_ms / 1000 - datetime.fromisoformat(row["sent_at"]).timestamp()
    if not 0 <= delta <= NOTE_WINDOW.total_seconds():
        return False
    con.execute("UPDATE reels SET note=? WHERE shortcode=?", (text, row["shortcode"]))
    con.commit()
    return True


def pull(con: sqlite3.Connection, box: Mailbox, graph: GraphClient, senders: dict[str, str],
         own_id: str = "", now: datetime | None = None, media_dir: Path | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    cutoff_ms = int((now - NOTE_WINDOW).timestamp() * 1000)
    events = box.events()
    msgs, keys_done = [], []
    for ev in events:
        items = messaging_items(ev["body"])
        if any(i["ts"] > cutoff_ms for i in items):
            continue  # too fresh: its note may still be coming
        msgs.extend(items)
        keys_done.append(ev["key"])
    msgs.sort(key=lambda m: m["ts"])
    stats = {"events": len(events), "new": 0, "repeats": 0, "ignored": 0, "waiting": len(events) - len(keys_done)}
    last = {}
    pending = []
    for m in msgs:
        if not m["sender"] or m["sender"] == own_id:
            continue
        user = username_of(con, graph, m["sender"])
        label = senders.get(user)
        if label is None:
            stats["ignored"] += len(m["reels"])
            continue
        if m["reels"]:
            sent = datetime.fromtimestamp(m["ts"] / 1000, tz=timezone.utc).isoformat(timespec="seconds")
            recs = [dict(r, note=m["text"], sender=f"{label}:{user}", sent_at=sent) for r in m["reels"]]
            pending.extend(recs)
            last[user] = (m["ts"], recs)
        elif m["text"] and user in last:
            t0, recs = last.pop(user)
            if m["ts"] - t0 <= NOTE_WINDOW / timedelta(milliseconds=1):
                for r in recs:
                    r["note"] = (r["note"] + " " + m["text"]).strip()
        elif m["text"]:
            late_note(con, f"{label}:{user}", m["ts"], m["text"])
    for r in pending:
        if media_dir is not None and is_direct_video(r["url"]):
            # CDN links expire within hours; keep a local copy so the reel survives a quota-limited day
            target = Path(media_dir) / f"{r['code']}.mp4"
            if not target.exists():
                try:
                    tmp = download_direct(r["url"], Path(media_dir) / "_tmp")
                    tmp.replace(target)
                except DownloadError as exc:
                    if "No video formats" in str(exc):
                        stats["photos"] = stats.get("photos", 0) + 1
                        continue
                    raise
            r["url"] = str(target)
        if q.add(con, r["url"], r["note"], r["sender"], r["sent_at"], code=r["code"], caption=r["title"]):
            stats["new"] += 1
        else:
            stats["repeats"] += 1
    box.ack(keys_done)  # only after the queue has them
    return stats
