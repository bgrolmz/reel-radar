import json
import zipfile

from reel_radar.export_parser import extract_reels, find_thread, fix_text, main


def _mojibake(s):
    return s.encode("utf-8").decode("latin-1")


MSGS = [
    {"sender_name": "A", "timestamp_ms": 1_000_000, "share": {"link": "https://www.instagram.com/reel/R1/?igsh=x"}},
    {"sender_name": "A", "timestamp_ms": 1_060_000, "content": _mojibake("#hediye deniz çok güzel")},
    {"sender_name": "B", "timestamp_ms": 1_070_000, "content": "haha"},
    {"sender_name": "B", "timestamp_ms": 2_000_000, "share": {"link": "https://www.instagram.com/p/P1/"}},
    {"sender_name": "B", "timestamp_ms": 2_000_000 + 11 * 60 * 1000, "content": "too late to be a note"},
    {"sender_name": "A", "timestamp_ms": 3_000_000, "content": "bak https://www.instagram.com/reels/R2/ bu"},
]


def test_fix_text_repairs_instagram_encoding():
    assert fix_text(_mojibake("şükran ığdır")) == "şükran ığdır" and fix_text("plain") == "plain"


def test_extract_reels_with_notes_and_window():
    out = extract_reels(MSGS)
    assert [r["url"] for r in out] == ["https://www.instagram.com/reel/R1", "https://www.instagram.com/p/P1",
                                       "https://www.instagram.com/reels/R2"]
    assert out[0]["note"] == "#hediye deniz çok güzel" and out[0]["sender"] == "A"
    assert out[1]["note"] == ""          # text came after 10 minutes
    assert out[0]["sent_at"].startswith("1970-01-01T00:16")


def test_find_thread_in_zip_and_cli(tmp_path):
    z = tmp_path / "export.zip"
    with zipfile.ZipFile(z, "w") as f:
        f.writestr("your_instagram_activity/messages/inbox/b_123/message_1.json",
                   json.dumps({"participants": [{"name": "A"}, {"name": _mojibake("Büşra")}], "messages": MSGS}))
        f.writestr("your_instagram_activity/messages/inbox/other_9/message_1.json",
                   json.dumps({"participants": [{"name": "A"}, {"name": "X"}], "messages": MSGS[:1]}))
    assert len(find_thread(z, "büşra")) == len(MSGS)
    out = tmp_path / "o.jsonl"
    assert main([str(z), "--with", "Büşra", str(out)]) == 0
    assert len(out.read_text(encoding="utf-8").splitlines()) == 3
