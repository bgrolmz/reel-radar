"""The owner's note under a reel: # commands are handled here by code (no LLM, no quota).

Examples: "#hediye deniz çok tatlı" -> list=hediye, person=Deniz, free text "çok tatlı".
          "#borsa bunu hisse botuna ekleyelim" -> category=finance, free text kept for the LLM.
"""
import re
from dataclasses import dataclass, field

from .schema import Category, ReelAnalysis, UserList

_TR = str.maketrans("ıİşŞçÇğĞöÖüÜ", "iissccggoouu")


def _norm(word: str) -> str:
    """Lowercase + strip Turkish accents so '#Alınacak' and '#alinacak' match."""
    return word.replace("I", "ı").translate(_TR).lower()


LIST_TAGS = {
    "hediye": UserList.gift,
    "alinacak": UserList.to_buy, "al": UserList.to_buy,
    "gidilecek": UserList.to_visit, "git": UserList.to_visit,
    "dene": UserList.to_try, "denenecek": UserList.to_try,
    "izle": UserList.to_watch, "izlenecek": UserList.to_watch,
}
CATEGORY_TAGS = {
    "borsa": Category.finance, "finans": Category.finance,
    "is": Category.business_idea, "isfikri": Category.business_idea,
    "icerik": Category.content_creation,
    "arac": Category.tech_tool, "repo": Category.tech_tool,
    "ogren": Category.learning, "ders": Category.learning,
    "haber": Category.news,
    "film": Category.film_series, "dizi": Category.film_series,
    "kitap": Category.book_music, "muzik": Category.book_music,
    "tarif": Category.food_recipe, "yemek": Category.food_recipe,
    "mekan": Category.place_travel, "gezi": Category.place_travel,
    "urun": Category.shopping, "alisveris": Category.shopping,
    "spor": Category.self_improvement, "gelisim": Category.self_improvement,
    "mizah": Category.humor_other,
}

_TAG = re.compile(r"#(\w+)", re.UNICODE)


@dataclass
class NoteCommands:
    raw: str = ""
    category: Category | None = None
    lists: list[UserList] = field(default_factory=list)
    person: str | None = None
    free_text: str = ""  # note without the # commands; the only part that may go to the LLM


def parse_note(note: str | None) -> NoteCommands:
    note = (note or "").strip()
    cmds = NoteCommands(raw=note)
    if not note:
        return cmds
    words = note.split()
    keep: list[str] = []
    i = 0
    while i < len(words):
        w = words[i]
        m = _TAG.fullmatch(w.rstrip(".,!?"))
        if not m:
            keep.append(w)
            i += 1
            continue
        tag = _norm(m.group(1))
        if tag in LIST_TAGS:
            lst = LIST_TAGS[tag]
            if lst not in cmds.lists:
                cmds.lists.append(lst)
            # "#hediye deniz": the next plain word is the person
            if lst is UserList.gift and i + 1 < len(words) and not words[i + 1].startswith("#"):
                cmds.person = words[i + 1].strip(".,!?").capitalize()
                i += 1
        elif tag in CATEGORY_TAGS:
            cmds.category = CATEGORY_TAGS[tag]
        else:
            keep.append(w)  # unknown hashtag: leave it in the text
        i += 1
    cmds.free_text = " ".join(keep).strip()
    return cmds


def apply_note(result: ReelAnalysis, cmds: NoteCommands) -> ReelAnalysis:
    """# commands win over the LLM; the LLM's own list/person guesses from free text are kept too."""
    if cmds.category is not None:
        result.category = cmds.category
    for lst in cmds.lists:
        if lst not in result.lists:
            result.lists.append(lst)
    if cmds.person:
        result.person = cmds.person
    if cmds.raw:
        result.user_note = cmds.raw
    return result
