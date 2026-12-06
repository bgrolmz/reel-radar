"""Film/series facts from TMDB (Turkish summary, cast, genres, where to watch in Turkey) + OMDb ratings.

Both are free with a key: TMDB_API_KEY (themoviedb.org -> Settings -> API, v3 key) and
OMDB_API_KEY (omdbapi.com, 1000 requests/day). Without keys this module is skipped and
enrich_film (Wikidata) is used instead. Same output shape as enrich_film.enrich_title plus ratings.
Streaming data on TMDB comes from JustWatch; it is shown as "Nerede izlenir".
"""
import os
import re

TMDB = "https://api.themoviedb.org/3"
OMDB = "https://www.omdbapi.com/"
TIMEOUT_S = 20
PLATFORMS = {"netflix": "Netflix", "hbo max": "HBO Max", "max": "HBO Max", "amazon prime video": "Prime Video",
             "prime video": "Prime Video", "disney plus": "Disney+", "disney+": "Disney+"}


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


def platform_label(name: str) -> str:
    return PLATFORMS.get(name.strip().lower(), "Diğer")


def _get(http, url, params):
    r = http.get(url, params=params, timeout=TIMEOUT_S)
    if r.status_code != 200:
        raise RuntimeError(f"HTTP {r.status_code} from {url.split('?')[0]}")
    return r.json()


def omdb_ratings(imdb_id: str, http, key: str) -> dict:
    d = _get(http, OMDB, {"apikey": key, "i": imdb_id})
    if d.get("Response") == "False":
        return {}
    rt = next((x["Value"] for x in d.get("Ratings", []) if x.get("Source") == "Rotten Tomatoes"), None)

    def num(v):
        try:
            return float(v)
        except (TypeError, ValueError):
            return None
    return {"imdb_rating": num(d.get("imdbRating")), "rt": rt, "metacritic": num(d.get("Metascore"))}


def enrich_tmdb(name: str, year: int | None = None, http=None) -> dict | None:
    """Returns facts dict, or None when TMDB_API_KEY is not set (caller falls back to Wikidata)."""
    key = os.getenv("TMDB_API_KEY")
    if not key:
        return None
    if http is None:
        import httpx as http
    try:
        res = _get(http, f"{TMDB}/search/multi", {"api_key": key, "query": name, "language": "tr-TR"})["results"]
        cands = []
        for c in res:
            if c.get("media_type") not in ("movie", "tv"):
                continue
            titles = {_norm(c.get(k)) for k in ("title", "name", "original_title", "original_name")}
            if _norm(name) not in titles:
                continue
            y = (c.get("release_date") or c.get("first_air_date") or "")[:4]
            y = int(y) if y.isdigit() else None
            if year and y and abs(y - year) > 1:
                continue
            cands.append((c, y))
        if not cands:
            return {"name": name, "found": False, "source": "tmdb"}
        c, y = cands[0]
        kind = c["media_type"]
        d = _get(http, f"{TMDB}/{kind}/{c['id']}", {"api_key": key, "language": "tr-TR",
                                                     "append_to_response": "credits,external_ids,watch/providers"})
        crew = d.get("credits", {}).get("crew", [])
        directors = [p["name"] for p in crew if p.get("job") == "Director"][:2] or \
                    [p["name"] for p in d.get("created_by", [])][:2]
        tr = d.get("watch/providers", {}).get("results", {}).get("TR", {})
        providers = sorted({platform_label(p["provider_name"]) for p in tr.get("flatrate", [])})
        genre_names = [g["name"] for g in d.get("genres", [])][:4]
        is_anime = kind == "tv" and "Animasyon" in genre_names and d.get("original_language") == "ja"
        out = {
            "name": name, "found": True, "source": "tmdb", "tmdb_id": c["id"],
            "kind": "Anime" if is_anime else ("Film" if kind == "movie" else "Dizi"), "year": y,
            "genres": genre_names, "directors": directors,
            "cast": [p["name"] for p in d.get("credits", {}).get("cast", [])][:6],
            "imdb_id": d.get("imdb_id") or d.get("external_ids", {}).get("imdb_id"),
            "summary": d.get("overview") or None,
            "wiki_url": f"https://www.themoviedb.org/{kind}/{c['id']}",
            "providers_tr": providers,
        }
        okey = os.getenv("OMDB_API_KEY")
        if okey and out["imdb_id"]:
            try:
                out.update(omdb_ratings(out["imdb_id"], http, okey))
            except Exception:
                pass  # ratings are a bonus; keep TMDB facts
        return out
    except Exception as exc:
        return {"name": name, "found": False, "source": "tmdb", "error": str(exc)[:200]}
