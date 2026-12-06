"""Who a reel is for: decided by code from the sender's label and note, never by the LLM (2 Dec 2026).

- The owner's own reels -> "Buğra".
- A friend's reel -> the friend's label ("Deniz", "Ali"...), and also "Buğra" if the note names Buğra
  ("buğraya not: ...", "bugra bak").
- "beraber/birlikte izleriz", "#birlikte" from Buğra or Deniz -> also "Ortak": the list on the page shared
  with Deniz. Another friend's "beraber izleriz" means them and Buğra, so it never reaches Deniz's page.

Keyword matching keeps the rule that other people's text never reaches the LLM.
"""
import re

OWNER = "Buğra"
SHARED = "Ortak"
SHARED_LABELS = {"ben", "deniz"}  # the two people on the shared page

TO_OWNER = re.compile(r"\bbu[gğ]ra", re.IGNORECASE)
# "beraber izleriz", "birlikte bakalım", "beraber gidelim", "birlikte deneriz", or the tag "#birlikte"
TOGETHER = re.compile(r"#birlikte|\b(beraber|birlikte)\s+(izle|bak|git|gid|yap|dene|yiy|ye)", re.IGNORECASE)


def display_name(label: str) -> str:
    """'ben' -> 'Buğra'; 'deniz' -> 'Deniz' (Turkish-safe first capital)."""
    label = (label or "ben").strip().lower()
    if label == "ben":
        return OWNER
    first = {"i": "İ", "ı": "I"}.get(label[0], label[0].upper())
    return first + label[1:]


def audiences(label: str, note: str = "") -> list[str]:
    note = note or ""
    out = [display_name(label)]
    if TO_OWNER.search(note):
        out.append(OWNER)
    if TOGETHER.search(note) and (label or "ben").strip().lower() in SHARED_LABELS:
        out += [OWNER, SHARED]
    return list(dict.fromkeys(out))
