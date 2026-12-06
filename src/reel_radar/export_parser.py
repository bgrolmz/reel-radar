"""Instagram "Download your information" (JSON, Messages) -> queue lines for `pipeline import`.

Export layout: .../messages/inbox/<thread>/message_1.json (message_2.json ...), each with
{"participants": [{"name": ...}], "messages": [{"sender_name", "timestamp_ms", "content"?, "share"?: {"link"}}]}.
Instagram writes UTF-8 text as latin-1 escapes ("Ã¼" for "ü"); fix_text() repairs that.

A text message sent by the same person within NOTE_WINDOW after a reel (and before their next reel)
is treated as the note for that reel.

    python -m reel_radar.export_parser <export.zip or folder> --with "Display Name" out.jsonl
"""
import argparse
import json
import re
import sys
import zipfile
from datetime import datetime, timezone
from pathlib import Path

NOTE_WINDOW_MS = 10 * 60 * 1000
REEL_URL = re.compile(r"https?://(?:www\.)?instagram\.com/(?:reel|reels|p|tv)/[\w-]+", re.I)


def fix_text(s: str | None) -> str:
    if not s:
        return ""
    try:
        return s.encode("latin-1").decode("utf-8")
    except (UnicodeEncodeError, UnicodeDecodeError):
        return s


def _iter_thread_files(src: Path):
    """Yield (path_inside, json_dict) for every message_N.json in a zip or folder."""
    if src.is_file() and src.suffix == ".zip":
        with zipfile.ZipFile(src) as z:
            for n in z.namelist():
                if re.search(r"messages/inbox/[^/]+/message_\d+\.json$", n):
                    yield n, json.loads(z.read(n).decode("utf-8"))
    else:
        for p in src.rglob("message_*.json"):
            if "inbox" in p.parts:
                yield str(p), json.loads(p.read_text(encoding="utf-8"))


def find_thread(src: Path, other: str) -> list[dict]:
    """All messages (oldest first) of the 1:1 thread whose participants include `other` (display name)."""
    msgs, want = [], other.strip().lower()
    for _, data in _iter_thread_files(src):
        names = {fix_text(p.get("name", "")).strip().lower() for p in data.get("participants", [])}
        if want in names and len(names) <= 2:
            msgs += data.get("messages", [])
    return sorted(msgs, key=lambda m: m.get("timestamp_ms", 0))


def extract_reels(messages: list[dict]) -> list[dict]:
    out, last_by_sender = [], {}
    for m in messages:
        sender = fix_text(m.get("sender_name", ""))
        ts = m.get("timestamp_ms", 0)
        link = (m.get("share") or {}).get("link") or ""
        content = fix_text(m.get("content"))
        found = REEL_URL.search(link) or REEL_URL.search(content)
        if found:
            rec = {"url": found.group(0), "note": "", "sender": sender,
                   "sent_at": datetime.fromtimestamp(ts / 1000, tz=timezone.utc).isoformat(timespec="seconds"),
                   "_ts": ts}
            # a share's own text (rare) counts as a note
            share_text = fix_text((m.get("share") or {}).get("share_text"))
            if share_text and not REEL_URL.search(share_text):
                rec["note"] = share_text
            out.append(rec)
            last_by_sender[sender] = rec
        elif content and sender in last_by_sender:
            rec = last_by_sender[sender]
            if ts - rec["_ts"] <= NOTE_WINDOW_MS and "sent you" not in content.lower():
                rec["note"] = (rec["note"] + " " + content).strip()
            last_by_sender.pop(sender, None)  # only the first text right after the reel
    for r in out:
        r.pop("_ts")
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="reel_radar.export_parser")
    ap.add_argument("src", type=Path, help="export .zip or unzipped folder")
    ap.add_argument("--with", dest="other", required=True, help="the other person's display name in the export")
    ap.add_argument("out", type=Path)
    args = ap.parse_args(argv)
    reels = extract_reels(find_thread(args.src, args.other))
    with args.out.open("w", encoding="utf-8") as f:
        for r in reels:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    print(f"{len(reels)} reels, {sum(1 for r in reels if r['note'])} with notes -> {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
