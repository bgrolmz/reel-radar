"""Research layer v1: are the reel's claims about a repo true, and is it useful for the owner?

Evidence comes from code (GitHub API facts + README text). The LLM only compares claims with that
evidence and writes short reasons; the overall label is decided by code from its per-claim verdicts.
One text-only request per reel (all its repos together), on a separate chain from video extraction.
"""
import json
import os
from enum import Enum
from typing import Optional

from pydantic import BaseModel, Field, field_validator

from .providers import ProviderError, build_chain, one_line

README_CHARS = 3000
DEFAULT_RESEARCH_CHAIN = "gemini|gemini-3.6-flash,openrouter|nvidia/nemotron-3.5-super-vl:free"


class Verdict(str, Enum):
    confirmed = "dogrulandi"
    unverifiable = "dogrulanamadi"
    contradicted = "celisiyor"


class ClaimCheck(BaseModel):
    claim: str
    verdict: Verdict
    evidence: str = Field(description="One short Turkish sentence citing the fact/README line used")

    @field_validator("verdict", mode="before")
    @classmethod
    def _loose(cls, v):
        if isinstance(v, Verdict):
            return v
        v = str(v).lower().replace("ğ", "g").replace("ı", "i").replace("ç", "c").replace(" ", "")
        return {"dogrulandi": "dogrulandi", "celisiyor": "celisiyor"}.get(v, "dogrulanamadi")


class RepoReview(BaseModel):
    name: str
    claims: list[ClaimCheck] = Field(default_factory=list)
    what_it_really_does: Optional[str] = Field(None, description="1-2 Turkish sentences from the README")
    usefulness: Optional[str] = Field(None, description="Is it worth trying for the owner? 1-2 Turkish sentences")
    integration_idea: Optional[str] = None

    @field_validator("claims", mode="before")
    @classmethod
    def _none(cls, v):
        return [] if v is None else v


class ResearchOut(BaseModel):
    repos: list[RepoReview] = Field(default_factory=list)


def overall_label(review: RepoReview) -> str:
    """Code decides the Notion label from per-claim verdicts."""
    # Unverifiable claims (often not about the repo, e.g. "comment X") don't move the label;
    # they are still listed on the page.
    checked = [c.verdict for c in review.claims if c.verdict is not Verdict.unverifiable]
    if not checked:
        return "Kontrol edilmedi"
    if all(v is Verdict.confirmed for v in checked):
        return "Doğrulandı"
    if all(v is Verdict.contradicted for v in checked):
        return "Çelişiyor"
    return "Kısmen"


def fetch_readme(full_name: str, http=None) -> str:
    if http is None:
        import httpx as http
    h = {"Accept": "application/vnd.github.raw+json", "User-Agent": "reel-radar"}
    if os.getenv("GITHUB_TOKEN"):
        h["Authorization"] = f"Bearer {os.getenv('GITHUB_TOKEN')}"
    try:
        r = http.get(f"https://api.github.com/repos/{full_name}/readme", headers=h, timeout=20)
        return r.text[:README_CHARS] if r.status_code == 200 else ""
    except Exception:
        return ""


PROMPT = """You check an Instagram reel's claims against hard evidence and advise the owner.
For EACH repo below: for each reel claim that concerns this repo, give verdict
"dogrulandi" (evidence supports it), "celisiyor" (evidence contradicts it) or "dogrulanamadi" (evidence silent).
Use ONLY the GitHub facts and README given. Numbers like stars come from the facts, not from you.
Counts (stars, users, downloads) grow after a reel is posted: if the reel's number is lower than the current
fact or within 20% of it, that claim is "dogrulandi". Claims that are not about the repo itself
(e.g. "comment X to get the link") are "dogrulanamadi"; do not use them to judge the repo.
Then say in Turkish, simply, what the repo really does (from README), whether it is worth trying for the
owner (profile below), and if it fits one of the owner's projects, a concrete integration idea (else null).
Speak to the owner as "sen". Return ONE JSON object: {"repos": [{"name", "claims": [{"claim","verdict","evidence"}],
"what_it_really_does", "usefulness", "integration_idea"}]}

Reel claims:
<<CLAIMS>>

Repos (facts from GitHub API + README excerpt):
<<REPOS>>

Owner profile:
<<PROFILE>>
"""


def build_prompt(claims: list[str], repos: list[dict], profile: str) -> str:
    blocks = []
    for r in repos:
        facts = {k: r.get(k) for k in ("full_name", "stars", "forks", "license", "pushed_at", "created_at",
                                       "archived", "language", "description")}
        blocks.append(f"### {r['name']}\nfacts: {json.dumps(facts, ensure_ascii=False)}\nREADME:\n{r.get('readme') or '(empty)'}")
    return (PROMPT.replace("<<CLAIMS>>", "\n".join(f"- {c}" for c in claims) or "(none)")
            .replace("<<REPOS>>", "\n\n".join(blocks))
            .replace("<<PROFILE>>", profile or "(none)"))


def _n(s: str) -> str:
    return "".join(ch for ch in (s or "").lower() if ch.isalnum())


def match_name(llm_name: str, github: dict[str, dict]) -> str:
    """Map the LLM's repo name ('owner/repo', 'repo', different spacing) back to the reel item name."""
    want = _n(llm_name)
    for item_name, facts in github.items():
        full = facts.get("full_name") or ""
        if want in {_n(item_name), _n(full), _n(full.split("/")[-1])}:
            return item_name
    return llm_name


def review_repos(claims: list[str], github: dict[str, dict], profile: str = "", chain=None,
                 readme=fetch_readme) -> tuple[dict[str, dict], str | None]:
    """Returns ({repo name: review dict + 'label'}, provider used). Empty if no repo was found on GitHub."""
    repos = [dict(v, readme=readme(v["full_name"])) for v in github.values() if v.get("found")]
    if not repos:
        return {}, None
    prompt = build_prompt(claims, repos, profile)
    chain = chain if chain is not None else build_chain(os.getenv("RESEARCH_CHAIN", DEFAULT_RESEARCH_CHAIN))
    errors = []
    for p in chain:
        try:
            out = ResearchOut.model_validate_json(p.complete(prompt))
        except (ProviderError, ValueError) as exc:
            errors.append(f"{p.name}: {one_line(exc)[:150]}")
            continue
        by_name = {}
        for rev in out.repos:
            key = match_name(rev.name, github)
            by_name[key] = dict(rev.model_dump(mode="json"), label=overall_label(rev))
        return by_name, p.name
    raise ProviderError("research failed: " + " | ".join(errors))
