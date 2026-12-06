"""Real facts about repos named in a reel, straight from the GitHub API (no LLM, no key needed).

Unauthenticated GitHub allows ~10 search and 60 core requests per hour; set GITHUB_TOKEN to raise it.
The reliability score is computed here by code from these facts (CLAUDE.md: numbers never from the LLM).
"""
import math
import os
import re
from datetime import datetime, timezone

API = "https://api.github.com"
TIMEOUT_S = 20


def _headers() -> dict:
    h = {"Accept": "application/vnd.github+json", "User-Agent": "reel-radar"}
    tok = os.getenv("GITHUB_TOKEN")
    if tok:
        h["Authorization"] = f"Bearer {tok}"
    return h


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", s.lower())


_GH_URL = re.compile(r"github\.com/([\w.-]+)/([\w.-]+)", re.I)


STRICT_MIN_STARS = 1000  # apps/models/sites: a same-named repo must be this popular to be taken as theirs


class RateLimited(Exception):
    """GitHub said 403/429: unknown, not 'not found' (so it is retried later)."""


def find_repo(name: str, url: str | None = None, http=None, strict: bool = False) -> dict | None:
    """Return GitHub's repo JSON. Uses the URL if the reel showed one, else searches by name.

    A search hit is accepted only if the repo name matches the reel's name (ignoring case/dashes),
    so "Flash-MoE" never silently becomes some unrelated popular repo. `strict` (for items the reel called
    an app/model/site, not a repo) also needs STRICT_MIN_STARS: "Notion" must not become a 3-star toy repo.
    """
    if http is None:
        import httpx as http
    m = _GH_URL.search(url or "")
    if m:
        r = http.get(f"{API}/repos/{m.group(1)}/{m.group(2).removesuffix('.git')}", headers=_headers(), timeout=TIMEOUT_S)
        return r.json() if r.status_code == 200 else None
    r = http.get(f"{API}/search/repositories", params={"q": f"{name} in:name", "sort": "stars", "per_page": 10},
                 headers=_headers(), timeout=TIMEOUT_S)
    if r.status_code in (403, 429):
        raise RateLimited(f"GitHub search {r.status_code}")
    if r.status_code != 200:
        return None
    target = _norm(name)
    for repo in r.json().get("items", []):
        if _norm(repo.get("name", "")) == target:
            if strict and (repo.get("stargazers_count") or 0) < STRICT_MIN_STARS:
                return None
            return repo
    return None


def reliability(repo: dict, now: datetime | None = None) -> dict:
    """0-100 score from facts only. Each part is shown so the number can be explained."""
    now = now or datetime.now(timezone.utc)

    def age_days(ts):
        return (now - datetime.fromisoformat(ts.replace("Z", "+00:00"))).days if ts else None

    pushed = age_days(repo.get("pushed_at"))
    created = age_days(repo.get("created_at"))
    stars = repo.get("stargazers_count", 0) or 0
    parts = {
        # updated recently: full 30 within 30 days, 0 after a year
        "aktiflik": 0 if pushed is None else round(30 * max(0.0, 1 - max(0, pushed - 30) / 335)),
        # popularity on a log scale: 10 stars -> 10, 1k -> 20, 100k -> 30 (capped)
        "populerlik": min(30, round(5 * math.log10(stars) + 5)) if stars >= 1 else 0,
        # older than 6 months: has survived a while
        "olgunluk": 0 if created is None else min(20, round(20 * created / 180)),
        "lisans": 10 if repo.get("license") else 0,
        "arsivlenmemis": 0 if repo.get("archived") else 10,
    }
    return {"skor": sum(parts.values()), "parcalar": parts}


def enrich_repo(name: str, url: str | None = None, http=None, now: datetime | None = None,
                strict: bool = False) -> dict:
    try:
        repo = find_repo(name, url, http, strict)
    except Exception as exc:  # network errors: keep going, mark as unknown
        return {"name": name, "found": False, "error": str(exc)[:200]}
    if not repo:
        return {"name": name, "found": False}
    lic = repo.get("license") or {}
    return {
        "name": name,
        "found": True,
        "matched_by": "url" if _GH_URL.search(url or "") else ("name+stars" if strict else "name"),
        "full_name": repo.get("full_name"),
        "url": repo.get("html_url"),
        "description": repo.get("description"),
        "stars": repo.get("stargazers_count"),
        "forks": repo.get("forks_count"),
        "open_issues": repo.get("open_issues_count"),
        "license": lic.get("spdx_id") or lic.get("name"),
        "created_at": repo.get("created_at"),
        "pushed_at": repo.get("pushed_at"),
        "archived": repo.get("archived", False),
        "language": repo.get("language"),
        "reliability": reliability(repo, now),
    }
