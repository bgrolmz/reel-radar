from types import SimpleNamespace

from reel_radar.enrich_film import enrich_title


def _snak_id(q):
    return {"mainsnak": {"datavalue": {"value": {"id": q}}}}


ENTITY = {"claims": {"P31": [_snak_id("Q5398426")], "P577": [{"mainsnak": {"datavalue": {"value": {"time": "+2016-06-14T00:00:00Z"}}}}],
                     "P136": [_snak_id("G1")], "P57": [], "P161": [_snak_id("C1"), _snak_id("C2")],
                     "P345": [{"mainsnak": {"datavalue": {"value": "tt5574490"}}}]},
          "sitelinks": {"enwiki": {"title": "Animal Kingdom (TV series)"}}}


class FakeHttp:
    def __init__(self, search):
        self.search = search

    def get(self, url, params=None, headers=None, timeout=None):
        params = params or {}
        if params.get("action") == "wbsearchentities":
            data = {"search": self.search}
        elif params.get("action") == "wbgetentities" and params.get("props") == "labels":
            data = {"entities": {"G1": {"labels": {"tr": {"value": "suç draması"}}},
                                 "C1": {"labels": {"en": {"value": "Ellen Barkin"}}},
                                 "C2": {"labels": {"en": {"value": "Finn Cole"}}}}}
        elif params.get("action") == "wbgetentities":
            data = {"entities": {"Q1": ENTITY, "Q2": {"claims": {"P31": [_snak_id("Q5")]}}}}
        else:  # wikipedia summary
            data = {"extract": "A crime drama.", "content_urls": {"mobile": {"page": "https://en.m.wikipedia.org/x"}}}
        return SimpleNamespace(status_code=200, json=lambda: data)


def test_finds_series_with_cast_and_summary():
    http = FakeHttp([{"id": "Q2", "label": "Animal Kingdom"}, {"id": "Q1", "label": "Animal Kingdom"}])
    out = enrich_title("Animal Kingdom", 2016, http)
    assert out["found"] and out["kind"] == "Dizi" and out["year"] == 2016 and out["imdb_id"] == "tt5574490"
    assert out["cast"] == ["Ellen Barkin", "Finn Cole"] and out["genres"] == ["suç draması"]
    assert out["summary"] == "A crime drama."


def test_rejects_wrong_year_and_wrong_name():
    http = FakeHttp([{"id": "Q1", "label": "Animal Kingdom"}])
    assert enrich_title("Animal Kingdom", 1990, http)["found"] is False
    assert enrich_title("Animal Farm", None, FakeHttp([{"id": "Q1", "label": "Animal Kingdom"}]))["found"] is False


def test_network_error_is_not_fatal():
    class Boom:
        def get(self, *a, **k):
            raise ConnectionError("offline")
    out = enrich_title("X", None, Boom())
    assert out["found"] is False and "offline" in out["error"]
