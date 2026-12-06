"""Daily "is the Instagram token still working?" check (29 Nov 2026).

The token is a Meta SYSTEM_USER token that never expires (debug_token: expires_at = 0), so there is nothing
to renew. It can still be revoked (permission removed in the Meta app, password change, Meta policy), and
then the live inbox stops with errors that only land in data/tick.log. This check makes that visible the
same day: a warning file in data/ plus a Windows notification.

Only a clear "token is broken" answer raises the alarm. A network hiccup is logged but not alarmed, so a
flaky connection never cries wolf.
"""
import subprocess
import time
from datetime import date
from pathlib import Path

import httpx

GRAPH = "https://graph.facebook.com/v24.0"
NEEDED_SCOPE = "instagram_manage_messages"  # without it the DM inbox cannot be read
WARN_DAYS = 14                              # only matters if Meta ever hands out an expiring token
ALERT_FILE = "TOKEN_UYARI.txt"
STAMP_FILE = ".token_checked"               # holds the date of the last check: at most one check a day


def check_token(token: str, app_secret: str, http: httpx.Client | None = None,
                now: float | None = None) -> dict:
    """-> {"status": "ok" | "broken" | "unknown", "reason": str}. Reads only; changes nothing at Meta."""
    if not token:
        return {"status": "broken", "reason": "INSTAGRAM_TOKEN .env'de yok"}
    http = http or httpx.Client(timeout=30)
    now = time.time() if now is None else now
    try:
        app = http.get(f"{GRAPH}/app", params={"access_token": token}).json()
        err = app.get("error")
        if err:  # Meta refused the token itself: code 190 = invalid/expired/revoked
            return {"status": "broken", "reason": f"Meta token'ı reddetti: {err.get('message')} (kod {err.get('code')})"}
        if not app_secret:
            return {"status": "ok", "reason": "token çalışıyor (META_APP_SECRET yok, ayrıntılı kontrol atlandı)"}
        # debug_token needs the app's own key ("app id|app secret"); a system-user token cannot debug itself
        d = http.get(f"{GRAPH}/debug_token",
                     params={"input_token": token, "access_token": f"{app['id']}|{app_secret}"}).json()
    except (httpx.HTTPError, ValueError, KeyError) as exc:
        return {"status": "unknown", "reason": f"kontrol edilemedi (bağlantı?): {exc}"}
    if "error" in d:
        return {"status": "unknown", "reason": f"debug_token hatası: {d['error'].get('message')}"}
    data = d.get("data", {})
    if not data.get("is_valid"):
        return {"status": "broken", "reason": "Meta: token geçersiz (is_valid=false)"}
    if NEEDED_SCOPE not in (data.get("scopes") or []):
        return {"status": "broken", "reason": f"{NEEDED_SCOPE} izni yok: DM'ler okunamaz"}
    expires = data.get("expires_at") or 0  # 0 = never
    if expires and expires - now < WARN_DAYS * 86400:
        days = max(0, int((expires - now) // 86400))
        return {"status": "broken", "reason": f"token {days} gün içinde bitiyor"}
    return {"status": "ok", "reason": "token geçerli" + ("" if expires else ", süresi dolmuyor")}


def notify(title: str, message: str) -> None:
    """Windows balloon notification; best effort (no extra install, silently skipped if it fails)."""
    safe = lambda s: s.replace("'", "''")  # PowerShell single-quote escaping
    ps = ("Add-Type -AssemblyName System.Windows.Forms; $n = New-Object System.Windows.Forms.NotifyIcon; "
          "$n.Icon = [System.Drawing.SystemIcons]::Warning; $n.Visible = $true; "
          f"$n.ShowBalloonTip(15000, '{safe(title)}', '{safe(message)}', 'Warning'); "
          "Start-Sleep -Seconds 15; $n.Dispose()")
    try:
        subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, timeout=40)
    except (OSError, subprocess.SubprocessError):
        pass


def daily(data_dir: Path, token: str, app_secret: str, force: bool = False,
          check=check_token, alert=notify, today: date | None = None) -> dict:
    """Run check_token at most once a day; keep data/TOKEN_UYARI.txt in sync with the result."""
    today = today or date.today()
    stamp, alert_file = data_dir / STAMP_FILE, data_dir / ALERT_FILE
    if not force and stamp.exists() and stamp.read_text(encoding="utf-8").strip() == today.isoformat():
        return {"status": "skipped", "reason": "bugün zaten kontrol edildi"}
    res = check(token, app_secret)
    if res["status"] == "unknown":
        return res  # no stamp: try again on the next tick
    data_dir.mkdir(parents=True, exist_ok=True)
    stamp.write_text(today.isoformat(), encoding="utf-8")
    if res["status"] == "broken":
        alert_file.write_text(
            f"{today.isoformat()} Reel Radar: Instagram token sorunu.\n{res['reason']}\n"
            "Canlı akış (DM'den gelen reel'ler) durmuş olabilir. Meta uygulamasında (Reels Radar) "
            "system user için yeni token üret, .env'deki INSTAGRAM_TOKEN'ı değiştir.\n", encoding="utf-8")
        alert("Reel Radar: token sorunu", res["reason"])
    elif alert_file.exists():
        alert_file.unlink()  # fixed: the warning goes away by itself
    return res
