"""ReelAnalysis (+ enrichment) -> rows for the 4 Notion tables (TASARIM.md section 3).

Output is a neutral form: {"props": {column: value}, "body": markdown}. notion_api.py turns it into
Notion REST payloads; the same rows can also be written by hand/MCP. Column names match the Notion tables.
"""
from datetime import date

from .audience import SHARED
from .dates import KIND_TR, checked
from .download import is_direct_video
from .schema import CATEGORY_LABELS_TR, Category, ItemKind, ReelAnalysis, UserList

LIST_LABELS = {UserList.gift: "Hediye", UserList.to_buy: "Alınacak", UserList.to_visit: "Gidilecek",
               UserList.to_try: "Denenecek", UserList.to_watch: "İzlenecek"}
WATCH_KINDS = {ItemKind.film: "Film", ItemKind.series: "Dizi", ItemKind.documentary: "Belgesel",
               ItemKind.anime: "Anime"}
TOOL_KINDS = {ItemKind.repo: "Repo", ItemKind.app: "Uygulama", ItemKind.website: "Site"}  # models: link stays on the archive page
USE_CASE_LABELS = {"hisse_mentoru": "Hisse Mentörü", "icerik_uretimi": "İçerik üretimi", "is_fikri": "İş fikri",
                   "kisisel": "Kişisel"}
# Household names that reels mention in passing; a Tools row for them is noise (they stay in the archive page).
GENERIC_TOOLS = {"claude", "chatgpt", "openai", "gemini", "github", "instagram", "youtube", "tiktok", "google",
                 "sora", "veo", "kling", "midjourney", "discord", "netflix", "amazon", "apple", "x", "twitter"}
TOOL_CATEGORIES = {Category.tech_tool, Category.finance, Category.content_creation, Category.learning}
KNOWN_PROJECTS = {"hisse mentörü": "Hisse Mentörü", "hisse mentoru": "Hisse Mentörü", "reel radar": "Reel Radar"}

# Notion property types per table, used by notion_api.py to build payloads.
TYPES = {
    "arsiv": {"Başlık": "title", "Kategori": "select", "Alt tür": "text", "Özet": "text",
              "Neden önemli": "text", "Ne yapmalıyım": "text", "Etiketler": "multi_select",
              "Listeler": "multi_select", "Kişi": "select", "Hype uyarısı": "text", "Proje": "select",
              "Entegrasyon fikri": "text", "İçerik fikri": "text", "Benim notum": "text", "Durum": "select",
              "Gönderen": "select", "Tarih": "date", "Kaç kez atıldı": "number", "Reel linki": "url",
              "Kod": "text", "Analiz eden": "text", "Kime": "multi_select", "Gönderenin notu": "text"},
    "izleme": {"Ad": "title", "Tür": "select", "Yıl": "number", "Doğrulandı": "checkbox",
               "Türler": "multi_select", "Oyuncular": "text", "Yönetmen": "text", "IMDb": "number",
               "Rotten Tomatoes": "text", "Metacritic": "number", "Nerede izlenir": "multi_select",
               "Kaynak reel": "relation", "Kime": "multi_select"},
    "araclar": {"Ad": "title", "Tür": "select", "Link": "url", "Ne işe yarar": "text", "Yıldız": "number",
                "Son güncelleme": "date", "Lisans": "text", "Dil": "text", "Güvenilirlik": "number",
                "Reel iddiaları": "text", "İddia kontrolü": "select", "Proje": "select",
                "Entegrasyon fikri": "text", "Durum": "select", "Kaynak reel": "relation"},
    "fikirler": {"Ad": "title", "Tür": "select", "Özet": "text", "İlk adım": "text", "Hype uyarısı": "text",
                 "Proje": "select", "Durum": "select", "Kaynak reel": "relation"},
    # shared list on the page shared with Deniz: no relation to the archive (she cannot open it)
    "ortak": {"Ad": "title", "Tür": "select", "Yıl": "number", "Öneren": "select", "Not": "text",
              "Ne anlatıyor": "text", "Reel linki": "url", "Durum": "select"},
    # dates not to miss; Notion's calendar view and the daily popup (dates.remind) read this table
    "tarihler": {"Ad": "title", "Tarih": "date", "Tür": "select", "Kontrol": "select", "Alıntı": "text",
                 "Reel linki": "url", "Durum": "select", "Kaynak reel": "relation"},
}


def _clip(s: str | None, n: int = 1900) -> str | None:
    """Notion rich text holds 2000 chars per block; keep a margin."""
    if s is None:
        return None
    s = s.strip()
    return s if len(s) <= n else s[: n - 1] + "…"


def _alnum(s: str) -> str:
    return "".join(ch for ch in s.lower() if ch.isalnum())


def _claims_about(name: str, claims: list[str]) -> list[str]:
    """Claims that mention this item ('Higgs Field' matches 'Higgsfield'); all claims if none do."""
    key = _alnum(name)
    hits = [c for c in claims if len(key) >= 3 and key in _alnum(c)]  # very short names match everything
    return hits or claims


def _https(url: str | None) -> str | None:
    """Reels show links like 'github.com/x/y'; Notion URL fields need a scheme."""
    if not url:
        return None
    url = url.strip()
    return url if url.startswith(("http://", "https://")) else "https://" + url


def _project(p: str | None) -> str | None:
    return KNOWN_PROJECTS.get((p or "").strip().lower()) if p else None


def _drop_empty(d: dict) -> dict:
    return {k: v for k, v in d.items() if v not in (None, "", [], {})}


def archive_row(r: ReelAnalysis, url: str, code: str, sender: str = "", sent_at: str = "",
                times_sent: int = 1, provider: str = "", github: dict | None = None,
                film: dict | None = None, audience: list[str] | None = None, sender_note: str = "") -> dict:
    props = _drop_empty({
        "Başlık": _clip(r.title, 200),
        "Kategori": CATEGORY_LABELS_TR[r.category],
        "Alt tür": r.subtype,
        "Özet": _clip(r.summary),
        "Neden önemli": _clip(r.why_useful),
        "Ne yapmalıyım": _clip(r.action),
        "Etiketler": list(dict.fromkeys(t.replace(",", " ").lstrip("#").strip().lower()[:90] for t in r.tags[:8] if t.strip("# "))),
        "Listeler": [LIST_LABELS[x] for x in r.lists],
        "Kişi": r.person,
        "Hype uyarısı": _clip(r.hype_warning),
        "Proje": _project(r.project_link),
        "Entegrasyon fikri": _clip(r.integration_idea),
        "İçerik fikri": _clip(r.content_idea),
        "Benim notum": _clip(r.user_note),
        "Durum": "Yeni",
        "Gönderen": sender.split(":", 1)[-1],  # "label:username" -> username
        "Tarih": sent_at[:10] if sent_at else None,
        "Kaç kez atıldı": times_sent,
        "Reel linki": None if is_direct_video(url) else url,  # webhook CDN links expire; no permalink given
        "Kod": code,
        "Analiz eden": provider,
        "Kime": audience or [],
        "Gönderenin notu": _clip(sender_note),  # a friend's own words, raw: never sent to the LLM
    })
    return {"props": props, "body": archive_body(r, github, film)}


def opinion_lines(r: ReelAnalysis) -> list[str]:
    """The model's own take: shown on the reel page and on its film/tool pages."""
    out = []
    if r.assessment:
        out += ["## Yapay zekânın yorumu", r.assessment]
    if r.pros:
        out += ["## Artıları"] + [f"- {x}" for x in r.pros[:4]]
    if r.cons:
        out += ["## Eksileri / şüpheler"] + [f"- {x}" for x in r.cons[:4]]
    if r.fit_for_you:
        out += ["## Sana uygun mu?", r.fit_for_you]
    return out


def item_link(it, github: dict | None = None, film: dict | None = None) -> tuple[str | None, str]:
    """(link, where it came from). Links come from the reel itself or from an API lookup — never the LLM's guess."""
    gh = (github or {}).get(it.name) or {}
    if gh.get("found") and gh.get("url"):
        src = {"url": "reel'deki link, GitHub API", "name+stars": "GitHub'da adla bulundu, popüler repo — aynı "
               "proje olduğunu kontrol et"}.get(gh.get("matched_by"), "GitHub'da birebir adla bulundu")
        return gh["url"], src
    f = (film or {}).get(it.name) or {}
    if f.get("found"):
        if f.get("imdb_id"):
            return f"https://www.imdb.com/title/{f['imdb_id']}/", "IMDb (TMDB/OMDb eşleşmesi)"
        if f.get("wiki_url"):
            return f["wiki_url"], "Wikipedia"
    if it.url:
        return _https(it.url), "reel'de gösterildi"
    return None, "link yok"


def kb_lines(r: ReelAnalysis) -> list[str]:
    """Faz 2.5 sections: where it can be used, what it needs, how to try it."""
    out = []
    uc = r.use_cases.model_dump() if r.use_cases else {}
    uc = {k: v for k, v in uc.items() if v}
    if uc:
        out.append("## Nerede kullanılır")
        out += [f"- **{USE_CASE_LABELS[k]}:** {v}" for k, v in uc.items()]
    if r.requirements:
        out += ["## Gereksinimler", r.requirements]
    if r.first_try:
        out += ["## İlk deneme", r.first_try]
    return out


def archive_body(r: ReelAnalysis, github: dict | None = None, film: dict | None = None) -> str:
    out = []
    if r.summary:
        out += ["## Özet", r.summary]
    if r.key_points:
        out += ["## Reel'de anlatılanlar"] + [f"- {x}" for x in r.key_points[:8]]
    if r.items:
        out.append("## Künye ve linkler")
        for it in r.items:
            line = f"- **{it.name}** ({it.kind.value})"
            if it.year:
                line += f", {it.year}"
            if it.maker:
                line += f", yapan: {it.maker}"
            if it.detail:
                line += f": {it.detail}"
            link, src = item_link(it, github, film)
            line += f" — {link} ({src})" if link else " — link yok"
            out.append(line)
    out += kb_lines(r)
    out += opinion_lines(r)
    if r.claims:
        out.append("## Reel'in iddiaları (kontrol edilmedi)")
        out += [f"- {c}" for c in r.claims]
    if r.ingredients:
        out.append("## Malzemeler")
        out += [f"- {x}" for x in r.ingredients]
    if r.steps:
        out.append("## Adımlar")
        out += [f"{i}. {x}" for i, x in enumerate(r.steps, 1)]
    if r.deadlines:
        out.append("## Önemli tarihler (Tarihler tablosunda)")
        out += [f"- {d.what}: {d.date.lstrip('-')}" + (f" — \"{d.quote}\"" if d.quote else "") for d in r.deadlines]
    if r.transcript:
        out.append("## Transkript")
        out.append(_clip(r.transcript, 1900))
    return "\n".join(out)


def watch_rows(r: ReelAnalysis, film: dict[str, dict] | None = None,
               audience: list[str] | None = None) -> list[dict]:
    """`film` maps item name -> enrich_film.enrich_title() output (Wikidata facts)."""
    film = film or {}
    rows = []
    for it in r.items:
        if it.kind not in WATCH_KINDS:
            continue
        f = film.get(it.name) or {}
        found = bool(f.get("found"))
        props = {"Ad": it.name, "Tür": f.get("kind") if found else WATCH_KINDS[it.kind],
                 "Yıl": f.get("year") if found else it.year, "Doğrulandı": found, "Kime": audience or []}
        body = ["## Reel ne diyor", _clip(it.detail or r.summary, 1200)]
        body += opinion_lines(r) if len([i for i in r.items if i.kind in WATCH_KINDS]) == 1 else []
        if found:
            props.update({"Türler": [g.replace(",", " ")[:90] for g in f.get("genres", [])],
                          "Oyuncular": ", ".join(f.get("cast", [])) or None,
                          "Yönetmen": ", ".join(f.get("directors", [])) or None,
                          "IMDb": f.get("imdb_rating"), "Rotten Tomatoes": f.get("rt"),
                          "Metacritic": f.get("metacritic"), "Nerede izlenir": f.get("providers_tr")})
            if f.get("summary"):
                src = "TMDB" if f.get("source") == "tmdb" else "Wikipedia"
                body += [f"## Özet ({src})", _clip(f["summary"], 1500)]
            links = [x for x in (f.get("wiki_url"),
                                 f"https://www.imdb.com/title/{f['imdb_id']}/" if f.get("imdb_id") else None) if x]
            if links:
                body += ["## Bağlantılar"] + [f"- {x}" for x in links]
        else:
            body.append("Ad resmi kaynakta doğrulanmadı; yazımı farklı olabilir.")
        rows.append({"props": _drop_empty(props), "body": "\n".join(body)})
    return rows


VERDICT_TR = {"dogrulandi": "✅ doğrulandı", "celisiyor": "❌ çelişiyor", "dogrulanamadi": "❔ doğrulanamadı"}


def tool_rows(r: ReelAnalysis, github: dict[str, dict] | None = None,
              research: dict[str, dict] | None = None) -> list[dict]:
    """One row per repo/app/site/model. `github`: item name -> enrich_repo(); `research`: name -> review."""
    if r.category not in TOOL_CATEGORIES:
        return []
    github, research = github or {}, research or {}
    rows = []
    for it in r.items:
        if it.kind not in TOOL_KINDS or it.name.strip().lower() in GENERIC_TOOLS:
            continue
        gh = github.get(it.name) or {}
        rv = research.get(it.name) or {}
        found = gh.get("found")
        # Researched repos list only the claims that were about them; otherwise all reel claims.
        claims = [c["claim"] for c in rv.get("claims", [])
                  if c.get("verdict") != "dogrulanamadi"] or ([] if rv else _claims_about(it.name, r.claims))
        props = {
            "Ad": it.name,
            "Tür": TOOL_KINDS[it.kind],
            "Link": item_link(it, github)[0],
            "Ne işe yarar": _clip(rv.get("what_it_really_does") or it.detail
                                  or (gh.get("description") if found else None)),
            "Reel iddiaları": _clip("\n".join(f"• {c}" for c in claims)),
            "İddia kontrolü": rv.get("label", "Kontrol edilmedi"),
            "Proje": _project(r.project_link) or ("İçerik üretimi" if r.category is Category.content_creation else None),
            "Entegrasyon fikri": _clip(rv.get("integration_idea") or r.integration_idea),
            "Durum": "Denenecek" if UserList.to_try in r.lists else "Yeni",
        }
        if found:
            props.update({"Yıldız": gh.get("stars"), "Son güncelleme": (gh.get("pushed_at") or "")[:10] or None,
                          "Lisans": gh.get("license"), "Dil": gh.get("language"),
                          "Güvenilirlik": (gh.get("reliability") or {}).get("skor")})
        body = []
        if it.detail:
            body += ["## Ne işe yarar", it.detail]
        link, src = item_link(it, github)
        body += ["## Link", f"{link} ({src})" if link else "link yok"]
        if it.maker:
            body += ["## Yapan", it.maker]
        tools_in_reel = [i for i in r.items if i.kind in TOOL_KINDS]
        body += (kb_lines(r) + opinion_lines(r)) if len(tools_in_reel) == 1 else []
        if rv.get("usefulness"):
            body += ["## Sana göre değer mi?", rv["usefulness"]]
        if rv.get("claims"):
            body.append("## Reel'in iddiaları ve kanıt")
            body += [f"- {VERDICT_TR.get(c['verdict'], c['verdict'])}: {c['claim']} — {c['evidence']}"
                     for c in rv["claims"]]
        if found and gh.get("reliability"):
            parts = gh["reliability"]["parcalar"]
            body += ["## Güvenilirlik skoru nasıl hesaplandı (GitHub verisi, kod)"]
            body += [f"- {k}: {v}" for k, v in parts.items()]
            body += [f"- toplam: {gh['reliability']['skor']}/100", f"Repo: {gh.get('full_name')}"]
        elif it.kind is ItemKind.repo:
            body.append("GitHub'da bu adla birebir eşleşen repo bulunamadı; ad reel'de farklı yazılmış olabilir.")
        rows.append({"props": _drop_empty(props), "body": "\n".join(body)})
    return rows


def idea_rows(r: ReelAnalysis) -> list[dict]:
    if r.category is Category.business_idea:
        kind = "Salon" if "salon" in (r.subtype or "").lower() else "Genel iş"
    elif r.category is Category.finance and (r.subtype or "").lower().startswith("strat"):
        kind = "Borsa stratejisi"
    elif r.category is Category.content_creation:
        kind = "İçerik fikri"
    else:
        return []
    props = _drop_empty({
        "Ad": _clip(r.title, 200), "Tür": kind,
        "Özet": _clip(r.content_idea if kind == "İçerik fikri" and r.content_idea else r.summary),
        "İlk adım": _clip(r.action), "Hype uyarısı": _clip(r.hype_warning),
        "Proje": _project(r.project_link), "Durum": "Yeni",
    })
    body = "\n".join(kb_lines(r) + ["Puanlar araştırma katmanı eklenince kanıta dayalı olarak dolacak."])
    if kind == "Borsa stratejisi":
        body += "\n\nYatırım tavsiyesi değildir; Hisse Mentörü'nde geriye dönük test edilebilir bir fikir olarak tutulur."
    return [{"props": props, "body": body}]


def shared_rows(r: ReelAnalysis, url: str, audience: list[str] | None, recommender: str = "",
                note: str = "") -> list[dict]:
    """Rows for the shared "Buğra & Deniz" list: each film/series of the reel, or the reel itself (a place,
    a recipe...) when it names nothing to watch. Empty unless the reel is marked for both."""
    if SHARED not in (audience or []):
        return []
    link = None if is_direct_video(url) else url
    base = {"Öneren": recommender, "Not": _clip(note), "Reel linki": link, "Durum": "Yapılacak"}
    watch = [it for it in r.items if it.kind in WATCH_KINDS]
    if watch:
        return [{"props": _drop_empty({**base, "Ad": it.name, "Tür": WATCH_KINDS[it.kind], "Yıl": it.year,
                                       "Ne anlatıyor": _clip(it.detail or r.summary)}),
                 "body": _clip(it.detail or r.summary, 1500)} for it in watch]
    return [{"props": _drop_empty({**base, "Ad": _clip(r.title, 200), "Tür": CATEGORY_LABELS_TR[r.category],
                                   "Ne anlatıyor": _clip(r.summary)}), "body": _clip(r.summary, 1500)}]


def date_rows(r: ReelAnalysis, url: str, sent_at: str = "", caption: str = "",
              today: date | None = None) -> list[dict]:
    """One row per checked deadline. "Kontrol": the quote was found in the caption/speech, or not (then it
    came from text on screen or the model misread: worth a look before relying on it)."""
    today = today or date.today()
    link = None if is_direct_video(url) else url
    rows = []
    for d in checked(r, sent_at, caption, today):
        props = _drop_empty({"Ad": _clip(d["what"], 200), "Tarih": d["date"].isoformat(),
                             "Tür": KIND_TR.get(d["kind"], "Diğer"),
                             "Kontrol": "Reel'de geçiyor" if d["found"] else "Kontrol et",
                             "Alıntı": _clip(d["quote"]), "Reel linki": link,
                             "Durum": "Geçti" if d["date"] < today else "Bekliyor"})
        body = [f"Reel: {r.title}", _clip(r.summary, 1200) or ""]
        if not d["found"]:
            body.append("Tarih reel'in yazısında ya da konuşmasında birebir bulunamadı (ekrandaki yazıdan gelmiş "
                        "olabilir). Güvenmeden önce reel'e bak.")
        rows.append({"props": props, "body": "\n".join(x for x in body if x)})
    return rows


def all_rows(r: ReelAnalysis, url: str, code: str, github: dict | None = None, film: dict | None = None,
             research: dict | None = None, audience: list[str] | None = None, sender_note: str = "",
             recommender: str = "", caption: str = "", **meta) -> dict:
    return {"arsiv": archive_row(r, url, code, github=github, film=film, audience=audience,
                                 sender_note=sender_note, **meta),
            "izleme": watch_rows(r, film, audience),
            "araclar": tool_rows(r, github, research), "fikirler": idea_rows(r),
            # only Deniz's own note goes to the page she sees; the owner's note stays in the private archive
            "ortak": shared_rows(r, url, audience, recommender, sender_note if recommender == "Deniz" else ""),
            "tarihler": date_rows(r, url, meta.get("sent_at", ""), caption)}
