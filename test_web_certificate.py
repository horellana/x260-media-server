import http.server
import os
import pathlib
import subprocess
import tempfile
import threading
import unittest
import urllib.parse

SCRIPT = pathlib.Path(__file__).with_name("web-certificate.sh")
NAME = "prueba.duckdns.org"


class ScriptTest(unittest.TestCase):
    def setUp(self):
        self.requests, self.answer = [], b"OK"
        test = self

        class Api(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                url = urllib.parse.urlsplit(self.path)
                test.requests.append((url.path, dict(urllib.parse.parse_qsl(url.query))))
                self.send_response(200)
                self.end_headers()
                self.wfile.write(test.answer)

            def log_message(self, *args):
                pass

        self.api = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Api)
        threading.Thread(target=self.api.serve_forever, daemon=True).start()
        self.dir = tempfile.TemporaryDirectory()
        self.state = pathlib.Path(self.dir.name)
        (self.state / "token").write_text("secreto\n")
        (self.state / "bin").mkdir()
        self.address("192.168.1.20")

    def tearDown(self):
        self.api.shutdown()
        self.api.server_close()
        self.dir.cleanup()

    def address(self, ip):
        fake = self.state / "bin/ip"
        fake.write_text(f"#!/bin/sh\necho '192.0.2.1 via 192.168.1.1 dev x src {ip} uid 0'\n")
        fake.chmod(0o755)

    def run_script(self, *args, code=None):
        env = {**os.environ, "WEB_STATE": str(self.state), "WEB_DNS_WAIT": "0",
               "WEB_TOKEN": str(self.state / "token"),
               "WEB_API": f"http://127.0.0.1:{self.api.server_port}",
               "PATH": f"{self.state}/bin:{os.environ['PATH']}"}
        command = ["sh", str(SCRIPT), *args]
        if code:  # ejecuta una función suelta del script
            text = SCRIPT.read_text().split("\ncase ${1-} in")[0]
            command = ["sh", "-c", text + "\n" + code]
        return subprocess.run(command, env=env, capture_output=True, text=True,
                              timeout=20)

    def test_challenge_is_published_and_removed(self):
        self.assertEqual(self.run_script("begin", "dns-01", NAME, "t", "VALOR").returncode, 0)
        self.run_script("done", "dns-01", NAME, "t", "VALOR")
        base = {"domains": "prueba", "token": "secreto", "txt": "VALOR"}
        self.assertEqual(self.requests, [("/update", base),
                                         ("/update", {**base, "clear": "true"})])

    def test_other_challenges_are_declined(self):
        self.assertNotEqual(self.run_script("begin", "http-01", NAME, "t", "v").returncode, 0)
        self.assertEqual(self.requests, [])

    def test_challenge_fails_if_the_api_rejects_it(self):
        self.answer = b"KO"
        self.assertNotEqual(self.run_script("begin", "dns-01", NAME, "t", "v").returncode, 0)

    def test_address_is_published_only_when_it_changes(self):
        for ip in ("192.168.1.20", "192.168.1.20", "192.168.1.30"):
            self.address(ip)
            self.run_script(code=f"publish_address {NAME}")
        self.assertEqual([r[1]["ip"] for r in self.requests],
                         ["192.168.1.20", "192.168.1.30"])

    def test_a_failed_address_is_retried(self):
        self.answer = b"KO"
        self.run_script(code=f"publish_address {NAME}")
        self.answer = b"OK"
        self.run_script(code=f"publish_address {NAME}")
        self.assertEqual(len(self.requests), 2)

    def test_a_public_address_is_never_published(self):
        for ip in ("8.8.8.8", "172.32.0.1", ""):
            self.address(ip)
            self.run_script(code=f"publish_address {NAME}")
        self.assertEqual(self.requests, [])

    def test_nothing_changes_while_the_certificate_is_the_same(self):
        for path, text in (("acme/x/cert.pem", "c"), ("acme/private/x/key.pem", "k")):
            (self.state / path).parent.mkdir(parents=True, exist_ok=True)
            (self.state / path).write_text(text)
        codes = [self.run_script(code="install_certificate x").returncode for _ in "ab"]
        self.assertEqual(codes, [0, 1])
        self.assertEqual((self.state / "web.crt").read_text(), "c")
        self.assertEqual((self.state / "web.key").read_text(), "k")

    def test_provisional_certificate_is_kept_until_the_name_changes(self):
        seen = []
        for name in (NAME, NAME, "otro.duckdns.org"):
            self.assertEqual(self.run_script("init", name).returncode, 0)
            seen.append((self.state / "web.crt").read_bytes())
        self.assertEqual(seen[0], seen[1])
        self.assertNotEqual(seen[1], seen[2])

    def test_an_interrupted_registration_is_repeated_and_a_finished_one_is_not(self):
        fake = self.state / "bin/uacme"
        fake.write_text(f"""#!/bin/sh
case "$*" in *new) echo new >>{self.state}/calls; mkdir -p {self.state}/acme/private
echo k >{self.state}/acme/private/key.pem; [ -e {self.state}/ok ];; *) exit 1;; esac
""")
        fake.chmod(0o755)
        codes = [self.run_script(code="renew x").returncode]
        (self.state / "ok").touch()
        codes += [self.run_script(code="renew x").returncode for _ in "ab"]
        self.assertEqual(codes, [1, 0, 0])
        self.assertEqual((self.state / "calls").read_text(), "new\nnew\n")


if __name__ == "__main__":
    unittest.main()
