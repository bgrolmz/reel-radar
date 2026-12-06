from types import SimpleNamespace

import pytest

from reel_radar.notion_api import NotionClient, NotionError, markdown_blocks, property_payload
from reel_radar.notion_map import all_rows, archive_row, idea_rows, tool_rows, watch_rows
from reel_radar.schema import Category, Item, ItemKind, ReelAnalysis, UserList


def _r(**kw):
    base = dict(category=Category.tech_tool, title="T", summary="S")
    base.update(kw)
    return ReelAnalysis(**base)


def test_archive_row_labels_and_drops_empty():
    r = _r(lists=[UserList.gift], person="Deniz", project_link="hisse mentörü", tags=["a,b"])
    row = archive_row(r, "https://x/reel/A/", "A", sender="owner.account", sent_at="2026-11-28T10:00:00")
    p = row["props"]
    assert p["Kategori"] == "Teknoloji & Araç" and p["Listeler"] == ["Hediye"] and p["Kişi"] == "Deniz"
    assert p["Proje"] == "Hisse Mentörü" and p["Tarih"] == "2026-11-28" and p["Etiketler"] == ["a b"]
    assert "Hype uyarısı" not in p  # empty values are not sent


def test_unknown_project_is_not_invented():
    assert "Proje" not in archive_row(_r(project_link="Başka şey"), "u", "c")["props"]


def test_watch_and_tool_rows_split_items():
    r = _r(category=Category.tech_tool, claims=["36 bin yıldız"], lists=[UserList.to_try], items=[
        Item(kind=ItemKind.repo, name="Flash-MoE"), Item(kind=ItemKind.film, name="X"),
        Item(kind=ItemKind.person, name="Y")])
    gh = {"Flash-MoE": {"found": True, "url": "https://github.com/a/Flash-MoE", "stars": 5, "pushed_at": "2026-11-01T0",
                        "license": "MIT", "language": "C", "full_name": "a/Flash-MoE",
                        "reliability": {"skor": 70, "parcalar": {"aktiflik": 30}}}}
    tools = tool_rows(r, gh)
    assert len(tools) == 1 and tools[0]["props"]["Güvenilirlik"] == 70 and tools[0]["props"]["Durum"] == "Denenecek"
    assert "36 bin yıldız" in tools[0]["props"]["Reel iddiaları"] and "toplam: 70/100" in tools[0]["body"]
    assert [w["props"]["Ad"] for w in watch_rows(r)] == ["X"]


def test_tools_only_for_tool_categories_and_not_found_note():
    r = _r(category=Category.film_series, items=[Item(kind=ItemKind.app, name="Netflix")])
    assert tool_rows(r) == []
    r = _r(items=[Item(kind=ItemKind.repo, name="Nope")])
    row = tool_rows(r, {"Nope": {"found": False}})[0]
    assert "Güvenilirlik" not in row["props"] and "bulunamadı" in row["body"]


def test_idea_rows_by_category():
    assert idea_rows(_r(category=Category.business_idea, subtype="salon"))[0]["props"]["Tür"] == "Salon"
    fin = idea_rows(_r(category=Category.finance, subtype="strateji"))[0]
    assert fin["props"]["Tür"] == "Borsa stratejisi" and "tavsiyesi değildir" in fin["body"]
    assert idea_rows(_r(category=Category.finance, subtype="github_repo")) == []
    assert idea_rows(_r(category=Category.film_series)) == []


def test_payload_types_and_unknown_column():
    p = property_payload("arsiv", {"Başlık": "T", "Listeler": ["Hediye"], "Kaç kez atıldı": 2,
                                   "Tarih": "2026-11-28", "Reel linki": "u"})
    assert p["Başlık"]["title"][0]["text"]["content"] == "T"
    assert p["Listeler"] == {"multi_select": [{"name": "Hediye"}]} and p["Kaç kez atıldı"] == {"number": 2}
    with pytest.raises(NotionError):
        property_payload("arsiv", {"Uydurma": 1})


def test_markdown_blocks():
    b = markdown_blocks("## Başlık\n- **a** madde\n1. adım\nparagraf")
    assert [x["type"] for x in b] == ["heading_2", "bulleted_list_item", "numbered_list_item", "paragraph"]
    assert b[1]["bulleted_list_item"]["rich_text"][0]["text"]["content"] == "a madde"


class FakeHttp:
    def __init__(self, query_hits=None):
        self.posts, self.query_hits, self.n = [], query_hits or [], 0

    def post(self, url, headers, json, timeout):
        self.posts.append((url, json))
        if url.endswith("/query"):
            return SimpleNamespace(status_code=200, json=lambda: {"results": self.query_hits}, text="")
        self.n += 1
        return SimpleNamespace(status_code=200, json=lambda n=self.n: {"id": f"page{n}"}, text="")


@pytest.fixture
def env(monkeypatch):
    for k in ("ARSIV", "IZLEME", "ARACLAR", "FIKIRLER"):
        monkeypatch.setenv(f"NOTION_DS_{k}", f"ds-{k}")


def test_write_reel_links_children_and_skips_duplicates(env):
    r = _r(items=[Item(kind=ItemKind.repo, name="R")])
    rows = all_rows(r, "u", "CODE")
    http = FakeHttp()
    assert NotionClient("tok", http).write_reel(rows) == "page1"
    child = [j for u, j in http.posts if u.endswith("/pages")][1]
    assert child["parent"]["data_source_id"] == "ds-ARACLAR" and child["properties"]["Kaynak reel"] == {"relation": [{"id": "page1"}]}

    http = FakeHttp(query_hits=[{"id": "old"}])
    assert NotionClient("tok", http).write_reel(rows) == "old" and len(http.posts) == 1


def test_missing_token(monkeypatch):
    monkeypatch.delenv("NOTION_TOKEN", raising=False)
    with pytest.raises(NotionError):
        NotionClient()


def test_watch_rows_with_film_facts():
    r = _r(category=Category.film_series, items=[Item(kind=ItemKind.series, name="Animal Kingdom", year=2015)])
    facts = {"Animal Kingdom": {"found": True, "kind": "Dizi", "year": 2016, "genres": ["suç, dram"],
                                "cast": ["Ellen Barkin"], "directors": [], "summary": "Bir aile.",
                                "imdb_id": "tt1", "wiki_url": "https://w/x"}}
    row = watch_rows(r, facts)[0]
    p = row["props"]
    assert p["Yıl"] == 2016 and p["Doğrulandı"] is True and p["Türler"] == ["suç  dram"] and p["Oyuncular"] == "Ellen Barkin"
    assert "Yönetmen" not in p and "Bir aile." in row["body"] and "imdb.com/title/tt1" in row["body"]
    miss = watch_rows(r, {"Animal Kingdom": {"found": False}})[0]
    assert miss["props"]["Doğrulandı"] is False and miss["props"]["Yıl"] == 2015 and "doğrulanmadı" in miss["body"]


def test_generic_tools_and_models_are_not_tool_rows():
    r = _r(items=[Item(kind=ItemKind.app, name="Claude"), Item(kind=ItemKind.ai_model, name="Fable 5.2"),
                  Item(kind=ItemKind.app, name="Higgsfield")])
    assert [x["props"]["Ad"] for x in tool_rows(r)] == ["Higgsfield"]


def test_tool_row_uses_researched_claims_and_https():
    r = _r(claims=["a claim", "other repo claim"], items=[Item(kind=ItemKind.repo, name="R", url="github.com/a/R")])
    rv = {"R": {"label": "Doğrulandı", "claims": [{"claim": "a claim", "verdict": "dogrulandi", "evidence": "e"},
                                                  {"claim": "x", "verdict": "dogrulanamadi", "evidence": "e"}]}}
    row = tool_rows(r, {"R": {"found": False}}, rv)[0]
    assert row["props"]["Reel iddiaları"] == "• a claim" and row["props"]["Link"] == "https://github.com/a/R"
    assert tool_rows(r)[0]["props"]["Reel iddiaları"] == "• a claim\n• other repo claim"


class MergeHttp(FakeHttp):
    """Archive lookup finds nothing; tool lookup finds an existing row with one source reel."""
    def __init__(self):
        super().__init__()
        self.calls = []

    def post(self, url, headers, json, timeout):
        if url.endswith("ds-ARACLAR/query"):
            self.posts.append((url, json))
            return SimpleNamespace(status_code=200, json=lambda: {"results": [{"id": "tool1"}]}, text="")
        return super().post(url, headers, json, timeout)

    def get(self, url, headers, timeout):
        self.calls.append(("get", url))
        return SimpleNamespace(status_code=200, text="", json=lambda: {
            "properties": {"Kaynak reel": {"relation": [{"id": "older-reel"}]}}})

    def patch(self, url, headers, json, timeout):
        self.calls.append(("patch", url, json))
        return SimpleNamespace(status_code=200, json=lambda: {}, text="")


def test_same_tool_from_another_reel_is_linked_not_duplicated(env):
    rows = all_rows(_r(items=[Item(kind=ItemKind.repo, name="R")]), "u", "CODE2")
    http = MergeHttp()
    assert NotionClient("tok", http).write_reel(rows) == "page1"
    created = [j for u, j in http.posts if u.endswith("/pages")]
    assert len(created) == 1                                   # only the archive page, no duplicate tool row
    assert http.calls[-1] == ("patch", "https://api.notion.com/v1/pages/tool1",
                              {"properties": {"Kaynak reel": {"relation": [{"id": "older-reel"}, {"id": "page1"}]}}})


class RefreshHttp(FakeHttp):
    """Every lookup finds a page; records patch/delete calls."""
    def __init__(self):
        super().__init__(query_hits=[{"id": "p1"}])
        self.calls = []

    def get(self, url, headers, timeout):
        self.calls.append(("get", url))
        if "/children" in url:
            return SimpleNamespace(status_code=200, text="", json=lambda: {
                "results": [{"id": "b1", "type": "paragraph"}, {"id": "db", "type": "child_database"}],
                "has_more": False})
        return SimpleNamespace(status_code=200, text="", json=lambda: {"properties": {"Kaynak reel": {"relation": []}}})

    def delete(self, url, headers, timeout):
        self.calls.append(("delete", url))
        return SimpleNamespace(status_code=200, text="", json=lambda: {})

    def patch(self, url, headers, json, timeout):
        self.calls.append(("patch", url, json))
        return SimpleNamespace(status_code=200, text="", json=lambda: {})


def test_refresh_rewrites_existing_pages_but_keeps_owner_status(env):
    rows = all_rows(_r(items=[Item(kind=ItemKind.repo, name="R")]), "u", "CODE")
    http = RefreshHttp()
    assert NotionClient("tok", http).write_reel(rows, refresh=True) == "p1"
    patches = [c for c in http.calls if c[0] == "patch" and c[1].endswith("/pages/p1")]
    assert patches and all("Durum" not in c[2]["properties"] for c in patches)
    deleted = [c[1] for c in http.calls if c[0] == "delete"]
    assert deleted and all(u.endswith("/blocks/b1") for u in deleted)   # embedded tables are never deleted
    assert not [u for u, j in http.posts if u.endswith("/pages")]           # nothing duplicated


def test_archive_body_has_links_with_source_and_knowledge_sections():
    from reel_radar.schema import UseCases
    r = _r(items=[Item(kind=ItemKind.repo, name="R", maker="Acme"), Item(kind=ItemKind.app, name="Yok"),
                  Item(kind=ItemKind.film, name="F"), Item(kind=ItemKind.website, name="S", url="s.com")],
           use_cases=UseCases(hisse_mentoru="Haber modülüne eklenir.", is_fikri="Yaramaz, çünkü kalabalık."),
           requirements="Ücretsiz; GPU reel'de belirtilmemiş.", first_try="pip install r")
    gh = {"R": {"found": True, "url": "https://github.com/a/R", "matched_by": "name"}, "Yok": {"found": False}}
    film = {"F": {"found": True, "imdb_id": "tt1"}}
    body = archive_row(r, "https://www.instagram.com/reel/X/", "X", github=gh, film=film)["body"]
    assert "**R** (repo), yapan: Acme — https://github.com/a/R (GitHub'da birebir adla bulundu)" in body
    assert "**Yok** (app) — link yok" in body
    assert "https://www.imdb.com/title/tt1/ (IMDb" in body and "https://s.com (reel'de gösterildi)" in body
    assert "- **Hisse Mentörü:** Haber modülüne eklenir." in body and "- **İş fikri:** Yaramaz" in body
    assert "## Gereksinimler" in body and "## İlk deneme\npip install r" in body
    assert "İçerik üretimi" not in body   # empty areas are left out


def test_use_cases_as_plain_string_does_not_fail_the_reel():
    assert _r(use_cases="her yerde işe yarar").use_cases is None


def test_shared_list_merges_readers_and_never_links_archive(monkeypatch):
    """Same film from Deniz and Buğra: one row, Kime = both; shared list rows have no archive relation."""
    from reel_radar import notion_api

    calls = []

    class FakeHttp:
        def post(self, url, headers=None, json=None, timeout=None):
            calls.append(("post", url, json))
            if url.endswith("/query"):
                hit = "ortak" in url or "izl" in url
                return _Resp({"results": [{"id": "row1"}] if hit else []})
            return _Resp({"id": "new"})

        def get(self, url, headers=None, timeout=None):
            calls.append(("get", url, None))
            return _Resp({"properties": {"Kime": {"multi_select": [{"name": "Buğra"}]},
                                         "Kaynak reel": {"relation": []}}})

        def patch(self, url, headers=None, json=None, timeout=None):
            calls.append(("patch", url, json))
            return _Resp({})

    for k, v in {"NOTION_TOKEN": "t", "NOTION_DS_ARSIV": "arsiv", "NOTION_DS_IZLEME": "izl",
                 "NOTION_DS_ARACLAR": "arac", "NOTION_DS_FIKIRLER": "fik", "NOTION_DS_ORTAK": "ortak"}.items():
        monkeypatch.setenv(k, v)
    rows = {"arsiv": {"props": {"Kod": "C1", "Başlık": "t"}, "body": ""},
            "izleme": [{"props": {"Ad": "Dark", "Kime": ["Deniz", "Ortak"]}, "body": ""}],
            "araclar": [], "fikirler": [],
            "ortak": [{"props": {"Ad": "Dark", "Öneren": "Deniz"}, "body": ""}]}
    notion_api.NotionClient(http=FakeHttp()).write_reel(rows)
    kime = [c[2]["properties"]["Kime"] for c in calls if c[0] == "patch" and "Kime" in c[2].get("properties", {})]
    assert {"multi_select": [{"name": "Buğra"}, {"name": "Deniz"}, {"name": "Ortak"}]} in kime
    assert not any(c[0] == "post" and "ortak" in str(c[2]) and "Kaynak reel" in str(c[2]) for c in calls)


class _Resp:
    status_code = 200

    def __init__(self, data):
        self._data = data
        self.text = ""

    def json(self):
        return self._data
