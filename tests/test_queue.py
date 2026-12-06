import pytest

from reel_radar import queue as q


def test_shortcode_variants():
    assert q.shortcode("https://www.instagram.com/reel/Df4foK_BLyW/?utm_source=x") == "Df4foK_BLyW"
    assert q.shortcode("https://instagram.com/p/DgNqqa5CNQX") == "DgNqqa5CNQX"
    assert q.shortcode("https://www.instagram.com/reels/ABC/") == "ABC"
    with pytest.raises(ValueError):
        q.shortcode("https://example.com/x")


def test_add_dedupes_and_keeps_longer_note():
    con = q.connect(":memory:")
    assert q.add(con, "https://www.instagram.com/reel/A1/", note="#dene") is True
    assert q.add(con, "https://www.instagram.com/reel/A1/?igsh=zz", note="#hediye deniz çok güzel") is False
    row = con.execute("SELECT * FROM reels").fetchone()
    assert row["times_sent"] == 2 and row["note"] == "#hediye deniz çok güzel"


def test_batch_done_failed_retry_and_skip():
    con = q.connect(":memory:")
    for c in ("A", "B", "C"):
        q.add(con, f"https://www.instagram.com/reel/{c}/")
    q.mark_done(con, "A", "p", {"title": "t"})
    q.mark_failed(con, "B", "503")
    q.mark_failed(con, "C", "photo post", skip=True)
    assert [r["shortcode"] for r in q.next_batch(con, 10)] == ["B"]  # failed retried, skipped not
    q.mark_failed(con, "B", "503")
    q.mark_failed(con, "B", "503")
    assert q.next_batch(con, 10) == []                                # gave up after MAX_ATTEMPTS
    assert q.stats(con) == {"done": 1, "failed": 1, "skipped": 1}


def test_next_batch_newest_first_undated_last(tmp_path):
    con = q.connect(tmp_path / "q.db")
    q.add(con, "https://www.instagram.com/p/OLDPOST000/", sent_at="")
    q.add(con, "https://www.instagram.com/reel/OLDREEL000/", sent_at="2026-01-01T00:00:00+00:00")
    q.add(con, "https://www.instagram.com/reel/NEWREEL000/", sent_at="2026-11-01T00:00:00+00:00")
    assert [r["shortcode"] for r in q.next_batch(con, 10)] == ["NEWREEL000", "OLDREEL000", "OLDPOST000"]


def test_live_reels_jump_ahead_of_history():
    con = q.connect(":memory:")
    q.add(con, "https://www.instagram.com/reel/OLD1/", sender="owner.account", sent_at="2025-01-01T00:00:00")
    q.add(con, "https://cdn.example/v.mp4", sender="ben:owner.account", sent_at="2026-11-29T12:10:00", code="v9")
    assert [r["shortcode"] for r in q.next_batch(con, 2)] == ["v9", "OLD1"]


def test_live_reel_stays_first_after_a_failed_attempt():
    con = q.connect(":memory:")
    q.add(con, "https://www.instagram.com/reel/OLD2/", sender="owner.account")
    q.add(con, "https://cdn.example/v.mp4", sender="ben:owner.account", code="v8")
    q.mark_failed(con, "v8", "timeout")
    assert q.next_batch(con, 1)[0]["shortcode"] == "v8"
