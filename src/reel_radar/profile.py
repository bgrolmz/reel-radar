"""profile.md is split into "## " sections; only what a reel needs goes to the (free, logged) LLM.

Extraction happens before we know the category, so the rule is simple:
- always: every section except the private ones below
- "Kişiler" (people): only when the note is about a person / a gift
- "Konum" (home/school city): never in extraction; place reels carry their own location
"""
import re
from pathlib import Path

from .notes import NoteCommands, _norm
from .schema import UserList

PRIVATE_PEOPLE = "Kişiler"
NEVER_IN_EXTRACTION = {"Konum"}


def load_sections(path: Path = Path("profile.md")) -> dict[str, str]:
    if not path.exists():
        return {}
    sections: dict[str, str] = {}
    title = None
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith("## "):
            title = line[3:].strip()
            sections[title] = ""
        elif title is not None and not line.lstrip().startswith("<!--"):
            sections[title] += line + "\n"
    return {k: v.strip() for k, v in sections.items() if v.strip()}


def _note_mentions_people(cmds: NoteCommands, people_text: str) -> bool:
    if cmds.person or UserList.gift in cmds.lists:
        return True
    people = _norm(people_text)
    # "Deniz'e" -> "Deniz": drop the Turkish suffix after an apostrophe
    words = (re.split(r"['’]", w)[0].strip(".,!?") for w in cmds.free_text.split())
    return any(len(w) > 2 and _norm(w) in people for w in words)


def profile_for_extraction(sections: dict[str, str], cmds: NoteCommands) -> str:
    out = []
    for title, body in sections.items():
        if title in NEVER_IN_EXTRACTION:
            continue
        if title == PRIVATE_PEOPLE and not _note_mentions_people(cmds, body):
            continue
        out.append(f"## {title}\n{body}")
    return "\n\n".join(out)
