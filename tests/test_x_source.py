import json

from reel_radar import pipeline as p
from reel_radar import queue as q
from reel_radar import x_source as x
from reel_radar.analyze import analyze_text

ITEM = {"url": "https://x.com/a/status/123", "date": "2026-11-23T18:43:11.000Z", "user": "A @a",
        "text": "Bu makaleyi kaydet", "video": False, "links": ["http://github.com/x/y"],
        "quote": {"url": "https://x.com/b/status/9", "kind": "makale", "text": "Uzun makale metni " * 5}}


def _con(tmp_path):
    return q.connect(tmp_path / "r.db")


def test_compose_includes_quote_links_and_cuts_long_text():
    t = x.compose(ITEM)
    assert "X makalesi" in t and "Uzun makale metni" in t and "github.com/x/y" in t
    long = dict(ITEM, quote={"kind": "makale", "text": "kelime " * 10000})
    assert len(x.compose(long)) < x.MAX_CHARS + 200 and "kısaltıldı" in x.compose(long)
    video = {"url": ITEM["url"], "text": "bak", "video": True}
    assert x.compose(video).startswith("[Bu X gönderisinin asıl içeriği bir video")


def test_import_uses_x_code_and_skips_link_only_items(tmp_path):
    con = _con(tmp_path)
    f = tmp_path / "b.json"
    f.write_text(json.dumps([ITEM, {"url": "https://x.com/c/status/5", "date": ""}]), encoding="utf-8")
    assert x.import_files(con, [f]) == (1, 0)
    assert x.import_files(con, [f]) == (0, 1)
    row = con.execute("SELECT * FROM reels").fetchone()
    assert row["shortcode"] == "x_123" and row["sender"] == "x" and "Uzun makale" in row["caption"]


def test_x_items_never_enter_the_instagram_lane(tmp_path):
    con = _con(tmp_path)
    q.add(con, "https://www.instagram.com/reel/IG1/")
    x.import_items(con, [ITEM])
    assert [r["shortcode"] for r in q.next_batch(con, 10)] == ["IG1"]
    assert [r["shortcode"] for r in q.next_batch(con, 10, "x")] == ["x_123"]


class _Text:
    name = "fake|text"

    def __init__(self):
        self.prompt = ""

    def complete(self, prompt):
        self.prompt = prompt
        return json.dumps({"category": "learning", "title": "Makale", "summary": "Özet.",
                           "transcript": "model uydurdu"})


def test_x_item_is_analysed_from_text_and_tagged(tmp_path):
    con = _con(tmp_path)
    x.import_items(con, [ITEM])
    row = q.next_batch(con, 1, "x")[0]
    fake = _Text()
    st = p.process_one(con, row, chain=[fake], sections={}, analyze=analyze_text,
                       download=lambda url, d: (None, ""), stt=lambda v: None,
                       enrich=lambda n, u, **kw: {"found": False})
    assert st == "done"
    assert "X (Twitter) kaydı" in fake.prompt and "Uzun makale metni" in fake.prompt
    saved = json.loads(con.execute("SELECT result_json FROM reels").fetchone()[0])
    assert "x" in saved["tags"]
    assert saved.get("transcript") is None  # model-written transcript is dropped
