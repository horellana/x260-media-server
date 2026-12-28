"""Pruebas de router-ipv6-sync.py contra un router simulado.

    python3 -m unittest -v test_router_ipv6_sync
"""
import base64
import importlib.util
import json
import os
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

spec = importlib.util.spec_from_file_location(
    "sync", Path(__file__).with_name("router-ipv6-sync.py"))
sync = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sync)

OLD, NEW = "2001:db8:1::13", "2001:db8:2::13"
DOMAIN = "InternetGatewayDevice.WANDevice.1.WANConnectionDevice.2.WANPPPConnection.1.X_HW_IPv6.PortForward."


class FakeRouter(HTTPServer):
    def __init__(self):
        super().__init__(("127.0.0.1", 0), Handler)
        self.rules = [["1", "1", "2001:db8:1::99", "", "", "otra"],
                      ["2", "1", OLD, "", "", "x260v6"]]
        self.password, self.calls, self.edits = "p+ñ&=1", [], []
        self.session, self.token, self.ignore_edits = False, 0, False
        self.login_times, self.drop = "0", None


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_): pass

    def reply(self, text, cookie=None):
        data = text.encode()
        self.send_response(200)
        if cookie: self.send_header("Set-Cookie", cookie + ";path=/;HttpOnly")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def token(self):
        self.server.token += 1
        return f"{self.server.token:032x}"

    def handle_any(self):
        s, url = self.server, urlsplit(self.path)
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode()
        form = {k: v[0] for k, v in parse_qs(body, keep_blank_values=True).items()}
        s.calls.append(url.path)
        if s.drop == url.path:
            self.close_connection = True
            return
        authed = s.session and "sid=abc" in self.headers.get("Cookie", "")
        fresh = form.get("x.X_HW_Token") == f"{s.token:032x}"
        if url.path == "/asp/GetRandCount.asp":
            self.reply("\ufeff" + self.token())
        elif url.path == "/login.cgi":
            ok = (fresh and form["UserName"] == "entel" and
                  base64.b64decode(form["PassWord"]).decode() == s.password)
            s.session = ok
            self.reply("", "Cookie=sid=abc:Language:english:id=1" if ok else None)
        elif not authed:
            self.reply(f"var LoginTimes = '{s.login_times}'; var LockLeftTime = '0'; txt_Password")
        elif url.path == "/index.asp":
            self.reply("url : 'logout.cgi'")
        elif url.path == sync.PAGE:
            rows = ",".join('new stPortMap("%s")' % '","'.join(
                [DOMAIN + r[0]] + [v.replace(":", "\\x3a") for v in r[1:]]) for r in s.rules)
            self.reply(f"function stPortMap(domain,Enabled){{}} var W = new Array({rows},null);"
                       "record = new stPortMap('','1','');"
                       f'<input type="hidden" name="onttoken" id="hwonttoken" value="{self.token()}">')
        elif url.path == "/complex.cgi" and fresh:
            s.edits.append((parse_qs(url.query), form))
            for r in s.rules:
                if DOMAIN + r[0] == parse_qs(url.query)["x"][0] and not s.ignore_edits:
                    r[2] = form["x.InternalClient"]
            self.reply("")
        elif url.path == "/logout.cgi" and fresh:
            s.session = False
            self.reply("")
        else:                   # como el real: token inválido, corta la conexión
            self.close_connection = True

    do_GET = do_POST = handle_any


class SyncTest(unittest.TestCase):
    def setUp(self):
        self.router = FakeRouter()
        t = threading.Thread(target=self.router.serve_forever, args=(0.01,), daemon=True)
        t.start()
        self.addCleanup(self.router.server_close)
        self.addCleanup(self.router.shutdown)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir, self.now, self.log = Path(tmp.name), 1000.0, []
        self.write_password("p+ñ&=1")

    def write_password(self, text):
        f = self.dir / "password"
        f.write_text(text + "\n")
        self.stamp = getattr(self, "stamp", 0) + 10**9
        os.utime(f, ns=(self.stamp, self.stamp))

    def run_once(self, *addresses):
        seen = list(addresses or (NEW,))
        return sync.sync(sync.Router("127.0.0.1", self.router.server_port, timeout=3),
                         "entel", "x260v6", self.dir,
                         address=lambda: seen.pop(0) if len(seen) > 1 else seen[0],
                         now=lambda: self.now, sleep=lambda _: None, log=self.log.append)

    def logins(self):
        return self.router.calls.count("/login.cgi")

    def test_updates_only_its_rule_and_logs_out(self):
        self.assertEqual(self.run_once(), 0, self.log)
        self.assertEqual([r[2] for r in self.router.rules], ["2001:db8:1::99", NEW])
        self.assertEqual(self.router.edits[0][1]["x.Description"], "x260v6")
        self.assertFalse(any("Port" in k for k in self.router.edits[0][1]))
        self.assertFalse(self.router.session)

    def test_same_address_never_contacts_router(self):
        self.run_once()
        before = len(self.router.calls)
        self.assertEqual(self.run_once(), 0)
        self.assertEqual(len(self.router.calls), before)

    def test_rule_already_correct_is_not_written(self):
        self.assertEqual(self.run_once("2001:db8:1:0::13"), 0)
        self.assertEqual(self.router.edits, [])

    def test_rejected_password_is_tried_once_until_rewritten(self):
        self.write_password("mala")
        for _ in range(5):
            self.assertEqual(self.run_once(), 1)
            self.now += 10**6
        self.assertEqual(self.logins(), 1)
        self.write_password("p+ñ&=1")
        self.assertEqual(self.run_once(), 0)
        self.assertEqual(self.router.rules[1][2], NEW)

    def test_lost_login_reply_waits_before_retrying(self):
        self.router.drop = "/login.cgi"
        self.assertEqual(self.run_once(), 1)
        self.run_once()
        self.assertEqual(self.logins(), 1)
        self.router.drop, self.now = None, self.now + 3601
        self.assertEqual(self.run_once(), 0)

    def test_death_during_login_does_not_chain_attempts(self):
        class Killed(BaseException): pass
        r = sync.Router("127.0.0.1", self.router.server_port)
        def die(*_): raise Killed
        r.login = die
        with self.assertRaises(Killed):
            sync.sync(r, "entel", "x260v6", self.dir, address=lambda: NEW,
                      now=lambda: self.now, sleep=lambda _: None, log=self.log.append)
        self.run_once()
        self.assertEqual(self.logins(), 0)

    def test_does_not_use_last_attempts_before_lockout(self):
        self.router.login_times = "2"
        self.assertEqual(self.run_once(), 1)
        self.assertEqual(self.logins(), 0)

    def test_missing_or_duplicate_rule_changes_nothing(self):
        for rules in ([], [["1", "1", OLD, "", "", "x260v6"], ["2", "1", OLD, "", "", "x260v6"]]):
            self.router.rules, self.now = rules, self.now + 3601
            self.assertEqual(self.run_once(), 1)
            self.assertEqual(self.router.edits, [])
            self.assertFalse(self.router.session)

    def test_unsaved_change_is_reported_and_retried(self):
        self.router.ignore_edits = True
        self.assertEqual(self.run_once(), 1)
        self.router.ignore_edits, self.now = False, self.now + 3601
        self.assertEqual(self.run_once(), 0)

    def test_failed_logout_keeps_the_result(self):
        self.router.drop = "/logout.cgi"
        self.assertEqual(self.run_once(), 0)
        self.assertEqual(json.loads((self.dir / "state.json").read_text()), {"address": NEW})

    def test_unstable_or_absent_address_does_nothing(self):
        self.assertEqual(self.run_once(OLD, NEW), 0)
        self.assertEqual(self.run_once(None), 0)
        self.assertEqual(self.router.calls, [])

    def test_missing_password_and_corrupt_state(self):
        (self.dir / "state.json").write_text("{roto")
        (self.dir / "password").unlink()
        self.assertEqual(self.run_once(), 1)
        self.write_password("p+ñ&=1")
        self.assertEqual(self.run_once(), 0)

    def test_password_never_logged(self):
        self.write_password("secreta-xyz")
        self.run_once()
        self.assertNotIn("secreta", " ".join(self.log) + (self.dir / "state.json").read_text())


if __name__ == "__main__":
    unittest.main()
