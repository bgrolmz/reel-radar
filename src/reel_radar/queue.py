"""SQLite work queue: every reel link becomes one row; processing is resumable and never repeats work.

Why: free LLM quota is ~50 requests/day, history can be hundreds of reels, and runs can crash.
A row moves: pending -> done | failed (retried up to MAX_ATTEMPTS) | skipped (e.g. photo post).
"""
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

DEFAULT_DB = Path("data/reel_radar.db")
MAX_ATTEMPTS = 3

SCHEMA = """
CREATE TABLE IF NOT EXISTS reels (
    shortcode   TEXT PRIMARY KEY,          -- id in the reel URL; same reel sent twice -> one row
    url         TEXT NOT NULL,
    note        TEXT DEFAULT '',           -- owner's note under the reel
    sender      TEXT DEFAULT '',           -- which account sent it
    sent_at     TEXT DEFAULT '',           -- when it was sent (ISO), if known
    times_sent  INTEGER DEFAULT 1,
    status      TEXT DEFAULT 'pending',    -- pending | done | failed | skipped
    attempts    INTEGER DEFAULT 0,
    provider    TEXT,
    result_json TEXT,
    enrich_json TEXT,
    error       TEXT,
    notion_page TEXT,                      -- Notion page id after writing
    updated_at  TEXT
);
"""


def shortcode(url: str) -> str:
    """https://www.instagram.com/reel/ABC123/?x=1 -> ABC123 (also /p/ and /reels/)."""
    parts = [p for p in url.split("?")[0].split("/") if p]
    for marker in ("reel", "reels", "p", "tv"):
        if marker in parts and parts.index(marker) + 1 < len(parts):
            return parts[parts.index(marker) + 1]
    raise ValueError(f"not an Instagram post/reel URL: {url}")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def connect(path: Path = DEFAULT_DB) -> sqlite3.Connection:
    path = Path(path)
    if str(path) != ":memory:":
        path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(path))
    con.row_factory = sqlite3.Row
    con.executescript(SCHEMA)
    cols = {r["name"] for r in con.execute("PRAGMA table_info(reels)")}
    if "caption" not in cols:  # added for webhook reels (caption comes with the event, not from yt-dlp)
        con.execute("ALTER TABLE reels ADD COLUMN caption TEXT DEFAULT ''")
        con.commit()
    return con


def add(con, url: str, note: str = "", sender: str = "", sent_at: str = "",
        code: str | None = None, caption: str = "") -> bool:
    """Insert a reel; if it is already queued, count the repeat and keep the longer note. Returns True if new.

    `code` is given for webhook reels whose URL is a direct video link (no shortcode inside)."""
    code = code or shortcode(url)
    row = con.execute("SELECT note FROM reels WHERE shortcode=?", (code,)).fetchone()
    if row is None:
        con.execute(
            "INSERT INTO reels (shortcode, url, note, sender, sent_at, caption, updated_at) VALUES (?,?,?,?,?,?,?)",
            (code, url, note or "", sender, sent_at, caption or "", _now()),
        )
        con.commit()
        return True
    new_note = note if len(note or "") > len(row["note"] or "") else row["note"]
    con.execute("UPDATE reels SET times_sent = times_sent + 1, note=?, updated_at=? WHERE shortcode=?",
                (new_note, _now(), code))
    con.commit()
    return False


def next_batch(con, limit: int, source: str = "ig") -> list[sqlite3.Row]:
    """source 'ig' = Instagram reels, 'x' = X bookmarks (separate, lower-priority lane; see x_source.py)."""
    lane = "url LIKE 'https://x.com/%'" if source == "x" else "url NOT LIKE 'https://x.com/%'"
    return con.execute(
        f"SELECT * FROM reels WHERE (status='pending' OR (status='failed' AND attempts < ?)) AND {lane} "
        # Live reels (sender "label:user", from the radar account) jump ahead of the history backlog;
        # within each group newest first, and rows without a date (photo posts from the DM scrape) sort last.
        "ORDER BY CASE WHEN sender LIKE '%:%' THEN 0 ELSE 1 END, attempts, sent_at = '', sent_at DESC, rowid "
        "LIMIT ?",
        (MAX_ATTEMPTS, limit),
    ).fetchall()


def mark_done(con, code: str, provider: str, result: dict, enrich: dict | None = None):
    con.execute(
        "UPDATE reels SET status='done', attempts=attempts+1, provider=?, result_json=?, enrich_json=?, "
        "error=NULL, updated_at=? WHERE shortcode=?",
        (provider, json.dumps(result, ensure_ascii=False),
         json.dumps(enrich, ensure_ascii=False) if enrich is not None else None, _now(), code),
    )
    con.commit()


def mark_failed(con, code: str, error: str, skip: bool = False):
    con.execute(
        "UPDATE reels SET status=?, attempts=attempts+1, error=?, updated_at=? WHERE shortcode=?",
        ("skipped" if skip else "failed", error[:1000], _now(), code),
    )
    con.commit()


def set_notion_page(con, code: str, page_id: str):
    con.execute("UPDATE reels SET notion_page=?, updated_at=? WHERE shortcode=?", (page_id, _now(), code))
    con.commit()


def stats(con) -> dict[str, int]:
    return {r["status"]: r["n"] for r in con.execute("SELECT status, COUNT(*) n FROM reels GROUP BY status")}
