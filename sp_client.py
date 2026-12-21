"""Minimal client for SP Services' undocumented API (standard library only).

The sign-in flow and the half-hourly chart call follow s0ftice/ha-sp-services
(MIT). The accounts call and CSV exports follow kianhean/sp_api (MIT).
SP can change any of this without notice.
"""

from __future__ import annotations

import csv
import json
import urllib.error
import urllib.parse
import urllib.request
from datetime import date
from typing import Any, Callable

AUTH_BASE = "https://identity.spdigital.sg"
SKALBOX = "https://c-api-gateway.tkg.spdigital.io/skalbox"
API_URL = f"{SKALBOX}/api"
CSV_DAILY_URL = f"{SKALBOX}/private/charts/csv/dailyHourly"
CSV_MONTHLY_URL = f"{SKALBOX}/private/charts/csv/monthly"
CLIENT_ID = "z1tl6I1V6HI201ule9tmSALb97hw8Biu"
AUDIENCE = "https://profile.up.spdigital.sg/"
SCOPE = "openid profile email user_metadata offline_access"
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)
MFA_ERRORS = {"mfa_required", "mfa_registration_required"}


class SPApiError(Exception):
    """An SP request failed."""


class SPAuthError(SPApiError):
    """Sign-in failed or the session has expired."""


def _http(url: str, *, form: dict | None = None, body: Any = None,
          token: str | None = None, id_token: str | None = None,
          accept: str = "application/json", timeout: int = 30) -> tuple[int, bytes]:
    headers = {"Accept": accept, "User-Agent": USER_AGENT}
    data = None
    if form is not None:
        data = urllib.parse.urlencode(form).encode()
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    elif body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if id_token:
        headers["X-id-token"] = id_token
    req = urllib.request.Request(url, data=data, headers=headers,
                                 method="POST" if data is not None else "GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as err:
        return err.code, err.read()
    except (urllib.error.URLError, TimeoutError, OSError) as err:
        raise SPApiError(f"无法连接 SP 服务：{err}") from err


def _as_json(raw: bytes) -> Any:
    try:
        return json.loads(raw.decode("utf-8") or "{}")
    except ValueError:
        return {}


class SPClient:
    """Holds SP tokens and talks to SP. `save` is called whenever tokens change."""

    def __init__(self, tokens: dict | None = None,
                 save: Callable[[dict], None] | None = None):
        self.tokens: dict = dict(tokens or {})
        self._save = save or (lambda _t: None)

    # ---- sign-in -------------------------------------------------------
    def _token_request(self, form: dict) -> dict:
        status, raw = _http(f"{AUTH_BASE}/oauth/token", form=form)
        body = _as_json(raw)
        if not isinstance(body, dict):
            body = {}
        if status >= 500:
            raise SPApiError(f"SP 登录服务出错（HTTP {status}）")
        if status >= 400 and body.get("error") not in MFA_ERRORS:
            err = body.get("error") or "authentication_error"
            desc = body.get("error_description") or ""
            if err == "requires_verification":
                raise SPAuthError("SP 把这次登录当成可疑请求，要求人机验证（服务器在海外时常见）。"
                                  "请在家里电脑上运行本工具登录，再用“导入登录凭证”把凭证搬过来。")
            raise SPAuthError(f"SP 登录失败（{err}）{desc}".strip())
        return body

    def login(self, email: str, password: str) -> dict:
        """Password sign-in. Returns {'mfa_token': ...} when SMS is required."""
        body = self._token_request({
            "grant_type": "http://auth0.com/oauth/grant-type/password-realm",
            "client_id": CLIENT_ID,
            "audience": AUDIENCE,
            "username": email,
            "password": password,
            "scope": SCOPE,
            "realm": "Username-Password-Authentication",
        })
        if body.get("error") in MFA_ERRORS:
            return {"mfa_token": body.get("mfa_token")}
        self._set_tokens(body)
        return {}

    def start_sms(self, mfa_token: str) -> str:
        """Pick the SMS factor and ask SP to text a code. Returns oob_code."""
        status, raw = _http(f"{AUTH_BASE}/mfa/authenticators", token=mfa_token)
        factors = _as_json(raw)
        if status >= 400:
            raise SPAuthError(f"无法读取短信验证方式（HTTP {status}）")
        if isinstance(factors, dict):
            factors = factors.get("authenticators", [])
        sms = [f for f in factors if isinstance(f, dict)
               and str(f.get("authenticator_type", "")).lower() in {"oob", "phone"}]
        if not sms:
            raise SPAuthError("这个 SP 账户没有登记短信验证")
        status, raw = _http(f"{AUTH_BASE}/mfa/challenge", body={
            "client_id": CLIENT_ID,
            "mfa_token": mfa_token,
            "challenge_type": "oob",
            "authenticator_id": sms[0].get("id"),
        })
        body = _as_json(raw)
        oob = body.get("oob_code") or body.get("oobCode") if isinstance(body, dict) else None
        if status >= 400 or not oob:
            raise SPAuthError(f"SP 没有发出短信验证码（HTTP {status}）")
        return oob

    def complete_sms(self, mfa_token: str, oob_code: str, code: str) -> None:
        body = self._token_request({
            "grant_type": "http://auth0.com/oauth/grant-type/mfa-oob",
            "client_id": CLIENT_ID,
            "mfa_token": mfa_token,
            "oob_code": oob_code,
            "binding_code": code,
        })
        if body.get("error"):
            raise SPAuthError(f"短信验证码没通过（{body['error']}）")
        self._set_tokens(body)

    def refresh(self) -> None:
        rt = self.tokens.get("refresh_token")
        if not rt:
            raise SPAuthError("SP 登录已过期，请重新登录")
        body = self._token_request({
            "grant_type": "refresh_token",
            "client_id": CLIENT_ID,
            "refresh_token": rt,
            "scope": self.tokens.get("scope", SCOPE),
        })
        if body.get("error"):
            raise SPAuthError("SP 登录已过期，请重新登录")
        self._set_tokens(body)

    def _set_tokens(self, body: dict) -> None:
        if not body.get("access_token"):
            raise SPAuthError("SP 没有返回登录凭证")
        self.tokens.update({
            "access_token": body["access_token"],
            "refresh_token": body.get("refresh_token", self.tokens.get("refresh_token")),
            "id_token": body.get("id_token", self.tokens.get("id_token")),
            "scope": body.get("scope", self.tokens.get("scope", SCOPE)),
        })
        self._save(self.tokens)

    # ---- data ----------------------------------------------------------
    def _authed(self, url: str, body: Any, accept: str) -> bytes:
        """POST with the access token, refreshing once on 401."""
        if not self.tokens.get("access_token"):
            self.refresh()
        for attempt in (0, 1):
            status, raw = _http(url, body=body, accept=accept,
                                token=self.tokens.get("access_token"),
                                id_token=self.tokens.get("id_token"))
            if status == 401 and attempt == 0:
                self.refresh()
                continue
            if status in (401, 403):
                code = _as_json(raw).get("error", "") if accept == "application/json" else ""
                raise SPAuthError(f"SP 拒绝了请求（HTTP {status} {code}）".strip())
            if status >= 400:
                raise SPApiError(f"SP 请求失败（HTTP {status}）")
            return raw
        raise SPAuthError("SP 登录已过期，请重新登录")

    def api(self, payload: dict) -> dict:
        body = _as_json(self._authed(API_URL, payload, "application/json"))
        return body if isinstance(body, dict) else {}

    def hourly(self, account_no: str, day: date) -> list[dict]:
        """One day's half-hour readings: [{'period': 'YYYY-MM-DD HH:MM:SS', 'current': kWh}, ...]."""
        body = self.api({"charts:hourly": {"accountNos": [account_no], "date": day.isoformat()}})
        chart = body.get("charts:hourly") or {}
        if chart.get("error"):
            raise SPApiError("SP 返回了用电图表错误（账户号对吗？）")
        elec = (chart.get("data") or {}).get("electricity") or {}
        if elec.get("unit") not in (None, "kWh"):
            raise SPApiError(f"SP 返回了意外的单位 {elec.get('unit')}")
        rows = elec.get("consumption") or []
        return rows if isinstance(rows, list) else []

    def accounts(self) -> list[dict]:
        body = self.api({"user:getAccounts": {"token": self.tokens.get("access_token")}})
        return extract_accounts(body)

    def csv_export(self, url: str, payload: dict) -> str:
        return self._authed(url, payload, "text/csv, text/plain, */*").decode("utf-8-sig", "replace")


# ---- parsing helpers (shapes from sp_api) ---------------------------------
def _walk(node: Any):
    if isinstance(node, dict):
        yield node
        for v in node.values():
            yield from _walk(v)
    elif isinstance(node, list):
        for v in node:
            yield from _walk(v)


def extract_accounts(payload: Any) -> list[dict]:
    out, seen = [], set()
    for item in _walk(payload):
        no = item.get("accountNo") or item.get("accountNumber")
        if not no or str(no) in seen:
            continue
        seen.add(str(no))
        out.append({
            "accountNo": str(no),
            "ebsPremiseNo": str(item.get("premiseNo") or item.get("premiseNumber")
                                or item.get("ebsPremiseNo") or item.get("premises_id") or ""),
            "msslPremiseNo": str(item.get("msslPremiseNo") or ""),
        })
    return out


def to_float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(str(value).replace(",", ""))
    except ValueError:
        return None


def csv_rows(text: str) -> list[dict]:
    """Rows with Period/Current columns from an SP CSV, across titled sections."""
    rows, headers, section = [], None, ""
    for line in text.splitlines():
        line = line.strip()
        if not line:
            headers = None
            continue
        cells = [c.strip().strip('"') for c in next(csv.reader([line]))]
        if len(cells) == 1:
            section, headers = cells[0].lower(), None
            continue
        if headers is None or cells == headers:
            headers = cells
            continue
        if len(cells) == len(headers):
            row = dict(zip(headers, cells))
            row["_section"] = section
            rows.append(row)
    return rows

