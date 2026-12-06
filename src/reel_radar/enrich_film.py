"""Film/series facts from Wikidata + Wikipedia (free, no API key). Code facts, never LLM guesses.

Gives: verified title, year, kind, genres, director, cast, IMDb id, Turkish (else English) summary.
Ratings (IMDb/RT/Metacritic) and where-to-watch need OMDb/TMDB keys: see TASARIM.md, added later.
A match is accepted only if the Wikidata label equals the reel's name (ignoring case/punctuation)
and, when the reel gave a year, the year matches within 1. Otherwise -> found=False ("doğrulanmadı").
"""
import os
import re

WD_API = "https://www.wikidata.org/w/api.php"
# Wikimedia rejects requests (HTTP 403) unless the User-Agent has contact info (checked 29 Nov 2026).
# The owner's contact is personal data, so it is only sent if they put it in .env themselves.
UA = {"User-Agent": f"reel-radar/0.1 ({os.getenv('WIKIMEDIA_CONTACT', 'no-contact')})"}
TIMEOUT_S = 20

FILM_TYPES = {"Q11424": "Film", "Q24869": "Film", "Q506240": "Film", "Q202866": "Film",   # film, feature, TV film, animated
              "Q5398426": "Dizi", "Q1259759": "Dizi", "Q526877": "Dizi", "Q21191270": "Dizi",  # series, miniseries...
              "Q93204": "Belgesel", "Q63952888": "Anime", "Q581714": "Dizi"}


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


def _claim_ids(entity: dict, prop: str) -> list[str]:
    out = []
    for c in entity.get("claims", {}).get(prop, []):
        v = c.get("mainsnak", {}).get("datavalue", {}).get("value")
        if isinstance(v, dict) and "id" in v:
            out.append(v["id"])
    return out


def _claim_year(entity: dict, prop: str = "P577") -> int | None:
    years = []
    for c in entity.get("claims", {}).get(prop, []):
        t = c.get("mainsnak", {}).get("datavalue", {}).get("value", {}).get("time", "")
        m = re.match(r"[+-](\d{4})", t)
        if m:
            years.append(int(m.group(1)))
    return min(years) if years else None


def _claim_str(entity: dict, prop: str) -> str | None:
    for c in entity.get("claims", {}).get(prop, []):
        v = c.get("mainsnak", {}).get("datavalue", {}).get("value")
        if isinstance(v, str):
            return v
    return None


def _get(http, url, params):
    r = http.get(url, params=params, headers=UA, timeout=TIMEOUT_S)
    if r.status_code != 200:
        raise RuntimeError(f"HTTP {r.status_code} from {url}")
    return r.json()


def _labels(http, ids: list[str]) -> dict[str, str]:
    if not ids:
        return {}
    d = _get(http, WD_API, {"action": "wbgetentities", "ids": "|".join(ids[:50]), "props": "labels",
                            "languages": "tr|en", "format": "json"})
    out = {}
    for qid, e in d.get("entities", {}).items():
        lab = e.get("labels", {})
        out[qid] = (lab.get("tr") or lab.get("en") or {}).get("value", qid)
    return out


def _summary(http, entity: dict) -> tuple[str | None, str | None]:
    links = entity.get("sitelinks", {})
    for lang in ("tr", "en"):
        title = links.get(f"{lang}wiki", {}).get("title")
        if title:
            try:
                d = _get(http, f"https://{lang}.wikipedia.org/api/rest_v1/page/summary/{title.replace(' ', '_')}", {})
                return d.get("extract"), d.get("content_urls", {}).get("mobile", {}).get("page")
            except Exception:
                continue
    return None, None


def find_title(name: str, year: int | None = None, http=None) -> dict | None:
    if http is None:
        import httpx as http
    hits = _get(http, WD_API, {"action": "wbsearchentities", "search": name, "language": "en",
                               "type": "item", "limit": 10, "format": "json"}).get("search", [])
    ids = [h["id"] for h in hits if _norm(h.get("label")) == _norm(name)
           or _norm(name) in {_norm(a) for a in h.get("aliases", [])}]
    if not ids:
        return None
    ents = _get(http, WD_API, {"action": "wbgetentities", "ids": "|".join(ids), "props": "claims|sitelinks",
                               "format": "json"}).get("entities", {})
    for qid in ids:  # search order = relevance
        e = ents.get(qid, {})
        kinds = [FILM_TYPES[t] for t in _claim_ids(e, "P31") if t in FILM_TYPES]
        if not kinds:
            continue
        y = _claim_year(e)
        if year and y and abs(y - year) > 1:
            continue
        e["_qid"], e["_kind"], e["_year"] = qid, kinds[0], y
        return e
    return None


def enrich_title(name: str, year: int | None = None, http=None) -> dict:
    if http is None:
        if not os.getenv("WIKIMEDIA_CONTACT"):
            return {"name": name, "found": False, "error": "WIKIMEDIA_CONTACT not set in .env"}
        import httpx as http
    try:
        e = find_title(name, year, http)
        if not e:
            return {"name": name, "found": False}
        genres, directors, cast = _claim_ids(e, "P136")[:4], _claim_ids(e, "P57")[:2], _claim_ids(e, "P161")[:6]
        labels = _labels(http, genres + directors + cast)
        summary, wiki_url = _summary(http, e)
        return {
            "name": name, "found": True, "wikidata": e["_qid"], "kind": e["_kind"], "year": e["_year"],
            "genres": [labels.get(g, g) for g in genres],
            "directors": [labels.get(d, d) for d in directors],
            "cast": [labels.get(c, c) for c in cast],
            "imdb_id": _claim_str(e, "P345"),
            "summary": summary, "wiki_url": wiki_url,
        }
    except Exception as exc:  # network trouble: mark unknown, keep the pipeline going
        return {"name": name, "found": False, "error": str(exc)[:200]}
