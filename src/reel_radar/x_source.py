"""X (Twitter) bookmarks as a second, lower-priority source (3 Dec 2026).

Claude in Chrome reads each bookmark (tweet text, the quoted tweet or X article it points to, outside links)
and saves JSON files into Desktop\\X_Kaydedilenler. `ximport` puts them in the same queue as reels with the
code "x_<tweet id>"; `run --source x` analyses them from text only (no download, no Whisper).
Instagram stays first: the tick runs at most one X item after the reels.
"""
import json
import re
from pathlib import Path

from . import queue as q

URL_PREFIX = "https://x.com/"
SENDER = "x"          # no "label:" part, so it never jumps ahead of live Instagram reels
MAX_CHARS = 20000     # long X articles (75k chars seen) are cut; a longer prompt times out on free models
VIDEO_ONLY_NOTE = ("[Bu X gönderisinin asıl içeriği bir video; video izlenmedi. Yalnızca aşağıdaki metne göre yaz, "
                   "videoda ne olduğunu tahmin etme.]\n")


def is_x(url: str) -> bool:
    return (url or "").startswith(URL_PREFIX)


def code_for(url: str) -> str:
    m = re.search(r"/status/(\d+)", url or "")
    if not m:
        raise ValueError(f"not an X post link: {url}")
    return f"x_{m.group(1)}"


def compose(item: dict) -> str:
    """One text for the model: the post, what it quotes (often the real content: an X article), links."""
    parts = []
    text = (item.get("text") or "").strip()
    quote = item.get("quote") or {}
    qtext = (quote.get("text") or "").strip()
    if item.get("video") and len(text) < 200 and not qtext:
        parts.append(VIDEO_ONLY_NOTE.strip())
    parts.append(f"X gönderisi ({item.get('user') or 'yazar bilinmiyor'}):\n{text or '(metin yok)'}")
    if qtext:
        kind = "X makalesi" if quote.get("kind") == "makale" else "alıntılanan gönderi"
        parts.append(f"Gönderinin bağladığı {kind} ({quote.get('url', '')}):\n{qtext}")
    links = [u for u in item.get("links") or [] if u]
    if links:
        parts.append("Gönderideki linkler:\n" + "\n".join(links))
    out = "\n\n".join(parts)
    if len(out) > MAX_CHARS:
        out = out[:MAX_CHARS].rsplit(" ", 1)[0] + f"\n… [metin kısaltıldı: ilk {MAX_CHARS} / {len(out)} karakter]"
    return out


def import_items(con, items: list[dict]) -> tuple[int, int]:
    """Queue X items; returns (new, repeats). Items without text (only a link from the first scan) are skipped."""
    new = dup = 0
    for it in items:
        if not (it.get("text") or (it.get("quote") or {}).get("text")):
            continue
        if q.add(con, it["url"], sender=SENDER, sent_at=it.get("date") or "", code=code_for(it["url"]),
                 caption=compose(it)):
            new += 1
        else:
            dup += 1
    return new, dup


def import_files(con, paths: list[Path]) -> tuple[int, int]:
    new = dup = 0
    for p in paths:
        n, d = import_items(con, json.loads(Path(p).read_text(encoding="utf-8")))
        new, dup = new + n, dup + d
    return new, dup
