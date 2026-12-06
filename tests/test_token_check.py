from datetime import date

import httpx

from reel_radar.token_check import ALERT_FILE, check_token, daily

NOW = 1_800_000_000.0


def client(app: dict, debug: dict | None = None, fail: bool = False) -> httpx.Client:
    def handler(req: httpx.Request) -> httpx.Response:
        if fail:
            raise httpx.ConnectError("no network")
        if req.url.path.endswith("/app"):
            return httpx.Response(200 if "error" not in app else 400, json=app)
        assert req.url.params["access_token"] == "42|secret"  # app token, never the user token itself
        return httpx.Response(200, json=debug)
    return httpx.Client(transport=httpx.MockTransport(handler))


def good(**over) -> dict:
    data = {"type": "SYSTEM_USER", "is_valid": True, "expires_at": 0,
            "scopes": ["instagram_basic", "instagram_manage_messages"], **over}
    return {"data": data}


def test_never_expiring_valid_token_is_ok():
    res = check_token("tok", "secret", client({"id": "42"}, good()), now=NOW)
    assert res["status"] == "ok" and "dolmuyor" in res["reason"]


def test_revoked_token_is_broken():
    res = check_token("tok", "secret", client({"error": {"message": "Session invalidated", "code": 190}}), now=NOW)
    assert res["status"] == "broken" and "190" in res["reason"]


def test_invalid_missing_scope_and_soon_expiring_are_broken():
    assert check_token("tok", "secret", client({"id": "42"}, good(is_valid=False)), now=NOW)["status"] == "broken"
    no_dm = good(scopes=["instagram_basic"])
    assert "instagram_manage_messages" in check_token("tok", "secret", client({"id": "42"}, no_dm), now=NOW)["reason"]
    soon = check_token("tok", "secret", client({"id": "42"}, good(expires_at=NOW + 3 * 86400)), now=NOW)
    assert soon["status"] == "broken" and "3 gün" in soon["reason"]
    later = check_token("tok", "secret", client({"id": "42"}, good(expires_at=NOW + 60 * 86400)), now=NOW)
    assert later["status"] == "ok"


def test_network_error_is_unknown_not_alarm():
    assert check_token("tok", "secret", client({}, fail=True), now=NOW)["status"] == "unknown"


def test_daily_writes_alert_once_and_clears_it(tmp_path):
    alerts = []
    broken = lambda t, s: {"status": "broken", "reason": "kod 190"}
    ok = lambda t, s: {"status": "ok", "reason": "token geçerli"}
    d1, d2 = date(2026, 11, 29), date(2026, 11, 30)

    assert daily(tmp_path, "t", "s", check=broken, alert=lambda *a: alerts.append(a), today=d1)["status"] == "broken"
    assert (tmp_path / ALERT_FILE).exists() and len(alerts) == 1
    # same day: not checked again, no second notification
    assert daily(tmp_path, "t", "s", check=broken, alert=lambda *a: alerts.append(a), today=d1)["status"] == "skipped"
    assert len(alerts) == 1
    # next day, token fixed: warning file removed by itself
    assert daily(tmp_path, "t", "s", check=ok, alert=lambda *a: alerts.append(a), today=d2)["status"] == "ok"
    assert not (tmp_path / ALERT_FILE).exists()


def test_daily_unknown_retries_next_tick(tmp_path):
    unknown = lambda t, s: {"status": "unknown", "reason": "bağlantı"}
    calls = []
    for _ in range(2):
        daily(tmp_path, "t", "s", check=lambda t, s: calls.append(1) or unknown(t, s), alert=lambda *a: None,
              today=date(2026, 11, 29))
    assert len(calls) == 2 and not (tmp_path / ALERT_FILE).exists()
