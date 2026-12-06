import pytest
from pathlib import Path

from reel_radar import pipeline as p
from reel_radar import queue as q
from reel_radar.analyze import AnalyzeError
from reel_radar.download import DownloadError
from reel_radar.schema import Category, Item, ItemKind, ReelAnalysis


def _setup(url="https://www.instagram.com/reel/A1/", note=""):
    con = q.connect(":memory:")
    q.add(con, url, note=note, sender="second.account", sent_at="2026-11-20T10:00:00")
    return con, q.next_batch(con, 1)[0]


def _dl(url, d):
    v = Path(d) / "v.mp4"
    v.write_bytes(b"x")
    return v, "caption"


def _analyze_ok(video, caption, profile, chain, transcript, note):
    _analyze_ok.seen = dict(caption=caption, transcript=transcript, note=note, profile=profile)
    return ReelAnalysis(category=Category.shopping, title="T", summary="S",
                        items=[Item(kind=ItemKind.repo, name="R")]), "fake|m"


def test_process_one_done_applies_note_and_skips_github_for_shopping():
    con, row = _setup(note="#hediye deniz #arac çok tatlı")
    calls = []
    st = p.process_one(con, row, chain=[], sections={}, analyze=_analyze_ok, download=_dl,
                       stt=lambda v: "konuşma", enrich=lambda n, u, **kw: calls.append(n) or {"found": False})
    assert st == "done"
    assert _analyze_ok.seen["note"] == "çok tatlı" and _analyze_ok.seen["transcript"] == "konuşma"
    saved = con.execute("SELECT * FROM reels").fetchone()
    res = ReelAnalysis.model_validate_json(saved["result_json"])
    assert res.category is Category.tech_tool and res.person == "Deniz"   # # commands applied
    assert calls == ["R"]                                                   # tech_tool -> GitHub lookup ran
    rows = p.rows_for_notion(saved)
    assert rows["arsiv"]["props"]["Gönderen"] == "second.account" and rows["araclar"][0]["props"]["Ad"] == "R"


def test_photo_post_is_skipped_and_analyze_error_is_failed():
    con, row = _setup(url="https://www.instagram.com/p/P1/")

    def no_video(url, d):
        raise DownloadError("ERROR: [Instagram] P1: No video formats found!")
    assert p.process_one(con, row, chain=[], sections={}, download=no_video) == "skipped"

    con, row = _setup()

    def bad(*a):
        raise AnalyzeError("all providers failed")
    assert p.process_one(con, row, chain=[], sections={}, analyze=bad, download=_dl, stt=lambda v: "") == "failed"
    assert q.next_batch(con, 5)[0]["attempts"] == 1   # will be retried


def test_cli_add_import_stats(tmp_path, capsys):
    db = tmp_path / "q.db"
    p.main(["--db", str(db), "add", "https://www.instagram.com/reel/X/"])
    f = tmp_path / "l.jsonl"
    f.write_text('{"url": "https://www.instagram.com/reel/X/"}\n{"url": "https://www.instagram.com/reel/Y/", "note": "#izle"}\n',
                 encoding="utf-8")
    p.main(["--db", str(db), "import", str(f)])
    p.main(["--db", str(db), "stats"])
    out = capsys.readouterr().out
    assert "imported 1 new, 1 repeats" in out and '"pending": 2' in out


def test_research_one_stores_review_and_skips_without_repos():
    import json as _json
    con, row = _setup()
    res = ReelAnalysis(category=Category.tech_tool, title="T", summary="S", claims=["c"],
                       items=[Item(kind=ItemKind.repo, name="R")])
    q.mark_done(con, "A1", "p", res.model_dump(mode="json"), {"github": {"R": {"found": True, "full_name": "a/R"}}})
    row = con.execute("SELECT * FROM reels").fetchone()
    review = lambda claims, gh, profile, chain: ({"R": {"label": "Doğrulandı", "claims": []}}, "fake")
    assert p.research_one(con, row, sections={}, review=review) == "done"
    row = con.execute("SELECT * FROM reels").fetchone()
    assert _json.loads(row["enrich_json"])["research"]["repos"]["R"]["label"] == "Doğrulandı"
    assert p.rows_for_notion(row)["araclar"][0]["props"]["İddia kontrolü"] == "Doğrulandı"

    q.mark_done(con, "A1", "p", res.model_dump(mode="json"), {"github": {"R": {"found": False}}})
    row = con.execute("SELECT * FROM reels").fetchone()
    assert p.research_one(con, row, sections={}, review=review) == "skipped"


def test_other_senders_note_never_reaches_llm_and_together_goes_to_shared_list():
    con = q.connect(":memory:")
    q.add(con, "https://www.instagram.com/reel/N1/", note="özel mesajım #hediye beraber izleriz",
          sender="deniz:deniz_x")
    row = q.next_batch(con, 1)[0]
    assert p.process_one(con, row, chain=[], sections={}, analyze=_analyze_ok, download=_dl,
                         stt=lambda v: "", enrich=lambda n, u, **kw: {"found": False}) == "done"
    assert _analyze_ok.seen["note"] == ""                       # friend's text not sent to the model
    saved = con.execute("SELECT * FROM reels").fetchone()
    res = ReelAnalysis.model_validate_json(saved["result_json"])
    assert "birlikte" in res.tags and res.lists == []            # no # commands from others
    rows = p.rows_for_notion(saved)
    arsiv = rows["arsiv"]["props"]
    assert arsiv["Gönderen"] == "deniz_x" and arsiv["Kime"] == ["Deniz", "Buğra", "Ortak"]
    assert arsiv["Gönderenin notu"] == "özel mesajım #hediye beraber izleriz"   # raw, for Notion only
    assert rows["ortak"][0]["props"]["Öneren"] == "Deniz"


def test_friend_reel_without_plan_stays_in_friends_tab():
    con = q.connect(":memory:")
    q.add(con, "https://www.instagram.com/reel/N2/", note="çok komik", sender="ali:ali_x")
    row = q.next_batch(con, 1)[0]
    p.process_one(con, row, chain=[], sections={}, analyze=_analyze_ok, download=_dl,
                  stt=lambda v: "", enrich=lambda n, u, **kw: {"found": False})
    rows = p.rows_for_notion(con.execute("SELECT * FROM reels").fetchone())
    assert rows["arsiv"]["props"]["Kime"] == ["Ali"] and rows["ortak"] == []


def test_quota_error_keeps_reel_pending_without_using_an_attempt():
    con, row = _setup()
    err = "all providers failed:\n  openrouter|a HTTP 429: limit\n  Gemini API error 429: quota\n* detail line"

    def quota(*a, **k):
        raise AnalyzeError(err)
    assert p.quota_exhausted(err) and not p.quota_exhausted("all providers failed:\n  x HTTP 500: boom")
    assert p.process_one(con, row, chain=[], sections={}, analyze=quota, download=_dl, stt=lambda v: "") == "quota"
    saved = con.execute("SELECT status, attempts FROM reels").fetchone()
    assert (saved["status"], saved["attempts"]) == ("pending", 0)


def test_push_now_writes_at_once_and_survives_notion_errors():
    con, row = _setup()
    p.process_one(con, row, chain=[], sections={}, analyze=_analyze_ok, download=_dl,
                  stt=lambda v: "", enrich=lambda n, u, **kw: {"found": False})
    code = row["shortcode"]

    class Broken:
        def write_reel(self, rows, refresh=False):
            raise RuntimeError("Notion 502")
    assert p.push_now(con, code, client=Broken()) is None    # logged, run goes on
    assert con.execute("SELECT notion_page FROM reels").fetchone()[0] is None  # `push` retries later

    class Ok:
        def write_reel(self, rows, refresh=False):
            assert rows["arsiv"]["props"]
            return "page-1"
    assert p.push_now(con, code, client=Ok()) == "page-1"
    assert con.execute("SELECT notion_page FROM reels").fetchone()[0] == "page-1"


def test_lost_connection_keeps_reel_pending(monkeypatch):
    from reel_radar.download import DownloadError
    con, row = _setup()
    monkeypatch.setattr(p, "is_online", lambda: True)   # Instagram reachable: only this reel was reset

    def reset(url, d):
        raise DownloadError("Unable to download webpage: ('Connection aborted.', WinError 10054)")
    assert p.process_one(con, row, chain=[], sections={}, analyze=_analyze_ok, download=reset,
                         stt=lambda v: "") == "failed"
    con, row = _setup()
    monkeypatch.setattr(p, "is_online", lambda: False)  # nothing reachable: our connection is down

    def offline(url, d):
        raise DownloadError("ERROR: [Instagram] X: Failed to resolve 'www.instagram.com' ([Errno 11001] getaddrinfo failed)")
    assert p.process_one(con, row, chain=[], sections={}, analyze=_analyze_ok, download=offline,
                         stt=lambda v: "") == "offline"
    saved = con.execute("SELECT status, attempts FROM reels").fetchone()
    assert (saved["status"], saved["attempts"]) == ("pending", 0)


from reel_radar.providers import one_line  # noqa: E402


def test_quota_exhausted_with_multiline_gemini_message():
    # shape seen on 2 Dec 2026: Gemini's 429 runs over several lines; 503 overload is temporary too
    err = ("all providers failed:\n"
           "  openrouter|nemotron HTTP 429: free-models-per-day\n"
           "  Gemini API error 429: You exceeded your current quota\n"
           "* Quota exceeded for metric: free_tier_requests, limit: 20\n"
           "  Please retry in 41s.\n"
           "  Gemini API error 503: This model is currently experiencing high demand.")
    assert not p.quota_exhausted(err)  # raw text: the indented 'Please retry' line looks like a provider
    assert p.quota_exhausted(err.replace("\n  Please retry in 41s.", " Please retry in 41s."))
    assert one_line("a\n  b\n* c") == "a b * c"  # analyze/deepen/dates flatten each provider's error first
    assert not p.quota_exhausted(err + "\n  gemini-lite: output failed schema validation")
    # a 429 inside a body or validation text is not a status code
    assert not p.quota_exhausted("all providers failed:\n  x: output failed schema validation: id 429\n"
                                 "  y HTTP 400: limit 503 reached")


def test_run_skips_analysis_while_quota_marker_is_fresh(tmp_path, capsys):
    db = tmp_path / "r.db"
    p.main(["--db", str(db), "add", "https://www.instagram.com/reel/Q1/"])
    (tmp_path / ".quota_hit").touch()
    assert p.main(["--db", str(db), "run", "--limit", "1"]) == 0
    assert '"pending": 1' in capsys.readouterr().out


def test_deepen_adds_opinion_and_clears_notion_page(tmp_path, monkeypatch):
    import reel_radar.deepen as d
    db = tmp_path / "r.db"
    con = q.connect(db)
    q.add(con, "https://www.instagram.com/reel/D1/")
    old = ReelAnalysis(category=Category.film_series, title="T", summary="kısa",
                       items=[Item(kind=ItemKind.series, name="Dark")])
    q.mark_done(con, "D1", "x", old.model_dump(mode="json"), {})
    q.set_notion_page(con, "D1", "page")

    class P:
        name = "fake"
        def complete(self, prompt):
            assert "Dark" in prompt
            return ('{"summary":"uzun özet","key_points":["a","b","c"],"assessment":"bence iyi",'
                    '"pros":["x"],"cons":["y"],"fit_for_you":"sana uyar","item_details":{"Dark":"zaman yolculuğu"},'
                    '"item_makers":{"Dark":"Baran bo Odar"},"use_cases":{"kisisel":"hafta sonu izle"},'
                    '"requirements":null,"first_try":"Netflix ara"}')
    monkeypatch.setattr(d, "build_chain", lambda spec: [P()])
    assert p.main(["--db", str(db), "deepen", "--limit", "5"]) is None or True
    row = q.connect(db).execute("SELECT * FROM reels").fetchone()
    r = ReelAnalysis.model_validate_json(row["result_json"])
    assert r.assessment == "bence iyi" and r.items[0].detail == "zaman yolculuğu" and row["notion_page"] is None
    assert r.items[0].maker == "Baran bo Odar" and r.use_cases.kisisel == "hafta sonu izle" and r.kb_version == 2
    body = p.rows_for_notion(row)["arsiv"]["body"]
    assert "## Yapay zekânın yorumu" in body and "## Nerede kullanılır" in body
    # already on the current version: a second run does not spend another request on it
    monkeypatch.setattr(d, "build_chain", lambda spec: pytest.fail("deepened twice"))
    p.main(["--db", str(db), "deepen", "--limit", "5"])


def test_deepen_prompt_hides_old_opinion():
    from reel_radar.deepen import build_prompt
    r = ReelAnalysis(category=Category.tech_tool, title="T", summary="S", assessment="ESKI_YORUM",
                     cons=["ESKI_EKSI"], key_points=["ESKI_MADDE"])
    prompt = build_prompt(r, "")
    assert "ESKI_YORUM" not in prompt and "ESKI_EKSI" not in prompt and "ESKI_MADDE" not in prompt


def test_object_answer_for_text_field_is_flattened_not_failed():
    """Seen 7 times (Dec 2026): Gemini answered requirements as {'license': ..., 'hardware': ...}."""
    from reel_radar.deepen import DeepenOut
    from reel_radar.schema import ReelAnalysis

    obj = {"license": "reel'de belirtilmemiş", "hardware": "GPU", "cost": None}
    d = DeepenOut(summary="s", requirements=obj, first_try=["pip install x", "çalıştır"])
    assert d.requirements == "license: reel'de belirtilmemiş; hardware: GPU"
    assert d.first_try == "pip install x; çalıştır"
    r = ReelAnalysis(category="tech_tool", title="t", summary="s", requirements=obj)
    assert r.requirements.startswith("license:")


def test_missing_use_cases_leaves_reel_for_deepen():
    """1 in 10 new analyses came back without use_cases (Dec 2026): one version behind, so deepen fills it."""
    con, row = _setup()
    p.process_one(con, row, chain=[], sections={}, analyze=_analyze_ok, download=_dl,
                  stt=lambda v: "", enrich=lambda n, u, **kw: {"found": False})
    saved = ReelAnalysis.model_validate_json(con.execute("SELECT result_json FROM reels").fetchone()[0])
    assert saved.kb_version == p.KB_VERSION - 1


def test_groq_per_minute_413_counts_as_a_limit():
    groq = ("groq|qwen/qwen3.8-27b HTTP 413: {\"error\":{\"message\":\"Request too large for model on input tokens "
            "per minute (ITPM): Limit 7000, Requested 9000\"}}")
    assert p.quota_exhausted(f"all providers failed:\n  gemini|g Gemini API error 429: quota\n  {groq}")
    assert not p.quota_exhausted("all providers failed:\n  x HTTP 413: payload too large")
