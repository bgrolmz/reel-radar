from datetime import datetime, timezone

import httpx
import pytest

from reel_radar import queue as q
from reel_radar.ig_inbox import GraphClient, InboxError, links_in, messages_to_items, parse_senders, poll
from reel_radar.pipeline import sender_label

SENDERS = {"owner.account": "ben", "deniz_x": "deniz"}


def msg(i, user, t, text="", link=None):
    m = {"id": f"m{i}", "created_time": f"2026-11-29T{t}:00+0000", "from": {"username": user, "id": "1"}}
    if text:
        m["message"] = text
    if link:
        m["shares"] = {"data": [{"link": link}]}
    return m


def test_parse_senders():
    assert parse_senders(" @Owner.account=ben, deniz_x = deniz,bad, =x") == {"owner.account": "ben", "deniz_x": "deniz"}


def test_links_in_finds_shares_and_escaped_urls():
    m = {"id": "1", "attachments": {"data": [{"video_data": {"url": "https:\\/\\/www.instagram.com\\/reel\\/ABC_1\\/"}}]},
         "shares": {"data": [{"link": "https://www.instagram.com/reel/ABC_1/?igsh=x"}]}}
    assert [q.shortcode(u) for u in links_in(m)] == ["ABC_1"]


def test_note_is_first_text_within_window_and_unknown_sender_ignored():
    msgs = [
        msg(1, "owner.account", "10:00", link="https://www.instagram.com/reel/AAA111/"),
        msg(2, "owner.account", "10:01", text="#hediye deniz"),
        msg(3, "owner.account", "10:02", text="ikinci yazı not değil"),
        msg(4, "stranger", "10:03", link="https://www.instagram.com/reel/BBB222/"),
        msg(5, "deniz_x", "10:04", link="https://www.instagram.com/reel/CCC333/"),
        msg(6, "deniz_x", "10:30", text="çok geç"),
        msg(7, "reelsradar__", "10:05", link="https://www.instagram.com/reel/DDD444/"),
    ]
    items, ignored = messages_to_items(msgs, SENDERS, "reelsradar__")
    assert ignored == 1
    assert [(q.shortcode(i["url"]), i["note"], i["sender"]) for i in items] == [
        ("AAA111", "#hediye deniz", "ben:owner.account"),
        ("CCC333", "", "deniz:deniz_x"),
    ]


class FakeGraph(GraphClient):
    def __init__(self, msgs):
        self.msgs = msgs

    def username(self, ig_id):
        return "reelsradar__"

    def conversations(self, ig_id):
        return [{"id": "c1"}]

    def messages(self, conv_id):
        return sorted(self.msgs, key=lambda m: m["created_time"])


def test_poll_waits_for_note_window_then_queues_once():
    con = q.connect(":memory:")
    msgs = [msg(1, "owner.account", "10:00", link="https://www.instagram.com/reel/AAA111/"),
            msg(2, "owner.account", "10:01", text="dene bunu")]
    early = datetime(2026, 11, 29, 10, 5, tzinfo=timezone.utc)
    s = poll(con, FakeGraph(msgs), "ig", SENDERS, now=early)
    assert s["new"] == 0 and s["waiting"] == 2
    later = datetime(2026, 11, 29, 10, 30, tzinfo=timezone.utc)
    s = poll(con, FakeGraph(msgs), "ig", SENDERS, now=later)
    assert s["new"] == 1
    row = con.execute("SELECT note, sender FROM reels").fetchone()
    assert (row["note"], row["sender"]) == ("dene bunu", "ben:owner.account")
    s = poll(con, FakeGraph(msgs), "ig", SENDERS, now=later)  # same messages again -> nothing new
    assert s["new"] == 0 and s["repeats"] == 0


def test_graph_error_is_clear():
    def handler(request):
        return httpx.Response(400, json={"error": {"message": "bad token", "code": 190}})
    c = GraphClient("t", http=httpx.Client(transport=httpx.MockTransport(handler)))
    with pytest.raises(InboxError, match="bad token"):
        c.username("1")


def test_missing_token():
    with pytest.raises(InboxError):
        GraphClient("")


def test_sender_label():
    assert sender_label("deniz:deniz_x") == "deniz"
    assert sender_label("owner.account") == "ben"
    assert sender_label(None) == "ben"


def test_failing_older_page_keeps_newest_messages():
    """Meta can answer page 2 (older messages) with a 500; the first page must still be used."""
    import httpx

    from reel_radar.ig_inbox import GraphClient

    def handler(req):
        if req.url.params.get("after"):
            assert req.url.params.get("access_token") == "s"  # cursor and token survive the next link
            return httpx.Response(500, json={"error": {"message": "An unknown error has occurred.", "code": 1}})
        return httpx.Response(200, json={"data": [{"id": "m2"}, {"id": "m1"}],
                                         "paging": {"next": "https://graph.facebook.com/v24.0/c/messages?after=X&access_token=s"}})

    c = GraphClient("tok", httpx.Client(transport=httpx.MockTransport(handler)))
    assert [m["id"] for m in c._paged("c/messages", {})] == ["m2", "m1"]
