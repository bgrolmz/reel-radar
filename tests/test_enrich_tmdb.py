from types import SimpleNamespace

import pytest

from reel_radar.enrich_tmdb import enrich_tmdb, platform_label


class FakeHttp:
    def __init__(self, search, omdb=None):
        self.search, self.omdb, self.urls = search, omdb or {}, []

    def get(self, url, params=None, timeout=None):
        self.urls.append(url)
        if url.endswith("/search/multi"):
            data = {"results": self.search}
        elif "omdbapi" in url:
            data = self.omdb
        else:
            data = {"overview": "Türkçe özet", "genres": [{"name": "Dram"}, {"name": "Suç"}],
                    "credits": {"cast": [{"name": "Ellen Barkin"}], "crew": []},
                    "created_by": [{"name": "Jonathan Lisco"}], "external_ids": {"imdb_id": "tt5574490"},
                    "watch/providers": {"results": {"TR": {"flatrate": [{"provider_name": "Netflix"},
                                                                        {"provider_name": "MUBI"}]}}}}
        return SimpleNamespace(status_code=200, json=lambda: data)


@pytest.fixture
def keys(monkeypatch):
    monkeypatch.setenv("TMDB_API_KEY", "k")
    monkeypatch.setenv("OMDB_API_KEY", "o")


def test_no_key_returns_none(monkeypatch):
    monkeypatch.delenv("TMDB_API_KEY", raising=False)
    assert enrich_tmdb("X") is None


def test_series_with_providers_and_ratings(keys):
    http = FakeHttp([{"media_type": "person", "name": "Animal Kingdom"},
                     {"media_type": "tv", "id": 7, "name": "Animal Kingdom", "first_air_date": "2016-06-14"}],
                    omdb={"imdbRating": "8.1", "Metascore": "N/A",
                          "Ratings": [{"Source": "Rotten Tomatoes", "Value": "93%"}]})
    out = enrich_tmdb("Animal Kingdom", 2016, http)
    assert out["found"] and out["kind"] == "Dizi" and out["year"] == 2016
    assert out["providers_tr"] == ["Diğer", "Netflix"] and out["directors"] == ["Jonathan Lisco"]
    assert out["imdb_rating"] == 8.1 and out["rt"] == "93%" and out["metacritic"] is None
    assert out["summary"] == "Türkçe özet"


def test_name_or_year_mismatch_is_not_found(keys):
    http = FakeHttp([{"media_type": "movie", "id": 1, "title": "Artificial", "release_date": "1999-01-01"}])
    assert enrich_tmdb("Artificial", 2026, http)["found"] is False
    assert enrich_tmdb("Other", None, http)["found"] is False


def test_platform_labels():
    assert platform_label("Amazon Prime Video") == "Prime Video" and platform_label("Max") == "HBO Max"
    assert platform_label("BluTV") == "Diğer"
