"""SP 用电量网页版 — local web server.

Run:  python app.py            (opens http://127.0.0.1:8765)
      python app.py --port 9000 --no-browser

Everything stays on this computer: the server only listens on 127.0.0.1,
the password and SMS code are never saved, and SP tokens plus cached
readings live in ./data (ignored by git).
"""

from __future__ import annotations

import argparse
import hmac
import json
import mimetypes
import os
import secrets
import threading
import time
import webbrowser
from datetime import date, datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from sp_client import (CSV_DAILY_URL, CSV_MONTHLY_URL, SPApiError, SPAuthError,
                       SPClient, csv_rows, to_float)

ROOT = Path(__file__).resolve().parent
STATIC = ROOT / "static"
DATA = ROOT / "data"
TOKENS_FILE = DATA / "tokens.json"
CONFIG_FILE = DATA / "config.json"
STORE_FILE = DATA / "readings.json"
SGT = timezone(timedelta(hours=8))  # Singapore has no DST
MAX_DAYS = 120
LOCK = threading.Lock()

# Server mode: when SP_WEB_PASSWORD is set, every API call needs a session
# cookie obtained with that access password (for running on a remote server).
APP_PASSWORD = os.environ.get("SP_WEB_PASSWORD", "")
SESSIONS: set[str] = set()
FAILS = {"count": 0, "until": 0.0}


# ---- local files -----------------------------------------------------------
def _read(path: Path, default):
    try:
        return json.loads(path.read_text("utf-8"))
    except (OSError, ValueError):
        return default


def _write(path: Path, value) -> None:
    DATA.mkdir(exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=1), "utf-8")
    os.replace(tmp, path)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


client = SPClient(_read(TOKENS_FILE, {}), save=lambda t: _write(TOKENS_FILE, t))
config: dict = _read(CONFIG_FILE, {})
store: dict = _read(STORE_FILE, {"days": {}, "monthly": []})
pending: dict = {}  # MFA state lives in memory only


def now_sg() -> datetime:
    return datetime.now(SGT)


def save_store() -> None:
    store["updated_at"] = now_sg().isoformat(timespec="seconds")
    _write(STORE_FILE, store)


# ---- merging readings ------------------------------------------------------
def merge_api_day(day: date, rows: list[dict], now: datetime) -> int:
    """Keep one day's half-hour readings (rules from ha-sp-services).

    Future slots are dropped, and for today and yesterday a trailing run of
    zeros is treated as 'not published yet' rather than real zero usage.
    """
    parsed = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        try:
            start = datetime.strptime(str(row["period"]), "%Y-%m-%d %H:%M:%S").replace(tzinfo=SGT)
            value = float(row["current"])
        except (KeyError, TypeError, ValueError):
            continue
        if start.date() != day or start + timedelta(minutes=30) > now or value < 0:
            continue
        parsed.append((start, value))
    parsed.sort()
    settled = day < now.date() - timedelta(days=1)
    if not settled:
        while parsed and parsed[-1][1] == 0:
            parsed.pop()
    slots = {s.strftime("%H:%M"): round(v, 4) for s, v in parsed}
    key = day.isoformat()
    old = store["days"].get(key)
    if not slots and old:  # keep CSV-imported data rather than blanking it
        return 0
    store["days"][key] = {
        "src": "api", "settled": settled and len(slots) >= 46,
        "slots": slots, "total": round(sum(slots.values()), 4),
    }
    return len(slots)


PERIOD_FORMATS = ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%d/%m/%Y %H:%M:%S",
                  "%d/%m/%Y %H:%M", "%d-%m-%Y %H:%M", "%d %b %Y %H:%M")
DAY_FORMATS = ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%d %b %Y", "%d-%b-%Y")


def _parse(text: str, formats) -> datetime | None:
    for fmt in formats:
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            pass
    return None


def import_csv(text: str, kind: str) -> int:
    """Fill days that have no API data from SP's own CSV export."""
    count = 0
    by_day: dict[str, dict] = {}
    for row in csv_rows(text):
        if row.get("_section") and "water" in row["_section"]:
            continue
        period = row.get("Period", "")
        value = to_float(row.get("Current"))
        if value is None:
            continue
        if kind == "hour":
            stamp = _parse(period, PERIOD_FORMATS)
            if not stamp:
                continue
            d = by_day.setdefault(stamp.date().isoformat(), {"slots": {}})
            d["slots"][stamp.strftime("%H:%M")] = round(value, 4)
        else:
            stamp = _parse(period, DAY_FORMATS)
            if stamp:
                by_day[stamp.date().isoformat()] = {"total": round(value, 4)}
    for key, d in by_day.items():
        old = store["days"].get(key, {})
        rank = {"api": 3, "csv-hour": 2, "csv-day": 1}
        src = "csv-hour" if kind == "hour" else "csv-day"
        if rank.get(old.get("src"), 0) > rank[src] and (old.get("slots") or old.get("total")):
            continue
        slots = d.get("slots", {})
        store["days"][key] = {"src": src, "settled": False, "slots": slots,
                              "total": round(sum(slots.values()), 4) if slots else d["total"]}
        count += 1
    return count


# ---- actions ---------------------------------------------------------------
def finish_login(account_no: str) -> dict:
    accounts = []
    try:
        accounts = client.accounts()
    except SPApiError:
        pass
    if not account_no:
        if not accounts:
            raise SPApiError("找不到电力账户号，请在登录页填上账户号（账单上有）")
        account_no = accounts[0]["accountNo"]
    client.hourly(account_no, now_sg().date())  # checks the account works
    config.update({"account_no": account_no, "accounts": accounts})
    _write(CONFIG_FILE, config)
    return {"step": "done"}


def do_login(body: dict) -> dict:
    email = str(body.get("email", "")).strip()
    password = str(body.get("password", ""))
    account_no = str(body.get("account_no", "")).strip()
    if not email or not password:
        raise SPApiError("请填写邮箱和密码")
    if account_no and not account_no.isdigit():
        raise SPApiError("账户号只能是数字")
    client.tokens = {}
    result = client.login(email, password)
    del password
    if result.get("mfa_token"):
        oob = client.start_sms(result["mfa_token"])
        pending.clear()
        pending.update(mfa_token=result["mfa_token"], oob_code=oob,
                       account_no=account_no, at=time.time())
        return {"step": "otp"}
    return finish_login(account_no)


def do_otp(body: dict) -> dict:
    code = str(body.get("code", "")).strip()
    if not pending or time.time() - pending.get("at", 0) > 600:
        pending.clear()
        raise SPAuthError("验证码已过期，请重新登录")
    if not code:
        raise SPApiError("请输入短信验证码")
    client.complete_sms(pending["mfa_token"], pending["oob_code"], code)
    account_no = pending.get("account_no", "")
    pending.clear()
    return finish_login(account_no)


def do_fetch(body: dict) -> dict:
    account_no = config.get("account_no")
    if not account_no:
        raise SPAuthError("请先登录")
    days = max(1, min(int(body.get("days", 7)), MAX_DAYS))
    force = bool(body.get("force"))
    now = now_sg()
    fetched = skipped = 0
    errors = []
    for offset in range(days):
        day = now.date() - timedelta(days=offset)
        if not force and store["days"].get(day.isoformat(), {}).get("settled"):
            skipped += 1
            continue
        try:
            merge_api_day(day, client.hourly(account_no, day), now)
            fetched += 1
        except SPAuthError:
            raise
        except SPApiError as err:
            errors.append(f"{day}: {err}")
            if len(errors) >= 3:
                break
        time.sleep(0.3)  # be gentle with SP
    save_store()
    return {"fetched": fetched, "skipped": skipped, "errors": errors}


def do_import(body: dict) -> dict:
    account_no = config.get("account_no")
    if not account_no:
        raise SPAuthError("请先登录")
    result = {}
    for kind, by in (("hour", "hourCSV"), ("day", "dayCSV")):
        try:
            text = client.csv_export(CSV_DAILY_URL, {"accountNos": [account_no], "consumptionBy": by})
            result[kind] = import_csv(text, kind)
        except SPAuthError:
            raise
        except SPApiError as err:
            result[kind] = f"失败：{err}"
    result["monthly"] = fetch_monthly()
    save_store()
    return result


def _premise() -> dict:
    for acc in config.get("accounts", []):
        if acc.get("accountNo") == config.get("account_no"):
            return acc
    return {}


def monthly_csv_text() -> str:
    acc = _premise()
    if not acc.get("ebsPremiseNo"):
        raise SPApiError("拿不到这个账户的 premise 号，月度数据不可用")
    return client.csv_export(CSV_MONTHLY_URL, {
        "ebsPremiseNo": acc["ebsPremiseNo"], "msslPremiseNo": acc.get("msslPremiseNo", ""),
        "accountNo": config["account_no"],
    })


def fetch_monthly():
    try:
        rows = csv_rows(monthly_csv_text())
    except SPAuthError:
        raise
    except SPApiError as err:
        return f"失败：{err}"
    months = [{"period": r.get("Period", ""), "kwh": to_float(r.get("Current")),
               "status": r.get("Status", "")}
              for r in rows if "water" not in (r.get("_section") or "")]
    store["monthly"] = months
    return len(months)


def export_csv() -> str:
    lines = ["date,time,kwh,source"]
    for key in sorted(store["days"]):
        d = store["days"][key]
        if d.get("slots"):
            lines += [f"{key},{t},{v},{d['src']}" for t, v in sorted(d["slots"].items())]
        elif d.get("total") is not None:
            lines.append(f"{key},,{d['total']},{d['src']}")
    return "\n".join(lines) + "\n"


def export_session() -> dict:
    if not client.tokens.get("refresh_token") or not config.get("account_no"):
        raise SPAuthError("还没登录，没有可导出的凭证")
    return {"sp_usage_web_session": 1, "tokens": client.tokens,
            "account_no": config["account_no"], "accounts": config.get("accounts", [])}


def do_session_import(body: dict) -> dict:
    try:
        data = json.loads(str(body.get("blob", "")))
    except ValueError:
        raise SPApiError("凭证格式不对，请完整复制导出的那一段")
    if not isinstance(data, dict) or data.get("sp_usage_web_session") != 1:
        raise SPApiError("这不是本工具导出的登录凭证")
    tokens, account_no = data.get("tokens") or {}, str(data.get("account_no") or "")
    if not isinstance(tokens, dict) or not tokens.get("refresh_token") or not account_no.isdigit():
        raise SPApiError("凭证里缺少 refresh token 或账户号")
    client.tokens = {k: tokens[k] for k in ("access_token", "refresh_token", "id_token", "scope") if k in tokens}
    client.tokens.pop("access_token", None)  # force a refresh from here to prove it works
    client.refresh()
    client.hourly(account_no, now_sg().date())
    accounts = data.get("accounts") if isinstance(data.get("accounts"), list) else []
    config.update({"account_no": account_no, "accounts": accounts})
    _write(CONFIG_FILE, config)
    pending.clear()
    return {"step": "done"}


def status() -> dict:
    acc = config.get("account_no", "")
    return {
        "logged_in": bool(client.tokens.get("refresh_token") or client.tokens.get("access_token")) and bool(acc),
        "pending_otp": bool(pending),
        "account": f"••••{acc[-4:]}" if acc else "",
    }


def logout() -> dict:
    client.tokens = {}
    pending.clear()
    for f in (TOKENS_FILE, CONFIG_FILE):
        try:
            f.unlink()
        except OSError:
            pass
    config.clear()
    return {"ok": True}


ACTIONS = {"/api/login": do_login, "/api/otp": do_otp, "/api/fetch": do_fetch,
           "/api/import": do_import, "/api/logout": lambda _b: logout(),
           "/api/session-import": do_session_import,
           "/api/session-export": lambda _b: export_session()}


# ---- HTTP ------------------------------------------------------------------
class Handler(BaseHTTPRequestHandler):
    server_version = "sp-usage-web"

    def log_message(self, fmt, *args):  # never log bodies; paths only
        print(f"{self.command} {urlparse(self.path).path} -> {args[1] if len(args) > 1 else ''}")

    def _host_ok(self) -> bool:
        if APP_PASSWORD:  # behind a proxy the Host varies; the password guards access
            return True
        port = self.server.server_address[1]
        return self.headers.get("Host") in {f"127.0.0.1:{port}", f"localhost:{port}"}

    def _authed(self) -> bool:
        if not APP_PASSWORD:
            return True
        for part in (self.headers.get("Cookie") or "").split(";"):
            name, _, value = part.strip().partition("=")
            if name == "spw" and value in SESSIONS:
                return True
        return False

    def _app_login(self, body: dict):
        if time.time() < FAILS["until"]:
            return self._send(429, {"error": "错太多次了，请一分钟后再试"})
        if not hmac.compare_digest(str(body.get("password", "")).encode(), APP_PASSWORD.encode()):
            FAILS["count"] += 1
            if FAILS["count"] >= 5:
                FAILS.update(count=0, until=time.time() + 60)
            return self._send(401, {"error": "访问密码不对", "need_app_password": True})
        FAILS["count"] = 0
        token = secrets.token_urlsafe(32)
        SESSIONS.add(token)
        secure = "; Secure" if self.headers.get("X-Forwarded-Proto") == "https" else ""
        return self._send(200, {"ok": True}, extra={
            "Set-Cookie": f"spw={token}; HttpOnly; SameSite=Strict; Path=/; Max-Age=2592000{secure}"})

    def _send(self, code: int, body, ctype="application/json; charset=utf-8", extra=None):
        data = body if isinstance(body, bytes) else (
            body.encode() if isinstance(body, str) else json.dumps(body, ensure_ascii=False).encode())
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if not self._host_ok():
            return self._send(403, {"error": "forbidden host"})
        url = urlparse(self.path)
        path = url.path
        if path == "/":
            path = "/static/index.html"
        if path.startswith("/static/"):
            file = (STATIC / path[len("/static/"):]).resolve()
            if STATIC in file.parents and file.is_file():
                ctype = mimetypes.guess_type(file.name)[0] or "application/octet-stream"
                if ctype.startswith("text/") or ctype.endswith("javascript"):
                    ctype += "; charset=utf-8"
                return self._send(200, file.read_bytes(), ctype)
            return self._send(404, {"error": "not found"})
        if path.startswith("/api/") and not self._authed():
            return self._send(401, {"error": "需要访问密码", "need_app_password": True})
        if path == "/api/status":
            return self._send(200, status())
        if path == "/api/data":
            return self._send(200, {**store, **status()})
        if path == "/api/export.csv":
            name = f"sp-usage-{now_sg():%Y%m%d}.csv"
            return self._send(200, "\ufeff" + export_csv(), "text/csv; charset=utf-8",
                              {"Content-Disposition": f'attachment; filename="{name}"'})
        if path == "/api/sp-csv":
            kind = parse_qs(url.query).get("kind", ["hour"])[0]
            try:
                with LOCK:
                    if kind == "month":
                        text = monthly_csv_text()
                    else:
                        by = "dayCSV" if kind == "day" else "hourCSV"
                        text = client.csv_export(CSV_DAILY_URL, {"accountNos": [config.get("account_no", "")],
                                                                 "consumptionBy": by})
            except SPApiError as err:
                return self._send(401 if isinstance(err, SPAuthError) else 502, {"error": str(err)})
            return self._send(200, text, "text/csv; charset=utf-8",
                              {"Content-Disposition": f'attachment; filename="sp-{kind}.csv"'})
        return self._send(404, {"error": "not found"})

    def do_POST(self):
        # The custom header forces a CORS preflight, which this server never
        # answers, so other websites can't drive these endpoints.
        if not self._host_ok() or self.headers.get("X-SP-Web") != "1":
            return self._send(403, {"error": "forbidden"})
        path = urlparse(self.path).path
        if path == "/api/app-login":
            try:
                length = min(int(self.headers.get("Content-Length") or 0), 10_000)
                body = json.loads(self.rfile.read(length) or b"{}")
            except ValueError:
                body = {}
            return self._app_login(body if isinstance(body, dict) else {})
        if not self._authed():
            return self._send(401, {"error": "需要访问密码", "need_app_password": True})
        action = ACTIONS.get(path)
        if not action:
            return self._send(404, {"error": "not found"})
        try:
            length = min(int(self.headers.get("Content-Length") or 0), 10_000)
            body = json.loads(self.rfile.read(length) or b"{}")
            with LOCK:
                result = action(body if isinstance(body, dict) else {})
        except SPAuthError as err:
            return self._send(401, {"error": str(err)})
        except SPApiError as err:
            return self._send(502, {"error": str(err)})
        except (ValueError, TypeError):
            return self._send(400, {"error": "请求格式不对"})
        return self._send(200, result)


def main() -> None:
    parser = argparse.ArgumentParser(description="SP 用电量网页版")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--host", default="127.0.0.1",
                        help="listen address; anything but 127.0.0.1 needs SP_WEB_PASSWORD")
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()
    if args.host not in ("127.0.0.1", "localhost", "::1") and len(APP_PASSWORD) < 8:
        raise SystemExit("对外监听时必须设置环境变量 SP_WEB_PASSWORD（至少 8 位）")
    server = ThreadingHTTPServer((args.host, args.port), Handler)
    url = f"http://{args.host}:{args.port}/"
    print(f"SP 用电量网页版已启动：{url}  （按 Ctrl+C 退出）"
          + ("，已开启访问密码" if APP_PASSWORD else ""))
    if not args.no_browser:
        threading.Timer(0.8, webbrowser.open, [url]).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("已退出")


if __name__ == "__main__":
    main()
