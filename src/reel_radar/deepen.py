"""Give already-analysed reels the deeper write-up (summary, key points, own opinion, where it is useful).

Why: the first analyses were short. Re-watching costs a video request; this uses the saved transcript and
earlier analysis in ONE text-only request per reel, then the Notion pages are rewritten.
Numbers still never come from the model.
"""
import json
import os
from typing import Optional

from pydantic import BaseModel, Field, field_validator

from .providers import ProviderError, build_chain, one_line
from .schema import ReelAnalysis, UseCases, to_text

# Groq first (5 Dec 2026; gpt-oss-120b, qwen ran out of output tokens): its own 1K/day free quota answers X posts in ~10 s, leaving Gemini/OpenRouter quota for
# Instagram reels. Prompts over its ~7K tokens/minute (long X articles) get 413 and move on down the chain.
DEFAULT_DEEPEN_CHAIN = ("groq|openai/gpt-oss-120b,gemini|gemini-3.6-flash,gemini|gemini-3.1-flash-lite,"
                        "openrouter|nvidia/nemotron-3.5-super-vl:free")

PROMPT = """You rewrite a saved note about one Instagram reel so its owner understands it fully without
re-watching. You get the earlier short analysis (JSON), the reel's speech transcript and parts of the
owner's profile. Return ONE JSON object with these keys:
- summary: 4-6 sentences: what is shown, how it works or what happens, the main point.
- key_points: 3-8 full-sentence bullets with the concrete details from the transcript/analysis.
- assessment: your own honest opinion as a knowledgeable friend, 3-6 sentences: is it as good/true as the
  reel says, what is realistic or exaggerated, catches (cost, hardware, legal, quality), who it is for.
  Use general knowledge carefully; if unsure say "emin değilim".
- pros: up to 4 strengths, cons: up to 4 limits/doubts. Each a full sentence that says WHY
  (e.g. "Kurulumu kolay, çünkü tek komutla çalışıyor" — not "Kolay kurulum").
- Never assume technical details the inputs do not give (local or API, hardware needs, price, license,
  star count): write "reel'de belirtilmemiş". Technical facts the reel DOES state are probably true but
  unproven: write them as "Reel'e göre ... (doğrulanmadı)", never as settled fact.
- Mention the owner's computer/hardware only if the reel says the thing runs locally on a PC.
- fit_for_you: 1-3 sentences: does it fit the owner's tastes/projects and why (film: compare to what they
  like; tool: which project, what it changes). null for humor.
- item_details: object mapping each item name from the earlier analysis to 2-3 sentences (film/series:
  what it is about, tone, why the reel recommends it; tool: what it does, how to use it).
- item_makers: object mapping item name -> developer/company/director, ONLY if the transcript or earlier
  analysis states it; omit otherwise.
- use_cases: object with hisse_mentoru (the owner's stock-mentor bot: which part — data, indicators, news,
  charts, Telegram, backtest — and what would change), icerik_uretimi (owner's own content), is_fikri
  (product, service, side income), kisisel (personal use). Each 1-2 concrete sentences, or
  "Yaramaz, çünkü ..." with the reason. null for humor.
- requirements: license, hardware, cost, account/API key, platform — only what the inputs state, the rest
  "reel'de belirtilmemiş". null for films/places/humor.
- first_try: the single first step to try it (command from the reel, site to open, exact name to search).
Rules: only facts from the inputs or well-known general knowledge; never invent names, links, years,
prices, ratings or any numbers. Natural simple Turkish, speak to the owner as "sen".
Keep product/film names in original form.

Earlier analysis:
<<ANALYSIS>>

Transcript:
<<TRANSCRIPT>>

Owner profile (relevant parts):
<<PROFILE>>
"""


class DeepenOut(BaseModel):
    summary: str
    key_points: list[str] = Field(default_factory=list)
    assessment: Optional[str] = None
    pros: list[str] = Field(default_factory=list)
    cons: list[str] = Field(default_factory=list)
    fit_for_you: Optional[str] = None
    item_details: dict[str, str] = Field(default_factory=dict)
    item_makers: dict[str, str] = Field(default_factory=dict)
    use_cases: Optional[UseCases] = None
    requirements: Optional[str] = None
    first_try: Optional[str] = None

    @field_validator("use_cases", mode="before")
    @classmethod
    def _use_cases_object_only(cls, v):
        return v if isinstance(v, dict) else None

    @field_validator("requirements", "first_try", "assessment", "fit_for_you", mode="before")
    @classmethod
    def _flatten_text(cls, v):
        return to_text(v)

    @field_validator("key_points", "pros", "cons", mode="before")
    @classmethod
    def _none_list(cls, v):
        return [] if v is None else v

    @field_validator("item_details", "item_makers", mode="before")
    @classmethod
    def _none_dict(cls, v):
        return {} if v is None else v


def build_prompt(r: ReelAnalysis, profile: str) -> str:
    # earlier opinion fields are left out so a re-run cannot copy an old mistake forward
    short = r.model_dump(mode="json", exclude_none=True,
                         exclude={"transcript", "assessment", "pros", "cons", "fit_for_you", "key_points",
                                  "use_cases", "requirements", "first_try"})
    return (PROMPT.replace("<<ANALYSIS>>", json.dumps(short, ensure_ascii=False))
            .replace("<<TRANSCRIPT>>", (r.transcript or "(yok)")[:6000])
            .replace("<<PROFILE>>", profile or "(yok)"))


def deepen(r: ReelAnalysis, profile: str = "", chain=None) -> tuple[ReelAnalysis, str]:
    """Returns the updated analysis and the provider name. Raises ProviderError if every provider fails."""
    chain = chain if chain is not None else build_chain(os.getenv("DEEPEN_CHAIN", DEFAULT_DEEPEN_CHAIN))
    prompt, errors = build_prompt(r, profile), []
    for p in chain:
        try:
            out = DeepenOut.model_validate_json(p.complete(prompt))
        except (ProviderError, ValueError) as exc:
            errors.append(f"  {p.name}: {one_line(exc)[:300]}")
            continue
        new = r.model_copy(deep=True)
        new.summary = out.summary or r.summary
        new.key_points, new.pros, new.cons = out.key_points[:8], out.pros[:4], out.cons[:4]
        new.assessment, new.fit_for_you = out.assessment, out.fit_for_you
        new.use_cases, new.requirements, new.first_try = out.use_cases, out.requirements, out.first_try
        for it in new.items:
            if out.item_details.get(it.name):
                it.detail = out.item_details[it.name]
            if out.item_makers.get(it.name) and not it.maker:
                it.maker = out.item_makers[it.name]
        return new, p.name
    raise ProviderError("all providers failed:\n" + "\n".join(errors))
