from datetime import datetime, timezone
from types import SimpleNamespace

from reel_radar.enrich_github import enrich_repo, find_repo, reliability

NOW = datetime(2026, 11, 29, tzinfo=timezone.utc)
REPO = {"name": "Flash-MoE", "full_name": "x/Flash-MoE", "html_url": "https://github.com/x/Flash-MoE",
        "stargazers_count": 1000, "forks_count": 10, "open_issues_count": 3,
        "license": {"spdx_id": "MIT"}, "created_at": "2026-01-01T00:00:00Z",
        "pushed_at": "2026-11-20T00:00:00Z", "archived": False}


class FakeHttp:
    def __init__(self, status=200, payload=None):
        self.status, self.payload, self.calls = status, payload, []

    def get(self, url, params=None, headers=None, timeout=None):
        self.calls.append((url, params))
        return SimpleNamespace(status_code=self.status, json=lambda: self.payload)


def test_search_accepts_only_exact_name_match():
    http = FakeHttp(payload={"items": [{"name": "flash-attention", "stargazers_count": 9e9}, REPO]})
    assert find_repo("flash moe", http=http)["full_name"] == "x/Flash-MoE"
    http = FakeHttp(payload={"items": [{"name": "flash-attention"}]})
    assert find_repo("Flash-MoE", http=http) is None


def test_url_from_reel_is_used_directly():
    http = FakeHttp(payload=REPO)
    find_repo("anything", "see github.com/x/Flash-MoE.git", http=http)
    assert http.calls[0][0].endswith("/repos/x/Flash-MoE")


def test_reliability_parts_are_explainable():
    r = reliability(REPO, NOW)
    assert r["parcalar"] == {"aktiflik": 30, "populerlik": 20, "olgunluk": 20, "lisans": 10, "arsivlenmemis": 10}
    assert r["skor"] == 90
    assert reliability(dict(REPO, stargazers_count=10), NOW)["parcalar"]["populerlik"] == 10
    assert reliability(dict(REPO, stargazers_count=10**6), NOW)["parcalar"]["populerlik"] == 30
    dead = dict(REPO, pushed_at="2024-01-01T00:00:00Z", archived=True, license=None, stargazers_count=0)
    assert reliability(dead, NOW)["skor"] == 20  # only maturity left


def test_enrich_not_found_and_network_error():
    assert enrich_repo("Nope", http=FakeHttp(payload={"items": []}))["found"] is False

    class Boom:
        def get(self, *a, **k):
            raise ConnectionError("offline")
    out = enrich_repo("X", http=Boom())
    assert out["found"] is False and "offline" in out["error"]


def test_strict_match_needs_a_popular_repo():
    toy = dict(REPO, name="Notion", stargazers_count=3)
    assert find_repo("Notion", http=FakeHttp(payload={"items": [toy]}), strict=True) is None
    assert find_repo("Notion", http=FakeHttp(payload={"items": [toy]}))["name"] == "Notion"   # repo items: as before
    big = dict(REPO, name="TimesFM", stargazers_count=5000)
    out = enrich_repo("TimesFM", http=FakeHttp(payload={"items": [big]}), now=NOW, strict=True)
    assert out["found"] and out["matched_by"] == "name+stars"


def test_rate_limit_is_an_error_not_not_found():
    out = enrich_repo("X", http=FakeHttp(status=403, payload={}))
    assert out["found"] is False and "403" in out["error"]
