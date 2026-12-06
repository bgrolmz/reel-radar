"""Schema v2 (29 Nov 2026): what the LLM must return for one reel.

Rules (TASARIM.md):
- The LLM extracts; it does not score. No confidence / fit numbers here: scores are computed later by
  code from evidence (OMDb, GitHub, web search).
- Every named thing in the reel is a separate `Item` (a reel about "5 GitHub repos" -> 5 items).
- Claims are listed so the research layer can check them later.
"""
from enum import Enum
from typing import Optional

from pydantic import BaseModel, Field, field_validator


def to_text(v):
    """Small models sometimes answer a text field with an object or list
    ({'license': ..., 'hardware': ...}); flatten it to one line instead of failing the whole reel."""
    if isinstance(v, dict):
        return "; ".join(f"{k}: {x}" for k, x in v.items() if x not in (None, ""))
    if isinstance(v, list):
        return "; ".join(str(x) for x in v if x not in (None, ""))
    return v


class Category(str, Enum):
    tech_tool = "tech_tool"                # GitHub repo, app, website, AI tool
    finance = "finance"                    # trading strategy/indicator, finance tool, market news
    business_idea = "business_idea"        # general business, side income, beauty-salon ideas
    content_creation = "content_creation"  # inspiration for own content: formats, animation, explainers
    learning = "learning"                  # data science, coding, courses, how-things-work knowledge
    news = "news"                          # tech/AI news, general claims
    film_series = "film_series"            # film, series, documentary, anime
    book_music = "book_music"              # book, music, podcast
    food_recipe = "food_recipe"
    place_travel = "place_travel"
    shopping = "shopping"                  # products, gift candidates
    self_improvement = "self_improvement"  # personal growth, sport, health
    humor_other = "humor_other"            # memes, jokes, anything else (one line)


CATEGORY_LABELS_TR = {
    Category.tech_tool: "Teknoloji & Araç",
    Category.finance: "Borsa & Finans",
    Category.business_idea: "İş Fikri",
    Category.content_creation: "İçerik Üretimi",
    Category.learning: "Öğrenme",
    Category.news: "Haber & Bilgi",
    Category.film_series: "Film & Dizi",
    Category.book_music: "Kitap & Müzik & Podcast",
    Category.food_recipe: "Yemek & Tarif",
    Category.place_travel: "Mekan & Gezi",
    Category.shopping: "Alışveriş & Ürün",
    Category.self_improvement: "Kişisel Gelişim & Spor",
    Category.humor_other: "Mizah & Diğer",
}


class ItemKind(str, Enum):
    repo = "repo"
    app = "app"
    website = "website"
    ai_model = "ai_model"
    film = "film"
    series = "series"
    documentary = "documentary"
    anime = "anime"
    book = "book"
    song = "song"
    podcast = "podcast"
    place = "place"
    product = "product"
    recipe = "recipe"
    person = "person"
    other = "other"


class UserList(str, Enum):
    """Personal lists a reel can join. Set from the owner's note, never guessed from the reel alone."""
    gift = "hediye"
    to_buy = "alinacak"
    to_visit = "gidilecek"
    to_try = "denenecek"
    to_watch = "izlenecek"


class Item(BaseModel):
    kind: ItemKind
    name: str = Field(description="Name exactly as shown or spoken in the reel")
    detail: Optional[str] = Field(None, description="One short Turkish sentence: what it is / does")
    url: Optional[str] = Field(None, description="Only if shown or stated in the reel; never guess")
    year: Optional[int] = Field(None, description="Only if shown or stated in the reel")
    location: Optional[str] = Field(None, description="City/area for places, if stated")
    maker: Optional[str] = Field(None, description="Developer/company/director, only if stated in the reel")

    @field_validator("kind", mode="before")
    @classmethod
    def _unknown_kind_to_other(cls, v):
        return v if v in {k.value for k in ItemKind} else "other"


class UseCases(BaseModel):
    """Where this could be used, per area (Faz 2.5). Each: 1-2 concrete sentences, or "Yaramaz, çünkü ...".

    Claude later reads all Notion pages and picks what to add to these projects, so vague text is useless."""
    hisse_mentoru: Optional[str] = Field(None, description="ABD Hisse Mentörü (stock mentor bot): which part, how")
    icerik_uretimi: Optional[str] = Field(None, description="Owner's own content production: how to use it")
    is_fikri: Optional[str] = Field(None, description="As a business idea / side income: how")
    kisisel: Optional[str] = Field(None, description="Personal use (learning, daily life, fun)")


DEADLINE_KINDS = {"basvuru", "etkinlik", "indirim", "cikis", "diger"}


class Deadline(BaseModel):
    """A date the owner should not miss (application deadline, event, offer end). Code checks the date
    and whether the quote really is in the caption/transcript before it reaches Notion (dates.py)."""
    what: str = Field(description="Short Turkish: what happens on that date (e.g. 'X bursu son başvuru')")
    date: str = Field(description="YYYY-MM-DD; if the reel gives no year write --MM-DD (e.g. --01-29)")
    kind: str = Field("diger", description="basvuru | etkinlik | indirim | cikis (release) | diger")
    quote: str = Field("", description="The exact words from the caption/speech/screen that give the date")

    @field_validator("kind", mode="before")
    @classmethod
    def _known_kind(cls, v):
        return v if v in DEADLINE_KINDS else "diger"

    @field_validator("what", "quote", mode="before")
    @classmethod
    def _text(cls, v):
        return "" if v is None else str(to_text(v))


class ReelAnalysis(BaseModel):
    category: Category
    subtype: Optional[str] = Field(None, description="Short label, e.g. 'github_repo', 'strateji', 'animasyon'")
    title: str = Field(description="Short Turkish title for the note")
    summary: str = Field(description="4-6 sentence Turkish summary: what the reel shows, how it works, the point")
    key_points: list[str] = Field(default_factory=list, description="3-8 detailed bullets of what the reel explains")
    assessment: Optional[str] = Field(None, description="Your own honest evaluation, 3-6 sentences, no numbers")
    pros: list[str] = Field(default_factory=list, description="Up to 4 real strengths")
    cons: list[str] = Field(default_factory=list, description="Up to 4 limits, risks or doubts")
    fit_for_you: Optional[str] = Field(None, description="Does it fit the owner's taste/projects and why (profile)")
    use_cases: Optional[UseCases] = Field(None, description="Where it could be used, per area; null for humor")
    requirements: Optional[str] = Field(None, description="License, hardware, cost, API key... or 'reel'de belirtilmemiş'")
    first_try: Optional[str] = Field(None, description="The single first step to try it (command, site, search)")
    why_useful: Optional[str] = Field(None, description="Why this matters to the owner, using the profile")
    action: Optional[str] = Field(None, description="One concrete next step for the owner, if any")
    tags: list[str] = Field(default_factory=list)
    items: list[Item] = Field(default_factory=list, description="Every named repo/film/place/product, separately")
    claims: list[str] = Field(default_factory=list, description="Checkable claims the reel makes")
    hype_warning: Optional[str] = Field(None, description="Ad, course selling, unrealistic income, urgency; else null")
    project_link: Optional[str] = Field(None, description="Owner project this could help (e.g. 'Hisse Mentörü'), else null")
    integration_idea: Optional[str] = Field(None, description="If project_link: how to integrate, 1-2 sentences")
    content_idea: Optional[str] = Field(None, description="For content_creation: how the owner could make a similar piece")
    ingredients: list[str] = Field(default_factory=list)
    steps: list[str] = Field(default_factory=list)
    deadlines: list[Deadline] = Field(default_factory=list,
                                      description="Dates not to miss: deadlines, events, offer ends, releases")
    # From the owner's note under the reel (code also applies # commands on top).
    lists: list[UserList] = Field(default_factory=list)
    person: Optional[str] = Field(None, description="Person the owner's note mentions (e.g. gift for whom)")
    user_note: Optional[str] = Field(None, description="Owner's own note, cleaned")
    transcript: Optional[str] = Field(None, description="Set by code from local Whisper; leave null")
    kb_version: int = Field(0, description="Set by code; leave 0")  # 2 = has the Faz 2.5 knowledge-base fields

    # Smaller models write null for empty lists; accept that instead of failing the whole reel.
    @field_validator("tags", "items", "claims", "ingredients", "steps", "lists", "key_points", "pros", "cons",
                     "deadlines", mode="before")
    @classmethod
    def _none_to_empty_list(cls, v):
        return [] if v is None else v

    @field_validator("requirements", "first_try", "assessment", "fit_for_you", mode="before")
    @classmethod
    def _flatten_text(cls, v):
        return to_text(v)

    @field_validator("use_cases", mode="before")
    @classmethod
    def _use_cases_object_only(cls, v):
        # a small model may answer with a plain string; drop it rather than fail the whole reel
        return v if isinstance(v, (dict, UseCases)) else None

    @field_validator("lists", mode="before")
    @classmethod
    def _drop_unknown_lists(cls, v):
        allowed = {u.value for u in UserList}
        return [x for x in v if x in allowed] if isinstance(v, list) else v

    @field_validator("lists", mode="after")
    @classmethod
    def _dedupe_lists(cls, v):
        return list(dict.fromkeys(v))

    @field_validator("category", mode="before")
    @classmethod
    def _old_category_names(cls, v):
        # v1 names a model may still return
        return {"coding_tool": "tech_tool", "data_science": "learning", "recipe": "food_recipe",
                "product": "shopping"}.get(v, v)
