import json
from datetime import date

from reel_radar.dates import due, found_in_source, has_hint, remind, resolve
from reel_radar.notion_map import all_rows, date_rows
from reel_radar.schema import ReelAnalysis


def _reel(deadlines, transcript="Son başvuru 29 Ocak 2027, kaçırma.", **kw):
    return ReelAnalysis.model_validate({"category": "learning", "title": "Burs", "summary": "Bir burs.",
                                        "transcript": transcript, "deadlines": deadlines, **kw})


def test_resolve_checks_the_calendar_and_fills_a_missing_year_from_send_date():
    assert resolve("2027-01-29", "2026-12-02") == date(2027, 1, 29)
    assert resolve("2027-02-30", "2026-12-02") is None          # not a real day
    assert resolve("2031-01-01", "2026-12-02") is None          # implausible year
    assert resolve("--01-29", "2026-12-02") == date(2027, 1, 29)  # next January, not last
    assert resolve("--11-25", "2026-12-02") == date(2026, 11, 25)  # a week ago: same year (grace)
    assert resolve("gelecek hafta", "2026-12-02") is None


def test_quote_is_checked_against_caption_and_transcript():
    assert found_in_source("son başvuru 29 Ocak", "", "SON BAŞVURU 29 OCAK 2027!")
    assert not found_in_source("1 Mart", "caption", "transcript")
    assert not found_in_source("", "x", "y")


def test_hint_skips_version_numbers_but_sees_dates():
    assert not has_hint(_reel([], transcript="Opus 5.5 ve Fable 5.2 çıktı"))
    assert has_hint(_reel([], transcript="29 Ocak'ta vizyonda"))
    assert has_hint(_reel([], transcript="kayıt"), caption="Son başvuru: 15.01.2027")


def test_date_rows_mark_unverified_dates_and_past_ones():
    r = _reel([{"what": "Burs son başvuru", "date": "2027-01-29", "kind": "basvuru", "quote": "Son başvuru 29 Ocak 2027"},
               {"what": "Ekrandaki etkinlik", "date": "--12-10", "kind": "etkinlik", "quote": "10 Aralık"},
               {"what": "Eski", "date": "2026-11-20", "kind": "diger", "quote": ""},
               {"what": "Bozuk", "date": "yarın", "quote": "yarın"}])
    rows = date_rows(r, "https://www.instagram.com/reel/X/", "2026-12-02", today=date(2026, 12, 2))
    p = [x["props"] for x in rows]
    assert [x["Ad"] for x in p] == ["Burs son başvuru", "Ekrandaki etkinlik", "Eski"]
    assert p[0]["Tarih"] == "2027-01-29" and p[0]["Tür"] == "Başvuru" and p[0]["Kontrol"] == "Reel'de geçiyor"
    assert p[1]["Tarih"] == "2026-12-10" and p[1]["Kontrol"] == "Kontrol et"
    assert p[2]["Durum"] == "Geçti" and p[0]["Durum"] == "Bekliyor"


def test_all_rows_has_dates_table_and_archive_section():
    r = _reel([{"what": "Burs", "date": "2027-01-29", "quote": "29 Ocak 2027"}])
    rows = all_rows(r, "https://www.instagram.com/reel/X/", "X", sent_at="2026-12-02")
    assert rows["tarihler"][0]["props"]["Tarih"] == "2027-01-29"
    assert "Önemli tarihler" in rows["arsiv"]["body"]


def test_due_reminds_once_per_threshold_and_skips_done():
    today = date(2026, 12, 2)
    rows = [{"id": "a", "what": "Burs", "date": "2026-12-07", "status": "Bekliyor"},
            {"id": "b", "what": "Sınav", "date": "2026-12-03", "status": None},
            {"id": "c", "what": "Bitti", "date": "2026-12-02", "status": "Yapıldı"},
            {"id": "d", "what": "Uzak", "date": "2026-12-30", "status": None}]
    got = due(rows, today, set())
    assert [line for _, line in got] == ["Sınav — yarın (03.12)", "Burs — 5 gün kaldı (07.12)"]
    assert due(rows, today, {"a:7", "b:7", "b:1"}) == []
    assert [line for _, line in due(rows, date(2026, 12, 6), {"a:7"})] == ["Burs — yarın (07.12)"]


def test_remind_pops_once_and_remembers(tmp_path):
    rows = [{"id": "a", "what": "Burs", "date": "2026-12-03", "status": "Bekliyor"}]
    shown = []
    fetch = lambda start, end: rows
    assert remind(fetch, tmp_path, date(2026, 12, 2), alert=lambda t, m: shown.append(m))
    assert remind(fetch, tmp_path, date(2026, 12, 2), alert=lambda t, m: shown.append(m)) == []
    assert len(shown) == 1 and "Burs" in shown[0]
    assert "a:1" in json.loads((tmp_path / ".reminded.json").read_text())
    assert "Burs" in (tmp_path / "YAKLASAN_TARIHLER.txt").read_text(encoding="utf-8")


def test_dates_command_asks_only_for_reels_with_date_words(tmp_path, monkeypatch):
    from reel_radar import dates as d, pipeline as p, queue as q
    from reel_radar.schema import Deadline
    db = tmp_path / "r.db"
    con = q.connect(db)
    for code, text in (("A", "Son başvuru 29 Ocak 2027"), ("B", "Opus 5.5 çıktı")):
        q.add(con, f"https://www.instagram.com/reel/{code}/", code=code)
        q.mark_done(con, code, "x", _reel([], transcript=text).model_dump(mode="json"), {})
    asked = []

    def fake_extract(r, caption, chain):
        asked.append(r.transcript)
        return [Deadline(what="Burs", date="2027-01-29", quote="29 Ocak 2027")], "fake"

    monkeypatch.setattr(d, "extract", fake_extract)
    monkeypatch.setattr(p, "build_chain", lambda *a: [])
    assert p.main(["--db", str(db), "dates"]) == 0
    assert asked == ["Son başvuru 29 Ocak 2027"]          # B had no date words: no request
    rows = {r["shortcode"]: r for r in q.connect(db).execute("SELECT * FROM reels")}
    assert json.loads(rows["A"]["result_json"])["deadlines"][0]["date"] == "2027-01-29"
    assert all(json.loads(r["enrich_json"])["dates_checked"] for r in rows.values())
    assert p.main(["--db", str(db), "dates"]) == 0 and len(asked) == 1  # not asked twice
