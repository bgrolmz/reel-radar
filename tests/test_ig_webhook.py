import json
from datetime import datetime, timezone

from reel_radar import queue as q
from reel_radar.download import is_direct_video
from reel_radar.ig_webhook import messaging_items, pull

T0 = int(datetime(2026, 11, 29, 10, 0, tzinfo=timezone.utc).timestamp() * 1000)
SENDERS = {"owner.account": "ben"}


def body(sender, ts, text=None, att=None, echo=False, mid="m"):
    msg = {"mid": mid}
    if text:
        msg["text"] = text
    if att:
        msg["attachments"] = [att]
    if echo:
        msg["is_echo"] = True
    return json.dumps({"object": "instagram", "entry": [{"id": "radar", "time": ts, "messaging": [
        {"sender": {"id": sender}, "recipient": {"id": "radar"}, "timestamp": ts, "message": msg}]}]})


REEL_CDN = {"type": "ig_reel", "payload": {"url": "https://scontent.cdninstagram.com/v/x.mp4?sig=1",
                                           "title": "reel caption", "reel_video_id": "987"}}


def test_messaging_items_cdn_reel_pasted_link_and_echo():
    a = messaging_items(body("u1", T0, att=REEL_CDN))[0]
    assert a["reels"] == [{"url": REEL_CDN["payload"]["url"], "title": "reel caption", "code": "v987"}]
    b = messaging_items(body("u1", T0, text="https://www.instagram.com/reel/ABC123/?dmpr=x"))[0]
    assert b["reels"][0]["url"].startswith("https://www.instagram.com/reel/ABC123") and b["text"] == ""
    assert messaging_items(body("radar", T0, text="hi", echo=True)) == []


class Box:
    def __init__(self, events):
        self.evs, self.acked = events, []

    def events(self):
        return [e for e in self.evs if e["key"] not in self.acked]

    def ack(self, keys):
        self.acked += keys


class Graph:
    def _get(self, path, params):
        return {"username": {"u1": "owner.account", "u2": "stranger"}[path]}


def test_pull_queues_reel_with_note_ignores_stranger_and_waits_for_fresh():
    con = q.connect(":memory:")
    box = Box([
        {"key": "e1", "body": body("u1", T0, att=REEL_CDN, mid="1")},
        {"key": "e2", "body": body("u1", T0 + 60_000, text="#dene güzel", mid="2")},
        {"key": "e3", "body": body("u2", T0 + 70_000, att=REEL_CDN, mid="3")},
        {"key": "e4", "body": body("u1", T0 + 25 * 60_000, text="https://www.instagram.com/reel/NEW1/", mid="4")},
    ])
    now = datetime(2026, 11, 29, 10, 30, tzinfo=timezone.utc)
    s = pull(con, box, Graph(), SENDERS, own_id="radar", now=now)
    assert s == {"events": 4, "new": 1, "repeats": 0, "ignored": 1, "waiting": 1}
    row = con.execute("SELECT * FROM reels").fetchone()
    assert (row["shortcode"], row["note"], row["sender"], row["caption"]) == ("v987", "#dene güzel",
                                                                             "ben:owner.account", "reel caption")
    assert box.acked == ["e1", "e2", "e3"]                     # fresh e4 stays for next pull
    later = datetime(2026, 11, 29, 11, 0, tzinfo=timezone.utc)
    assert pull(con, box, Graph(), SENDERS, own_id="radar", now=later)["new"] == 1


def test_late_note_attaches_to_pending_reel():
    con = q.connect(":memory:")
    now = datetime(2026, 11, 29, 10, 30, tzinfo=timezone.utc)
    box = Box([{"key": "e1", "body": body("u1", T0, att=REEL_CDN, mid="1")}])
    pull(con, box, Graph(), SENDERS, now=now)
    box.evs.append({"key": "e2", "body": body("u1", T0 + 5 * 60_000, text="geç gelen not", mid="2")})
    pull(con, box, Graph(), SENDERS, now=now)
    assert con.execute("SELECT note FROM reels").fetchone()["note"] == "geç gelen not"


def test_is_direct_video():
    assert is_direct_video("https://scontent.cdninstagram.com/v/x.mp4")
    assert not is_direct_video("https://www.instagram.com/reel/ABC/")


def test_old_db_gets_caption_column(tmp_path):
    import sqlite3
    db = tmp_path / "old.db"
    c = sqlite3.connect(db)
    c.execute("CREATE TABLE reels (shortcode TEXT PRIMARY KEY, url TEXT NOT NULL, note TEXT DEFAULT '', "
              "sender TEXT DEFAULT '', sent_at TEXT DEFAULT '', times_sent INTEGER DEFAULT 1, "
              "status TEXT DEFAULT 'pending', attempts INTEGER DEFAULT 0, provider TEXT, result_json TEXT, "
              "enrich_json TEXT, error TEXT, notion_page TEXT, updated_at TEXT)")
    c.commit(); c.close()
    con = q.connect(db)
    assert q.add(con, "https://x.cdn/v.mp4", code="v1", caption="cap")


def test_share_button_ig_post_payload():
    att = {"type": "ig_post", "payload": {"ig_post_media_id": "182", "title": "cap",
                                          "url": "https://lookaside.fbsbx.com/ig_messaging_cdn/?asset_id=182&signature=x"}}
    r = messaging_items(body("u1", T0, att=att))[0]["reels"][0]
    assert r["code"] == "v182" and r["title"] == "cap" and is_direct_video(r["url"])


def test_pull_keeps_local_copy_of_cdn_video(tmp_path, monkeypatch):
    import reel_radar.ig_webhook as w

    def fake_dl(url, d):
        d.mkdir(parents=True, exist_ok=True)
        (d / "reel.mp4").write_bytes(b"v")
        return d / "reel.mp4"
    monkeypatch.setattr(w, "download_direct", fake_dl)
    con = q.connect(":memory:")
    box = Box([{"key": "e1", "body": body("u1", T0, att=REEL_CDN, mid="1")}])
    pull(con, box, Graph(), SENDERS, now=datetime(2026, 11, 29, 11, 0, tzinfo=timezone.utc), media_dir=tmp_path)
    url = con.execute("SELECT url FROM reels").fetchone()["url"]
    assert url == str(tmp_path / "v987.mp4") and (tmp_path / "v987.mp4").read_bytes() == b"v"
    from reel_radar.download import download_reel
    assert download_reel(url, tmp_path / "x")[0] == tmp_path / "v987.mp4"
