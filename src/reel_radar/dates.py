"""Dates not to miss (2 Dec 2026): application deadlines, events, offer ends, releases.

- The model only copies a date the reel states, with the exact words (quote). Code then checks it:
  a real calendar day, a sane year, and whether the quote really appears in the caption/transcript.
  A date read from the screen cannot be checked that way, so it is marked "Kontrol et" instead of dropped.
- A date without a year gets one from code: the first such day on/after the reel was sent.
- Reminders come from code too: the Notion "Tarihler" table is read once a day and a Windows popup
  lists what is 7 days, 1 day or 0 days away. Rows marked "Yapıldı" are skipped.
"""
import json
import os
import re
from datetime import date, timedelta
from pathlib import Path

from pydantic import BaseModel, Field, field_validator

from .schema import Deadline, ReelAnalysis

KIND_TR = {"basvuru": "Başvuru", "etkinlik": "Etkinlik", "indirim": "İndirim / kampanya", "cikis": "Çıkış",
           "diger": "Diğer"}
_MONTHS = ("ocak|şubat|subat|mart|nisan|mayıs|mayis|haziran|temmuz|ağustos|agustos|eylül|eylul|ekim|kasım|"
           "kasim|aralık|aralik|january|february|march|april|may|june|july|august|september|october|"
           "november|december")
# Cheap filter before spending a model request on an old reel: a deadline word or a written date.
# "5.2" (a version number) does not match; "29.01.2027" and "29 Ocak" do.
HINT = re.compile(r"son ba[sş]vuru|ba[sş]vuru|deadline|apply|kay[ıi]t ol|son g[üu]n|"
                  r"\b\d{1,2}[./]\d{1,2}[./](?:\d{4}|\d{2})\b|\b\d{1,2}\s*(?:" + _MONTHS + r")\b", re.IGNORECASE)
PAST_GRACE_DAYS = 14   # "29 Ocak" in a reel sent on 5 Feb is last month's date, not next year's
REMIND_DAYS = (7, 1, 0)
STATE_FILE = ".reminded.json"
DONE_STATES = {"Yapıldı", "Geçti", "İlgilenmiyorum"}


def _day(s: str) -> date | None:
    try:
        return date.fromisoformat((s or "")[:10])
    except ValueError:
        return None


def resolve(raw: str, sent_at: str = "", today: date | None = None) -> date | None:
    """'2027-01-29' or '--01-29' -> a date, or None if it is not a real day or the year is implausible."""
    raw = (raw or "").strip()
    ref = _day(sent_at) or today or date.today()
    m = re.fullmatch(r"(\d{4})-(\d{1,2})-(\d{1,2})", raw)
    if m:
        y, mo, d = map(int, m.groups())
        if not ref.year - 1 <= y <= ref.year + 2:
            return None
        try:
            return date(y, mo, d)
        except ValueError:
            return None
    m = re.fullmatch(r"-{0,2}(\d{1,2})-(\d{1,2})", raw)
    if m:
        mo, d = map(int, m.groups())
        for y in (ref.year, ref.year + 1):
            try:
                dt = date(y, mo, d)
            except ValueError:
                continue  # 29 Feb in a non-leap year: try the next year
            if dt >= ref - timedelta(days=PAST_GRACE_DAYS):
                return dt
    return None


def _norm(s: str) -> str:
    s = (s or "").replace("İ", "i").replace("I", "ı").lower()
    return " ".join(re.sub(r"[^\w]+", " ", s).split())


def found_in_source(quote: str, *texts: str) -> bool:
    q = _norm(quote)
    return len(q) >= 4 and any(q in _norm(t) for t in texts if t)


def checked(r: ReelAnalysis, sent_at: str = "", caption: str = "", today: date | None = None) -> list[dict]:
    """The model's deadlines after the code checks: [{what, date, kind, quote, found}], no duplicates."""
    out, seen = [], set()
    for d in r.deadlines:
        dt = resolve(d.date, sent_at, today)
        if dt is None or not d.what.strip() or (d.what.strip().lower(), dt) in seen:
            continue
        seen.add((d.what.strip().lower(), dt))
        out.append({"what": d.what.strip(), "date": dt, "kind": d.kind, "quote": d.quote.strip(),
                    "found": found_in_source(d.quote, caption, r.transcript or "")})
    return out


# --- old reels: one small text-only request, only when the text looks like it has a date ---------------

PROMPT = """Find dates the owner of a saved Instagram reel should not miss: application or registration
deadlines, event/exam days, offer or discount ends, release dates. Use ONLY dates written in the text
below; never compute one ("next week", "in 3 days" are not dates). Version numbers ("Opus 5.5") and dates
of past news are not deadlines. Return ONE JSON object: {"deadlines": [{"what": short Turkish description,
"date": "YYYY-MM-DD" or "--MM-DD" if no year, "kind": "basvuru|etkinlik|indirim|cikis|diger",
"quote": the exact words that give the date}]}. Empty list if there is none.

Title: <<TITLE>>
Caption: <<CAPTION>>
Transcript: <<TRANSCRIPT>>
"""


class DatesOut(BaseModel):
    deadlines: list[Deadline] = Field(default_factory=list)

    @field_validator("deadlines", mode="before")
    @classmethod
    def _none(cls, v):
        return [] if v is None else v


def has_hint(r: ReelAnalysis, caption: str = "") -> bool:
    return bool(HINT.search(" ".join([caption or "", r.transcript or "", r.summary or ""])))


def extract(r: ReelAnalysis, caption: str, chain) -> tuple[list[Deadline], str]:
    """Ask the chain (text only). Raises ProviderError when every provider fails."""
    from .providers import ProviderError, one_line
    prompt = (PROMPT.replace("<<TITLE>>", r.title or "").replace("<<CAPTION>>", caption or "(yok)")
              .replace("<<TRANSCRIPT>>", (r.transcript or "(yok)")[:6000]))
    errors = []
    for p in chain:
        try:
            return DatesOut.model_validate_json(p.complete(prompt)).deadlines, p.name
        except (ProviderError, ValueError) as exc:
            errors.append(f"  {p.name}: {one_line(exc)[:300]}")
    raise ProviderError("all providers failed:\n" + "\n".join(errors))


# --- reminders ---------------------------------------------------------------------------------------

def due(rows: list[dict], today: date, sent: set[str]) -> list[tuple[list[str], str]]:
    """rows: [{id, what, date, status}] from Notion. Returns [(state keys, message line)] not yet sent.
    One reminder per threshold: 7 days before, 1 day before, on the day."""
    out = []
    for row in sorted(rows, key=lambda x: x["date"] or ""):
        dt = _day(row.get("date"))
        if dt is None or row.get("status") in DONE_STATES:
            continue
        left = (dt - today).days
        hits = [t for t in REMIND_DAYS if 0 <= left <= t]
        if not hits:
            continue
        keys = [f"{row['id']}:{t}" for t in hits]
        if f"{row['id']}:{min(hits)}" in sent:
            continue
        when = "BUGÜN" if left == 0 else ("yarın" if left == 1 else f"{left} gün kaldı")
        out.append((keys, f"{row['what']} — {when} ({dt.strftime('%d.%m')})"))
    return out


def remind(fetch, data_dir: Path, today: date | None = None, alert=None) -> list[str]:
    """fetch(start, end) -> Notion rows. Shows one popup with everything due; remembers what was shown."""
    from .token_check import notify
    alert = alert or notify
    today = today or date.today()
    state_path = data_dir / STATE_FILE
    try:
        sent = set(json.loads(state_path.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        sent = set()
    items = due(fetch(today, today + timedelta(days=max(REMIND_DAYS))), today, sent)
    if not items:
        return []
    lines = [line for _, line in items]
    alert("Reel Radar: yaklaşan tarih", "\n".join(lines)[:250])
    (data_dir / "YAKLASAN_TARIHLER.txt").write_text(
        f"{today.isoformat()} yaklaşan tarihler (Notion > Reel Radar > Tarihler):\n" + "\n".join(lines) + "\n",
        encoding="utf-8")
    for keys, _ in items:
        sent.update(keys)
    data_dir.mkdir(parents=True, exist_ok=True)
    state_path.write_text(json.dumps(sorted(sent)), encoding="utf-8")
    return lines


def notion_enabled() -> bool:
    return bool(os.environ.get("NOTION_DS_TARIHLER"))
