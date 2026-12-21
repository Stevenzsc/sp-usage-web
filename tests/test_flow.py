"""Offline tests: SP is replaced by canned responses. Run: python -m unittest"""

import json
import sys
import tempfile
import threading
import unittest
import urllib.request
from datetime import timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import app  # noqa: E402
import sp_client  # noqa: E402


def fake_http(url, *, form=None, body=None, token=None, id_token=None, accept="", timeout=30):
    def ok(obj, code=200):
        return code, (obj if isinstance(obj, str) else json.dumps(obj)).encode()

    if url.endswith("/oauth/token"):
        grant = form["grant_type"]
        if grant.endswith("password-realm"):
            if form["password"] != "pw":
                return ok({"error": "invalid_grant", "error_description": "Wrong email or password."}, 403)
            return ok({"error": "mfa_required", "mfa_token": "MFA"}, 403)
        if grant.endswith("mfa-oob"):
            if form["binding_code"] != "123456":
                return ok({"error": "invalid_grant"}, 403)
            return ok({"access_token": "AT", "refresh_token": "RT", "id_token": "IT"})
        if grant == "refresh_token":
            return ok({"access_token": "AT2"})
    if url.endswith("/mfa/authenticators"):
        return ok([{"id": "sms|1", "authenticator_type": "oob"}])
    if url.endswith("/mfa/challenge"):
        return ok({"oob_code": "OOB"})
    if url == sp_client.API_URL:
        if "user:getAccounts" in body:
            return ok({"user:getAccounts": {"data": [{"accountNo": "8801234567", "premiseNo": "P1"}]}})
        day = body["charts:hourly"]["date"]
        rows = [{"period": f"{day} {h:02d}:{m:02d}:00", "current": 0.1 if h < 20 else 0}
                for h in range(24) for m in (0, 30)]
        return ok({"charts:hourly": {"data": {"electricity": {"unit": "kWh", "consumption": rows}}}})
    if url == sp_client.CSV_DAILY_URL:
        return ok("Period,Current\n2026-01-01,5.5\n" if body["consumptionBy"] == "dayCSV" else "")
    if url == sp_client.CSV_MONTHLY_URL:
        return ok("Electricity\nPeriod,Current,Status\n2026-11-01,120,Actual\n\nWater\nPeriod,Current\n2026-11-01,9\n")
    return 404, b"{}"


class FlowTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = Path(self.tmp.name)
        app.DATA, app.TOKENS_FILE, app.CONFIG_FILE, app.STORE_FILE = d, d / "t.json", d / "c.json", d / "r.json"
        app.store.clear(); app.store.update(days={}, monthly=[])
        app.config.clear(); app.pending.clear(); app.client.tokens = {}
        sp_client._http = fake_http
        app.time.sleep = lambda _s: None

    def tearDown(self):
        self.tmp.cleanup()

    def test_login_otp_fetch_export(self):
        with self.assertRaises(sp_client.SPAuthError):
            app.do_login({"email": "a@b.c", "password": "bad"})
        self.assertEqual(app.do_login({"email": "a@b.c", "password": "pw"}), {"step": "otp"})
        with self.assertRaises(sp_client.SPAuthError):
            app.do_otp({"code": "000000"})
        self.assertEqual(app.do_otp({"code": "123456"}), {"step": "done"})
        self.assertEqual(app.config["account_no"], "8801234567")
        saved = json.loads(app.TOKENS_FILE.read_text())
        self.assertNotIn("pw", json.dumps(saved))
        r = app.do_fetch({"days": 5})
        self.assertEqual(r["fetched"], 5)
        old = (app.now_sg().date() - timedelta(days=4)).isoformat()
        self.assertTrue(app.store["days"][old]["settled"])
        self.assertEqual(len(app.store["days"][old]["slots"]), 48)  # settled day keeps real zeros
        today = app.now_sg().date().isoformat()
        self.assertTrue(all(v > 0 for v in app.store["days"].get(today, {"slots": {"x": 1}})["slots"].values()))
        self.assertEqual(app.do_fetch({"days": 5})["skipped"], 3)
        imp = app.do_import({})
        self.assertEqual(imp["day"], 1)
        self.assertEqual(app.store["monthly"], [{"period": "2026-11-01", "kwh": 120.0, "status": "Actual"}])
        self.assertIn(f"{old},00:00,0.1,api", app.export_csv())

    def test_session_export_import(self):
        app.do_login({"email": "a@b.c", "password": "pw"})
        app.do_otp({"code": "123456"})
        blob = json.dumps(app.export_session())
        app.logout()
        self.assertFalse(app.status()["logged_in"])
        with self.assertRaises(sp_client.SPApiError):
            app.do_session_import({"blob": "{}"})
        self.assertEqual(app.do_session_import({"blob": blob}), {"step": "done"})
        self.assertEqual(app.client.tokens["access_token"], "AT2")  # refreshed here
        self.assertTrue(app.status()["logged_in"])

    def test_verification_message(self):
        orig = sp_client._http
        sp_client._http = lambda *a, **k: (403, b'{"error":"requires_verification"}')
        try:
            with self.assertRaisesRegex(sp_client.SPAuthError, "导入登录凭证"):
                app.do_login({"email": "a@b.c", "password": "pw"})
        finally:
            sp_client._http = orig

    def test_http_guards(self):
        server = app.ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
        port = server.server_address[1]
        threading.Thread(target=server.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{port}"

        def call(path, data=None, headers=None):
            req = urllib.request.Request(base + path, data=data, headers=headers or {})
            try:
                with urllib.request.urlopen(req) as res:
                    return res.status, res.read()
            except urllib.error.HTTPError as err:
                return err.code, err.read()
        try:
            self.assertEqual(call("/")[0], 200)
            self.assertEqual(call("/static/app.js")[0], 200)
            self.assertEqual(call("/static/../app.py")[0], 404)
            self.assertEqual(call("/api/status", headers={"Host": "evil.com"})[0], 403)
            self.assertEqual(call("/api/logout", b"{}")[0], 403)  # no custom header
            self.assertEqual(call("/api/logout", b"{}", {"X-SP-Web": "1"})[0], 200)
        finally:
            server.shutdown()
            server.server_close()

    def test_password_mode(self):
        app.APP_PASSWORD = "secret123"
        server = app.ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{server.server_address[1]}"

        def call(path, data=None, headers=None):
            req = urllib.request.Request(base + path, data=data, headers=headers or {})
            try:
                with urllib.request.urlopen(req) as res:
                    return res.status, res.headers.get("Set-Cookie"), res.read()
            except urllib.error.HTTPError as err:
                return err.code, None, err.read()
        try:
            self.assertEqual(call("/")[0], 200)  # page itself is public
            self.assertEqual(call("/api/data")[0], 401)
            self.assertEqual(call("/api/export.csv")[0], 401)
            h = {"X-SP-Web": "1", "Host": "my-vm.example"}
            self.assertEqual(call("/api/app-login", b'{"password":"nope"}', h)[0], 401)
            code, cookie, _ = call("/api/app-login", b'{"password":"secret123"}', h)
            self.assertEqual(code, 200)
            self.assertIn("HttpOnly", cookie)
            jar = {"Cookie": cookie.split(";")[0], "Host": "my-vm.example"}
            self.assertEqual(call("/api/data", headers=jar)[0], 200)
            self.assertEqual(call("/api/logout", b"{}", {**jar, "X-SP-Web": "1"})[0], 200)
            self.assertEqual(call("/api/logout", b"{}", {**jar, "X-SP-Web": "1", "Cookie": "spw=bad"})[0], 401)
        finally:
            app.APP_PASSWORD = ""
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
