"""Pruebas de deploy-from-github.py con guix y herd simulados.

El git, los archivos, el bloqueo, los sockets, el HTTP y el saludo de SSH son de verdad,
todo en carpetas temporales y en 127.0.0.1.

    python3 -m unittest -v test_deploy_from_github
"""
import contextlib
import fcntl
import hashlib
import importlib.util
import json
import os
import pathlib
import shutil
import signal
import socket
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
import unittest
import warnings
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

SCRIPT = Path(__file__).with_name("deploy-from-github.py")
m = None
if SCRIPT.exists():
    spec = importlib.util.spec_from_file_location("deploy_from_github", SCRIPT)
    m = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = m  # dataclass lo busca ahí
    spec.loader.exec_module(m)

GIT = shutil.which("git")
GIT_ENV = dict(os.environ, GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1",
               GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.org",
               GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.org")
GUIX, HERD = "/simulado/guix", "/simulado/herd"
GUIX_DAEMON_PID = 4321

DOWNLOAD = ("12.3 MB would be downloaded:\n"
            "  /gnu/store/0c8nzx5q2m1v4b7y9d6f3h0j2k5l8m1n-linux-x260-7.3.11\n")
BUILD_KERNEL = ("The following derivation would be built:\n"
                "  /gnu/store/887833ybvm48laym1wxpwcbdfnilvlm3-linux-x260-7.3.11.drv\n")


class Hung(BaseException):
    """No es Exception para que el programa no la trate como un fallo más."""


@contextlib.contextmanager
def time_limit(seconds):
    """Hace fallar, en vez de colgar, a un programa que espera sin límite."""
    if signal.getitimer(signal.ITIMER_REAL)[0]:  # ya hay un límite por fuera
        yield
        return

    def expired(*_):
        raise Hung(f"sigue esperando después de {seconds} s")

    before = signal.signal(signal.SIGALRM, expired)
    signal.setitimer(signal.ITIMER_REAL, seconds)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, before)


def plain(text):
    """Minúsculas y sin acentos, para buscar palabras clave."""
    return "".join(c for c in unicodedata.normalize("NFD", text.lower())
                   if not unicodedata.combining(c))


def snapshot(root):
    """{ruta relativa: (contenido, ejecutable)}, o None si la carpeta no existe."""
    if not root.is_dir():
        return None
    return {str(p.relative_to(root)): (p.read_bytes(), bool(p.stat().st_mode & 0o100))
            for p in sorted(root.rglob("*")) if not p.is_dir()}


def write(path, text, mode=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    if mode:
        path.chmod(mode)


_trap = None


def _audit(event, arguments):
    if _trap:
        _trap(event, arguments)


sys.addaudithook(_audit)  # no se puede quitar: por eso el interruptor


@contextlib.contextmanager
def on_write_of(path, action):
    """Ejecuta `action` justo antes de que se escriba `path` (abrir o renombrar)."""
    def trap(event, arguments):
        if event == "os.rename":
            target = arguments[1]
        elif event == "open" and arguments[2] & (os.O_WRONLY | os.O_RDWR):
            target = arguments[0]
        else:
            return
        if not isinstance(target, int) and os.fsdecode(target) == str(path):
            action()

    global _trap
    _trap = trap
    try:
        yield
    finally:
        _trap = None


# --- repositorio de origen -------------------------------------------------

def git(repository, *arguments):
    return subprocess.run([GIT, "-C", str(repository), *arguments], env=GIT_ENV,
                          check=True, capture_output=True, text=True,
                          timeout=10).stdout.strip()


def commit(repository, files, removed=()):
    for name, (text, mode) in files.items():
        write(repository / name, text, mode)
    for name in removed:
        (repository / name).unlink()
    git(repository, "add", "-A")
    git(repository, "commit", "-q", "--allow-empty", "-m", "cambio")
    return git(repository, "rev-parse", "HEAD")


def version(number):
    return f"version {number}\n"


FIRST_TREE = {
    "x260.scm": (version(1), 0o644),
    "kernel/channel/x260/kernel.scm": (";; canal\n", 0o644),
    "torrent-sort.sh": ("#!/bin/sh\n", 0o755),
    "removed-later.txt": ("sobra\n", 0o644),
}

_template = None


def origin_template():
    """El origen se crea una vez; cada prueba trabaja sobre una copia."""
    global _template
    if _template is None:
        directory = tempfile.TemporaryDirectory()
        unittest.addModuleCleanup(forget_template)
        repository = Path(directory.name, "origin")
        repository.mkdir()
        git(repository, "init", "-q", "-b", "master")
        commits = {1: commit(repository, FIRST_TREE)}
        commits[2] = commit(repository, {"x260.scm": (version(2), 0o644),
                                         "added.txt": ("nuevo\n", 0o644)},
                            removed=["removed-later.txt"])
        commits[3] = commit(repository, {"x260.scm": (version(3), 0o644)})
        git(repository, "checkout", "-q", "-b", "other", commits[1])
        commits["other"] = commit(repository, {"x260.scm": (version(9), 0o644)})
        git(repository, "checkout", "-q", "master")
        _template = directory, repository, commits
    return _template[1], _template[2]


def forget_template():
    global _template
    _template[0].cleanup()
    _template = None


# --- sistemas de Guix simulados --------------------------------------------

def store_file(store, name, text):
    digest = hashlib.sha1((name + text).encode()).hexdigest()[:32]
    path = store / f"{digest}-{name}"
    write(path, text)
    return path


def fake_system(store, services, kernel="7.3.11"):
    """services: {(nombre, alias...): versión}.  Imita boot -> shepherd.conf -> servicios."""
    files = []
    for provisions, number in services.items():
        files.append(store_file(
            store, f"shepherd-{'-'.join(provisions)}.scm",
            "(begin (use-modules (srfi srfi-1)) "
            f"(service (quote ({' '.join(provisions)})) "
            "#:documentation (quote \"[No documentation.]\") "
            "#:requirement (quote (user-processes)) #:respawn? (quote #t) "
            f"#:start (make-forkexec-constructor (list \"/bin/x\" \"{number}\"))))\n"))
    quoted = " ".join(f'"{f}"' for f in files)
    conf = store_file(
        store, "shepherd.conf",
        "(begin (use-modules (srfi srfi-1)) (register-services (filter-map "
        f"(lambda (file) (primitive-load file)) (quote ({quoted})))))\n")
    system = store_file(store, "system-marker", conf.name + kernel).with_suffix(".system")
    system.mkdir(exist_ok=True)
    write(system / "boot",
          '(begin (primitive-load "/gnu/store/x-activate.scm") '
          f'(execl "/x/bin/shepherd" "shepherd" "--config" "{conf}"))\n')
    (system / "shepherd.conf").symlink_to(conf)
    profile = store / f"{kernel}-linux-profile"
    write(profile / "bzImage", kernel)
    (system / "kernel").symlink_to(profile)
    return system


def services(grafana=1, ssh=1, extra=None, without=()):
    table = {("mcron",): 1, ("grafana",): grafana, ("vector",): 1, ("jellyfin",): 1,
             ("ssh-daemon", "ssh", "sshd"): ssh, ("rtorrent",): 1, ("log-rotation",): 1}
    table.update(extra or {})
    return {k: v for k, v in table.items() if k[0] not in without}


# --- servidores locales ------------------------------------------------------

class WebServer(ThreadingHTTPServer):
    daemon_threads = True
    block_on_close = False

    def __init__(self, handler):
        super().__init__(("127.0.0.1", 0), handler)
        self.status, self.requests = 200, []
        self.release = threading.Event()

    def handle_error(self, request, client_address):
        pass


class HealthHandler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def reply(self, status, body, headers=()):
        self.send_response(status)
        for name, value in headers:
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.server.status == "drop":
            self.close_connection = True
        else:
            self.reply(self.server.status, b'{"ok": true}')


class ChecksHandler(HealthHandler):
    def do_GET(self):
        server, url = self.server, urlsplit(self.path)
        server.requests.append(self.path)
        if server.status == "drop":
            self.close_connection = True
        elif server.status == "silent":
            server.release.wait(5)
            self.close_connection = True
        elif server.body is not None:
            self.reply(server.status, server.body)
        elif server.status != 200:
            self.reply(server.status, b'{"message": "rate limit"}')
        else:  # pagina como la API de GitHub
            query = parse_qs(url.query)
            page = int(query.get("page", ["1"])[0])
            size = min(int(query.get("per_page", ["30"])[0]), 100)
            total = len(server.runs) if server.total is None else server.total
            headers = [("Content-Type", "application/json")]
            if page * size < len(server.runs):
                next_url = (f"http://127.0.0.1:{server.server_port}{url.path}"
                            f"?per_page={size}&page={page + 1}")
                headers.append(("Link", f'<{next_url}>; rel="next"'))
            body = {"total_count": total,
                    "check_runs": server.runs[(page - 1) * size:page * size]}
            self.reply(200, json.dumps(body).encode(), headers)


class SshServer(socketserver.ThreadingTCPServer):
    daemon_threads = True
    block_on_close = False

    def __init__(self):
        super().__init__(("127.0.0.1", 0), SshHandler)
        self.banner = b"SSH-2.0-OpenSSH_9.9\r\n"

    def handle_error(self, request, client_address):
        pass


class SshHandler(socketserver.BaseRequestHandler):
    def handle(self):
        self.request.sendall(self.server.banner)


def check_run(name, conclusion="success", status="completed", app="github-actions"):
    return {"name": name, "status": status, "conclusion": conclusion,
            "app": {"slug": app}}


GREEN = [check_run("test"), check_run("system")]


# --- el mundo de una prueba --------------------------------------------------

class World:
    """Un X260 de mentira con la versión 1 instalada."""

    def __init__(self, case):
        directory = tempfile.TemporaryDirectory()
        case.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        template, commits = origin_template()
        self.commits = dict(commits)
        self.origin = self.root / "origin"
        shutil.copytree(template, self.origin, symlinks=True)

        self.configuration = self.root / "etc/guix-system"
        self.new = self.root / "etc/guix-system.new"
        self.previous = self.root / "etc/guix-system.previous"
        for name, (text, mode) in FIRST_TREE.items():
            write(self.configuration / name, text, mode)
        self.original = snapshot(self.configuration)

        self.state = self.root / "state"
        self.state.mkdir()
        self.deployed = self.state / "deployed-commit"
        self.marker = self.state / "in-progress.json"
        self.deployed.write_text(self.commits[1] + "\n")
        self.log = self.root / "github-deploy.log"

        self.store = self.root / "store"
        self.store.mkdir()
        self.systems = {}
        for number, table in ((1, services()), (2, services(grafana=2, ssh=2)),
                              (3, services(grafana=3, ssh=2)), (4, services(grafana=4))):
            self.add_system(number, table)
        self.current_system = self.root / "current-system"
        self.booted_system = self.root / "booted-system"
        self.current_system.symlink_to(self.systems[version(1)][0])
        self.booted_system.symlink_to(self.systems[version(1)][0])

        self.proc = self.root / "proc"
        for pid, name in ((1, "shepherd"), (GUIX_DAEMON_PID, "guix-daemon"), (99, "nginx")):
            write(self.proc / f"{pid}/comm", name + "\n")
            write(self.proc / f"{pid}/cmdline", f"/gnu/store/x/bin/{name}\0--opcion\0")
            write(self.proc / f"{pid}/stat", f"{pid} ({name}) S 1 1 1 0\n")
            write(self.proc / f"{pid}/status", f"Name:\t{name}\nPid:\t{pid}\nPPid:\t1\n")
            (self.proc / f"{pid}/exe").symlink_to(f"/gnu/store/x/bin/{name}")

        self.running = {p[0] for p in self.systems[version(1)][1]} | {"root"}
        self.timers = {"log-rotation"}
        self.down = set()
        self.calls, self.events, self.reconfigured, self.restarted = [], [], [], []
        self.unexpected = []
        self.hook = lambda kind, argument: None
        self.dry_run_output = DOWNLOAD
        self.priority_error = None
        self.clock = 0.0

        self.checks = self.server(case, WebServer(ChecksHandler))
        self.checks.runs, self.checks.total, self.checks.body = list(GREEN), None, None
        self.jellyfin = self.server(case, WebServer(HealthHandler))
        self.grafana = self.server(case, WebServer(HealthHandler))
        self.ssh = self.server(case, SshServer())

        self.settings = m.Settings(
            guix=GUIX, herd=HERD, git=GIT,
            configuration=self.configuration, state=self.state, log_file=self.log,
            current_system=self.current_system, booted_system=self.booted_system,
            proc=self.proc, repository_url=str(self.origin),
            checks_url=(f"http://127.0.0.1:{self.checks.server_port}"
                        "/repos/o/r/commits/{commit}/check-runs"),
            ssh_address=("127.0.0.1", self.ssh.server_address[1]),
            jellyfin_url=f"http://127.0.0.1:{self.jellyfin.server_port}/System/Info/Public",
            grafana_url=f"http://127.0.0.1:{self.grafana.server_port}/api/health",
            request_timeout=1, client_timeout=0.2, network_timeout=2,
            health_timeout=30, health_interval=5)
        # Igual al límite a propósito: un deploy sano no debe fallar por eso.
        self.settings.health_settle = 30

    def server(self, case, server):
        thread = threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True)
        thread.start()

        def stop():
            if isinstance(server, WebServer):
                server.release.set()
            server.shutdown()
            server.server_close()

        case.addCleanup(stop)
        return server

    def add_system(self, number, table, kernel="7.3.11"):
        self.systems[version(number)] = fake_system(self.store, table, kernel), table

    def activate(self, content):
        """Lo que hace reconfigure: cambia de sistema, quita y añade servicios."""
        def names(system):
            return {p[0] for p in system[1]}

        new = self.systems[content]
        current = os.path.realpath(self.current_system)
        old = next(s for s in self.systems.values() if os.path.realpath(s[0]) == current)
        self.running = (self.running & names(new)) | (names(new) - names(old)) | {"root"}
        self.current_system.unlink()
        self.current_system.symlink_to(new[0])

    def status(self):
        up = self.running - self.down
        known = {p[0] for _, table in self.systems.values() for p in table}
        lines = ["Started:", *(f" + {n}" for n in sorted(up - self.timers)),
                 "Running timers:", *(f" + {n}" for n in sorted(up & self.timers)),
                 "Stopped:", *(f" - {n}" for n in sorted(known - up)),
                 "One-shot:", " * user-homes", "Failed to start:", " - broken-one-shot"]
        return "\n".join(lines) + "\n"

    def run(self, *command, timeout):
        command = tuple(str(part) for part in command)
        if not timeout or timeout <= 0:
            self.unexpected.append(("sin tiempo máximo", command))
        if command[0] == GIT:
            return m.run(*command, timeout=timeout)
        self.calls.append(command)
        self.events.append(("command", command))
        new = str(self.new)
        if command == (GUIX, "build", "-n", "-L", new + "/kernel/channel", "linux-x260"):
            content = (self.new / "x260.scm").read_text()
            return self.hook("dry-run", content) or self.dry_run_output
        if command == (GUIX, "build", "-n", "--no-grafts", "-f",
                       new + "/published-packages.scm"):
            content = (self.new / "x260.scm").read_text()
            return self.hook("packages", content) or self.dry_run_output
        if command == (GUIX, "system", "build", new + "/x260.scm"):
            content = (self.new / "x260.scm").read_text()
            return self.hook("build", content) or "/gnu/store/x-system\n"
        if command == (GUIX, "system", "reconfigure", str(self.configuration / "x260.scm")):
            content = (self.configuration / "x260.scm").read_text()
            self.reconfigured.append(content)
            output = self.hook("reconfigure", content)
            self.activate(content)
            return output or "reconfigurado\n"
        if command == (HERD, "status"):
            return self.status()
        if command[:2] == (HERD, "restart") and len(command) == 3:
            self.restarted.append(command[2])
            self.hook("restart", command[2])
            self.running.add(command[2])
            return ""
        self.unexpected.append(command)
        raise AssertionError(f"orden no prevista: {command}")

    def lower_priority(self, pid):
        self.events.append(("priority", pid))
        if self.priority_error:
            raise self.priority_error

    def sleep(self, seconds):
        self.clock += max(seconds, 0)
        if self.clock > 100_000:
            raise Hung("los reintentos no terminan")

    def now(self):
        return self.clock

    def serve(self, connection):
        return m.serve(connection, self.settings, run=self.run,
                       lower_priority=self.lower_priority, sleep=self.sleep, now=self.now)

    def deploy(self, request="master", during=None):
        """Lanza un deploy con un cliente al otro lado.  `during` recibe su socket."""
        ours, client = socket.socketpair()
        received = bytearray()

        def read():
            with contextlib.suppress(OSError):
                while data := client.recv(65536):
                    received.extend(data)

        if isinstance(request, int):
            request = self.commits[request]
        if isinstance(request, str):
            request = request.encode() + b"\n"
        client.sendall(request)
        if during:
            during(client)
        reader = threading.Thread(target=read, daemon=True)
        reader.start()
        try:
            with time_limit(8):
                code = self.serve(ours)
        finally:
            ours.close()
            reader.join(5)
            client.close()
        return Reply(received.decode(errors="replace").splitlines(), code)


class Reply:
    def __init__(self, lines, code):
        self.lines, self.code = lines, code

    def results(self):
        return [line for line in self.lines if line.startswith("RESULT")]


class Case(unittest.TestCase):
    def setUp(self):
        if m is None:
            self.fail(f"falta {SCRIPT.name}: todavía no está escrito")


class DeployCase(Case):
    def setUp(self):
        super().setUp()
        self.world = self.make_world()

    def make_world(self):
        world = World(self)
        self.addCleanup(lambda: self.assertEqual(world.unexpected, []))
        return world

    def assert_ok(self, reply):
        self.assertEqual(reply.results(), ["RESULT ok"], reply.lines)
        self.assertEqual(reply.lines[-1], "RESULT ok")
        self.assertEqual(reply.code, 0)

    def assert_failed(self, reply):
        """Devuelve el motivo, en minúsculas y sin acentos."""
        self.assertEqual(len(reply.results()), 1, reply.lines)
        self.assertTrue(reply.lines[-1].startswith("RESULT failed: "), reply.lines)
        self.assertNotEqual(reply.code, 0)
        return plain(reply.lines[-1].removeprefix("RESULT failed: "))

    def untouched_state(self, world):
        return (snapshot(world.configuration), snapshot(world.previous),
                world.deployed.read_bytes() if world.deployed.exists() else None,
                world.marker.read_bytes() if world.marker.exists() else None,
                os.path.realpath(world.current_system))

    @contextlib.contextmanager
    def nothing_changes(self, world=None):
        world = world or self.world
        before = self.untouched_state(world)
        reconfigured = len(world.reconfigured)
        yield
        self.assertEqual(self.untouched_state(world), before)
        self.assertEqual(len(world.reconfigured), reconfigured)

    def assert_refused(self, request="master", world=None):
        world = world or self.world
        with self.nothing_changes(world):
            self.assert_failed(world.deploy(request))

    def assert_installed(self, number, world=None):
        world = world or self.world
        self.assertEqual((world.configuration / "x260.scm").read_text(), version(number))
        self.assertEqual(world.deployed.read_text(), world.commits[number] + "\n")
        self.assertFalse(world.marker.exists())

    def assert_original_restored(self, world=None):
        world = world or self.world
        self.assertEqual(snapshot(world.configuration), world.original)
        self.assertEqual(world.reconfigured[-1], version(1))
        self.assertEqual(os.path.realpath(world.current_system),
                         os.path.realpath(world.systems[version(1)][0]))
        self.assertEqual(world.deployed.read_text(), world.commits[1] + "\n")


def fail_reconfigure(*numbers, error=None):
    def hook(kind, content):
        if kind == "reconfigure" and content in [version(n) for n in numbers]:
            raise error or m.DeployError("reconfigure ha fallado")
    return hook


# --- petición ----------------------------------------------------------------

class RequestTest(Case):
    def test_master_and_a_full_commit_hash_are_accepted(self):  # T1
        commit_hash = "0123456789abcdef" * 2 + "01234567"
        self.assertEqual(m.parse_request(b"master\n"), "master")
        self.assertEqual(m.parse_request(commit_hash.encode() + b"\n"), commit_hash)

    def test_anything_else_is_rejected(self):  # T2
        good = b"a" * 40
        for line in (b"", b"\n", b"master", good, b"Master\n", b"A" * 40 + b"\n",
                     b"a" * 39 + b"\n", b"a" * 41 + b"\n", b"g" * 40 + b"\n", b"HEAD\n",
                     b"refs/heads/master\n", b"--upload-pack=x\n", b" master\n",
                     b"master \n", b" " + good + b"\n", good + b" \n", b"master\r\n",
                     good + b"\r\n", b"master\0\n", b"\0master\n", "máster\n".encode(),
                     b"\xff\xfe\n", "١".encode() * 20 + b"\n", b"master\n\n",
                     good + b"\n\n", b"master\nmaster\n", b"master\n" + good + b"\n"):
            with self.subTest(line=line), self.assertRaises(m.DeployError):
                m.parse_request(line)


class ReadRequestTest(Case):
    def setUp(self):
        super().setUp()
        self.server, self.client = socket.socketpair()
        self.addCleanup(self.server.close)
        self.addCleanup(self.client.close)

    def assert_rejected(self, timeout, at_least=0.0, at_most=1.5):
        start = time.monotonic()
        with time_limit(5), self.assertRaises(m.DeployError):
            m.read_request(self.server, timeout)
        elapsed = time.monotonic() - start
        self.assertGreaterEqual(elapsed, at_least)
        self.assertLess(elapsed, at_most)

    def test_an_overlong_line_is_rejected_without_reading_it_all(self):  # T3
        self.client.sendall(b"a" * 200 + b"\n")
        self.assert_rejected(timeout=3, at_most=1)
        self.server.settimeout(1)
        self.assertGreaterEqual(len(self.server.recv(1000, socket.MSG_PEEK)), 201 - 65)

    def test_a_connection_closed_before_the_newline_is_rejected(self):  # T3
        self.client.sendall(b"master")
        self.client.shutdown(socket.SHUT_WR)
        self.assert_rejected(timeout=3, at_most=1)

    def test_a_silent_client_is_rejected_at_the_deadline(self):  # T3
        self.assert_rejected(timeout=0.2, at_least=0.15)

    def test_a_client_sending_byte_by_byte_cannot_extend_the_deadline(self):  # T3
        stop = threading.Event()

        def trickle():
            with contextlib.suppress(OSError):
                for byte in b"a" * 40 + b"\n":
                    if stop.wait(0.1):
                        return
                    self.client.sendall(bytes([byte]))

        thread = threading.Thread(target=trickle, daemon=True)
        thread.start()
        try:
            self.assert_rejected(timeout=0.3, at_least=0.25, at_most=1.2)
        finally:
            stop.set()
            thread.join(2)


class RejectedRequestTest(DeployCase):
    def test_a_rejected_request_runs_nothing_and_changes_nothing(self):  # T4
        for request in (b"HEAD\n", b"--upload-pack=x\n", b"a" * 500):
            with self.subTest(request=request[:20]):
                with self.nothing_changes():
                    self.assert_failed(self.world.deploy(request))
                self.assertEqual(self.world.calls, [])
                self.assertEqual(self.world.checks.requests, [])
                self.assertFalse(self.world.new.exists())
                self.assertFalse((self.world.state / "repository").exists())


# --- de dónde viene el commit --------------------------------------------------

class TrustTest(DeployCase):
    def test_a_commit_of_another_branch_or_unknown_is_refused(self):  # T5
        for request in (self.world.commits["other"], "0" * 40):
            with self.subTest(request=request):
                self.assert_refused(request)

    def test_a_commit_older_than_the_deployed_one_is_refused(self):  # T6
        self.assert_ok(self.world.deploy(2))
        self.assert_refused(1)

    def test_the_deployed_commit_can_be_installed_again(self):  # T7
        self.assert_ok(self.world.deploy(2))
        self.assert_ok(self.world.deploy(2))
        self.assertEqual(self.world.reconfigured, [version(2)] * 2)
        self.assert_installed(2)

    def test_without_a_deployed_commit_any_commit_of_master_is_accepted(self):  # T8
        self.world.deployed.unlink()
        self.assert_ok(self.world.deploy(1))
        self.assert_installed(1)

    def test_a_corrupt_deployed_commit_is_refused(self):  # T9
        for text in ("", "basura\n", "--help\n", "master\n", "0" * 40 + "\n"):
            with self.subTest(text=text):
                self.world.deployed.write_text(text)
                self.assert_refused()

    def test_a_deployed_commit_no_longer_in_master_is_refused(self):  # T9
        self.assert_ok(self.world.deploy(2))
        git(self.world.origin, "reset", "-q", "--hard", self.world.commits[1])
        commit(self.world.origin, {"x260.scm": (version(4), 0o644)})
        self.assert_refused()

    def test_if_the_fetch_fails_the_old_clone_is_not_used(self):  # T10
        self.assert_ok(self.world.deploy(2))
        self.world.settings.repository_url = str(self.world.root / "no-existe")
        for request in ("master", self.world.commits[3], self.world.commits[2]):
            with self.subTest(request=request):
                self.assert_refused(request)


# --- integración continua ------------------------------------------------------

class ChecksTest(Case):
    def test_test_and_system_in_success_with_skipped_and_neutral_are_green(self):  # T11
        self.assertIsNone(m.checks_problem(GREEN))
        self.assertIsNone(m.checks_problem(
            GREEN + [check_run("kernel", "skipped"), check_run("lint", "neutral"),
                     check_run("other-bot", app="another-app")]))

    def test_anything_else_is_not_green(self):  # T12
        test, system = GREEN

        def without(run, field):
            return {k: v for k, v in run.items() if k != field}

        table = {
            "queued": [*GREEN, check_run("x", None, "queued")],
            "in progress": [test, check_run("system", None, "in_progress")],
            "not completed but success": [test, check_run("system", "success", "in_progress")],
            "failure": [test, check_run("system", "failure")],
            "another check failed": [*GREEN, check_run("x", "failure")],
            "cancelled": [*GREEN, check_run("x", "cancelled")],
            "timed out": [*GREEN, check_run("x", "timed_out")],
            "null conclusion": [*GREEN, check_run("x", None)],
            "unknown conclusion": [*GREEN, check_run("x", "banana")],
            "missing test": [system],
            "missing system": [test],
            "test skipped everywhere but absent system": [check_run("test", "skipped")],
            "test from another app": [check_run("test", app="another-app"), system],
            "duplicate with one failed": [*GREEN, check_run("test", "failure")],
            "duplicate with the failed one first": [check_run("test", "failure"), *GREEN],
            "empty": [],
            "no status": [test, without(system, "status")],
            "no conclusion": [test, without(system, "conclusion")],
            "no name": [*GREEN, without(test, "name") | {"conclusion": "failure"}],
            "no app": [without(test, "app"), system],
            "empty object": [*GREEN, {}],
        }
        for name, runs in table.items():
            with self.subTest(name):
                self.assertIsInstance(m.checks_problem(runs), str)


class ChecksApiTest(DeployCase):
    def many(self, failed=None):
        runs = GREEN + [check_run(f"job-{i}") for i in range(128)]
        if failed is not None:
            runs[failed] = check_run(f"job-{failed}", "failure")
        return runs

    def test_the_checks_of_every_page_are_read(self):  # T13
        self.world.checks.runs = self.many()
        with time_limit(5):
            found = m.fetch_check_runs(self.world.settings.checks_url,
                                       self.world.commits[2], 2)
        self.assertEqual([r["name"] for r in found],
                         [r["name"] for r in self.world.checks.runs])

    def test_a_failure_on_the_second_page_is_seen(self):  # T13
        self.world.checks.runs = self.many(failed=120)
        self.assert_refused()

    def test_fewer_checks_than_announced_are_refused(self):  # T13
        self.world.checks.total = 3
        self.assert_refused()

    def test_an_api_error_refuses_the_deploy(self):  # T14
        for name, status, body in (
                ("403", 403, None), ("500", 500, None),
                ("invalid JSON", 200, b"<html>"), ("a list", 200, b"[]"),
                ("no check_runs", 200, b'{"total_count": 2}'),
                ("check_runs not a list", 200, b'{"total_count": 2, "check_runs": "ok"}'),
                ("dropped", "drop", None), ("no answer", "silent", None)):
            with self.subTest(name):
                self.world.checks.status, self.world.checks.body = status, body
                self.world.settings.network_timeout = 0.3 if status == "silent" else 2
                self.assert_refused()


# --- el kernel y la compilación previa -----------------------------------------

class KernelOutputTest(Case):
    def test_a_kernel_to_compile_is_recognised(self):  # T15
        plural = ("The following derivations would be built:\n"
                  "  /gnu/store/aaaa-hello-2.12.drv\n"
                  "  /gnu/store/887833ybvm48laym1wxpwcbdfnilvlm3-linux-x260-7.3.11.drv\n"
                  "  /gnu/store/bbbb-profile.drv\n")
        for output in (BUILD_KERNEL, plural, BUILD_KERNEL + DOWNLOAD, DOWNLOAD + plural):
            with self.subTest(output=output):
                self.assertTrue(m.kernel_would_be_built(output))

    def test_a_downloaded_or_present_kernel_is_not_a_compilation(self):  # T15
        other = ("The following derivation would be built:\n"
                 "  /gnu/store/aaaa-hello-2.12.drv\n")
        present = "/gnu/store/0c8nzx5q2m1v4b7y9d6f3h0j2k5l8m1n-linux-x260-7.3.11\n"
        for output in (DOWNLOAD, present, other + DOWNLOAD, other + present, ""):
            with self.subTest(output=output):
                self.assertFalse(m.kernel_would_be_built(output))


class PackagesOutputTest(Case):
    def test_lists_what_would_be_compiled_and_not_what_is_downloaded(self):
        output = ("The following derivations would be built:\n"
                  "  /gnu/store/4vkkpi8srraminj6986nkj6zml9rml0v-ffmpeg-pausable-8.1.2.drv\n"
                  "  /gnu/store/8qfgr756j9hzn3r9fhdz03q4an3fvf97-ffmpeg-8.1.2.tar.zst.drv\n"
                  "The following file would be downloaded:\n"
                  "  /gnu/store/a2dvcakc2c2acyan8adsv4ww9lgv05v0-mergerfs-2.42.0\n")
        self.assertEqual(m.packages_to_build(output),
                         ["ffmpeg-8.1.2.tar.zst", "ffmpeg-pausable-8.1.2"])
        for output in (DOWNLOAD, "", "/gnu/store/a2dvcakc2c2acyan8adsv4ww9lgv05v0-x-1\n"):
            with self.subTest(output=output):
                self.assertEqual(m.packages_to_build(output), [])


class BeforeSwapTest(DeployCase):
    def test_a_kernel_that_would_be_compiled_refuses_the_deploy(self):  # T16
        self.world.hook = lambda kind, content: (
            BUILD_KERNEL if kind == "dry-run" and content == version(2) else None)
        self.assert_refused(2)
        self.assert_ok(self.world.deploy(3))  # mira el árbol nuevo, no el instalado

    def test_a_failed_dry_run_refuses_the_deploy(self):  # T16
        def hook(kind, content):
            if kind == "dry-run":
                raise m.DeployError("guix build -n ha fallado")

        self.world.hook = hook
        self.assert_refused()

    def test_a_package_that_would_be_compiled_refuses_the_deploy(self):
        # Como el último commit, pero con la lista.
        with_list = commit(self.world.origin,
                           {"published-packages.scm": ("(list)", 0o644)})
        building = ("The following derivation would be built:\n  /gnu/store/"
                    "4vkkpi8srraminj6986nkj6zml9rml0v-ffmpeg-pausable-8.1.2.drv\n")
        self.world.hook = lambda kind, content: building if kind == "packages" else None
        self.assert_refused(with_list)
        self.assertEqual(self.world.reconfigured, [])
        self.world.hook = lambda kind, content: None  # ya publicado: se descarga
        self.assert_ok(self.world.deploy(with_list))

    def test_a_failed_build_refuses_before_touching_the_system(self):  # T41
        def hook(kind, content):
            if kind == "build":
                raise m.DeployError("no compila")

        self.world.hook = hook
        self.assert_refused()
        self.assertEqual(self.world.reconfigured, [])
        self.assertFalse(self.world.marker.exists())

    def test_no_ssh_greeting_beforehand_refuses_the_deploy(self):  # T43
        self.world.ssh.banner = b""
        self.assert_refused()
        self.assertEqual(self.world.reconfigured, [])
        self.assertFalse(self.world.marker.exists())


# --- el camino bueno -----------------------------------------------------------

class MainPathTest(DeployCase):
    def test_a_deploy_installs_exactly_the_commit_and_records_it(self):  # T17
        world = self.world
        write(world.configuration / "local-only.txt", "a mano\n")
        reply = world.deploy("master")
        self.assert_ok(reply)
        expected = {name: (text.encode(), mode == 0o755)
                    for name, (text, mode) in FIRST_TREE.items()
                    if name != "removed-later.txt"}
        expected["x260.scm"] = (version(3).encode(), False)
        expected["added.txt"] = (b"nuevo\n", False)
        self.assertEqual(snapshot(world.configuration), expected)
        self.assert_installed(3)
        self.assertEqual(world.reconfigured, [version(3)])
        self.assertIn(world.commits[3], world.checks.requests[0])
        guix = [c[1:3] for c in world.calls if c[0] == GUIX]
        self.assertEqual([c[:2] for c in guix],
                         [("build", "-n"), ("system", "build"), ("system", "reconfigure")])
        self.assertIn("RESULT ok", world.log.read_text())
        with open(world.state / "lock") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_a_second_deploy_of_master_picks_up_a_later_commit(self):  # T18
        self.assert_ok(self.world.deploy())
        self.world.commits[4] = commit(self.world.origin,
                                       {"x260.scm": (version(4), 0o644)})
        self.assert_ok(self.world.deploy())
        self.assert_installed(4)


# --- servicios -----------------------------------------------------------------

ALLOWED = ("grafana", "loki", "vector", "victoria-metrics", "x260-metrics",
           "prometheus-node-exporter", "nginx", "mcron")
BY_HAND = ("jellyfin", "rtorrent", "ssh-daemon", "nftables", "NetworkManager",
           "guix-daemon")
ALIASES = {"ssh-daemon": ("ssh-daemon", "ssh", "sshd"),
           "NetworkManager": ("NetworkManager", "networking")}


def every_service(number, *names):
    return {ALIASES.get(n, (n,)): number for n in names}


class ServiceFilesTest(Case):
    def setUp(self):
        super().setUp()
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.store = Path(directory.name)

    def test_services_are_named_by_their_first_provision(self):  # T19
        system = fake_system(self.store, every_service(
            1, "ssh-daemon", "NetworkManager", "grafana"))
        found = m.system_services(system)
        self.assertEqual(set(found), {"ssh-daemon", "NetworkManager", "grafana"})
        self.assertTrue(str(found["ssh-daemon"]).endswith(
            "-shepherd-ssh-daemon-ssh-sshd.scm"))
        self.assertTrue(Path(found["grafana"]).is_file())

    def test_changed_services_are_split_by_who_may_restart_them(self):  # T19
        old = every_service(1, *ALLOWED, *BY_HAND, "removed") | {("same",): 1}
        new = every_service(2, *ALLOWED, *BY_HAND, "added") | {("same",): 1}
        restart, by_hand = m.changed_services(
            m.system_services(fake_system(self.store, old)),
            m.system_services(fake_system(self.store, new)))
        self.assertEqual(sorted(restart), sorted(ALLOWED))
        self.assertEqual(sorted(by_hand), sorted(BY_HAND))

    def test_unchanged_allowed_services_are_not_listed(self):  # T19
        table = every_service(1, *ALLOWED, *BY_HAND)
        found = m.system_services(fake_system(self.store, table))
        restart, by_hand = m.changed_services(found, dict(found))
        self.assertEqual((list(restart), list(by_hand)), ([], []))


class RestartTest(DeployCase):
    def test_only_changed_allowed_and_running_services_are_restarted(self):  # T20
        world = self.world
        changed = ("grafana", "nginx", "loki", "jellyfin", "rtorrent", "ssh-daemon",
                   "nftables", "NetworkManager", "guix-daemon")
        same = every_service(1, "vector", "mcron")
        world.add_system(1, every_service(1, *changed) | same)
        world.add_system(2, every_service(2, *changed) | same | {("x260-metrics",): 2})
        world.current_system.unlink()
        world.current_system.symlink_to(world.systems[version(1)][0])
        world.running = {*changed, "vector", "mcron", "root"} - {"loki"}
        reply = world.deploy(2)
        self.assert_ok(reply)
        self.assertEqual(sorted(world.restarted), ["grafana", "nginx"])
        text = "\n".join(reply.lines)
        for name in ("jellyfin", "rtorrent", "ssh-daemon", "nftables",
                     "NetworkManager", "guix-daemon"):
            self.assertIn(name, text)

    def test_removing_a_service_does_not_cause_a_rollback(self):  # T21
        self.world.add_system(2, services(grafana=2, without=("rtorrent", "vector")))
        self.assert_ok(self.world.deploy(2))
        self.assertEqual(self.world.reconfigured, [version(2)])
        self.assertEqual(self.world.restarted, ["grafana"])
        self.assert_installed(2)


class RebootWarningTest(DeployCase):
    def test_a_different_installed_kernel_is_warned_about(self):  # T22
        world = self.world
        self.assert_ok(world.deploy(2))
        same = world.deploy(2)
        self.assert_ok(same)
        world.booted_system.unlink()
        world.booted_system.symlink_to(
            fake_system(world.store, services(), kernel="7.3.0"))
        different = world.deploy(2)
        self.assert_ok(different)
        added = set(different.lines) - set(same.lines)
        self.assertTrue(any("kernel" in plain(line) for line in added), different.lines)


# --- vuelta atrás --------------------------------------------------------------

class RollbackTest(DeployCase):
    def assert_rolled_back(self, reply):
        reason = self.assert_failed(reply)
        self.assertIn("vuelta atras", reason)
        self.assertNotIn("a mano", reason)
        self.assert_original_restored()
        self.assertFalse(self.world.marker.exists())

    def test_a_failed_reconfigure_restores_the_previous_folder(self):  # T23
        for error in (m.DeployError("no activa"), OSError("sin espacio")):
            with self.subTest(error=type(error).__name__):
                self.world = self.make_world()
                self.world.hook = fail_reconfigure(2, error=error)
                self.assert_rolled_back(self.world.deploy(2))
                self.assertEqual(self.world.reconfigured, [version(2), version(1)])

    def test_a_failed_restart_rolls_back_and_restarts_the_same_services(self):  # T24
        world = self.world

        def hook(kind, argument):
            if kind == "restart" and world.reconfigured == [version(2)]:
                raise m.DeployError("grafana no arranca")

        world.hook = hook
        self.assert_rolled_back(world.deploy(2))
        self.assertEqual(world.reconfigured, [version(2), version(1)])
        self.assertEqual(world.restarted, ["grafana", "grafana"])

    def test_every_health_check_can_cause_a_rollback(self):  # T25
        faults = {
            "a service is down": lambda w, bad: setattr(
                w, "down", {"rtorrent"} if bad else set()),
            "a timer is down": lambda w, bad: setattr(
                w, "down", {"log-rotation"} if bad else set()),
            "no SSH greeting": lambda w, bad: setattr(
                w.ssh, "banner", b"otra cosa\r\n" if bad else b"SSH-2.0-x\r\n"),
            "SSH closes": lambda w, bad: setattr(
                w.ssh, "banner", b"" if bad else b"SSH-2.0-x\r\n"),
            "Jellyfin answers 500": lambda w, bad: setattr(
                w.jellyfin, "status", 500 if bad else 200),
            "Grafana is closed": lambda w, bad: setattr(
                w.grafana, "status", "drop" if bad else 200),
        }
        for name, fault in faults.items():
            with self.subTest(name):
                self.world = world = self.make_world()

                def hook(kind, content, world=world, fault=fault):
                    if kind == "reconfigure":
                        fault(world, content == version(2))

                world.hook = hook
                self.assert_rolled_back(world.deploy(2))

    def test_a_service_that_answers_late_but_in_time_is_accepted(self):  # T26
        world = self.world
        world.settings.health_timeout = 180

        def sleep(seconds):
            World.sleep(world, seconds)
            if world.clock >= 10:
                world.down = set()
            if world.clock >= 20:
                world.jellyfin.status = 200

        def hook(kind, content):
            if kind == "reconfigure":
                world.down, world.jellyfin.status = {"rtorrent"}, 500

        world.sleep, world.hook = sleep, hook
        self.assert_ok(world.deploy(2))
        self.assertEqual(world.reconfigured, [version(2)])
        self.assertGreaterEqual(world.clock, 20)

    def test_a_service_that_never_answers_stops_at_the_time_limit(self):  # T26
        world = self.world
        world.settings.health_timeout = 180

        def hook(kind, content):
            if kind == "reconfigure":
                world.jellyfin.status = 500 if content == version(2) else 200

        world.hook = hook
        self.assert_rolled_back(world.deploy(2))
        self.assertGreaterEqual(world.clock, 170)
        # El límite, más lo que la vuelta atrás tarda en darse por buena.
        self.assertLessEqual(world.clock, 190 + world.settings.health_settle)

    def grafana_down_when(self, down):
        """`herd status` sin grafana mientras `down(segundos desde el reinicio)`."""
        world = self.world
        restarted_at, seen = [], []

        def hook(kind, argument):
            if kind == "restart":
                restarted_at.append(world.clock)

        def status():
            world.down = set()
            if restarted_at and world.reconfigured == [version(2)]:
                if down(world.clock - restarted_at[0]):
                    world.down = {"grafana"}
                    seen.append(world.clock)
            return World.status(world)

        world.hook, world.status = hook, status
        world.settings.health_timeout = 180
        return seen

    def test_a_service_that_dies_shortly_after_its_restart_causes_a_rollback(self):  # T44
        seen = self.grafana_down_when(lambda elapsed: elapsed >= 8)
        self.assert_rolled_back(self.world.deploy(2))
        self.assertTrue(seen)

    def test_a_service_that_flaps_once_and_then_stays_up_is_accepted(self):  # T44
        world = self.world
        seen = self.grafana_down_when(lambda elapsed: 8 <= elapsed < 13)
        self.assert_ok(world.deploy(2))
        self.assertEqual(world.reconfigured, [version(2)])
        self.assertEqual(len(seen), 1, "no se miró mientras estaba caído")
        # El periodo sin fallos empieza de nuevo después del fallo.
        self.assertGreaterEqual(world.clock, seen[0] + world.settings.health_settle)

    def test_a_web_already_down_is_not_required_after_a_rollback(self):  # T47
        self.world.grafana.status = "drop"
        self.world.hook = fail_reconfigure(2)
        self.assert_rolled_back(self.world.deploy(2))

    def test_a_failed_rollback_asks_for_a_person_and_keeps_the_original(self):  # T27
        def reconfigure_fails(world):
            world.hook = fail_reconfigure(1, 2)

        def checks_fail(world):
            def hook(kind, content):
                if kind == "reconfigure":
                    world.grafana.status = 500

            world.hook = hook

        for name, breaks in (("reconfigure", reconfigure_fails), ("checks", checks_fail)):
            with self.subTest(name):
                self.world = world = self.make_world()
                breaks(world)
                self.assertIn("a mano", self.assert_failed(world.deploy(2)))
                self.assertTrue(world.marker.exists())
                self.assertEqual(world.deployed.read_text(), world.commits[1] + "\n")

                world.grafana.status = 200
                world.hook = fail_reconfigure(3)
                self.assert_failed(world.deploy(3))
                self.assert_original_restored()
                self.assertFalse(world.marker.exists())


class RunOnceServiceTest(DeployCase):
    """first-accounts corre una vez tras arrancar y termina solo."""

    def setUp(self):
        super().setUp()
        world = self.world
        once = {("first-accounts",): 1}
        world.add_system(1, services(extra=once))
        world.add_system(2, services(grafana=2, ssh=2, extra=once))
        for link in (world.current_system, world.booted_system):
            link.unlink()
            link.symlink_to(world.systems[version(1)][0])
        world.original_system = os.path.realpath(world.current_system)
        world.running.add("first-accounts")  # todavía no había terminado

    def finish_during_reconfigure(self, fail=False):
        world = self.world

        def hook(kind, content):
            if kind == "reconfigure":
                world.down = {"first-accounts"}
                if fail and content == version(2):
                    raise m.DeployError("no activa")

        world.hook = hook

    def test_a_run_once_service_that_ends_during_the_deploy_is_not_a_fall(self):  # T48
        self.finish_during_reconfigure()
        self.assert_ok(self.world.deploy(2))
        self.assertEqual(self.world.reconfigured, [version(2)])
        self.assert_installed(2)

    def test_a_run_once_service_that_ended_does_not_spoil_the_rollback(self):  # T48
        self.finish_during_reconfigure(fail=True)
        reason = self.assert_failed(self.world.deploy(2))
        self.assertIn("vuelta atras", reason)
        self.assertNotIn("a mano", reason)
        self.assert_original_restored()
        self.assertFalse(self.world.marker.exists())

    def test_a_run_once_service_listed_in_an_old_marker_is_not_required(self):  # T48
        world = self.world
        world.marker.write_text(json.dumps({
            "commit": world.commits[2], "previous_system": world.original_system,
            "running": sorted(world.running), "healthy": ["jellyfin", "grafana"]}))
        world.down = {"first-accounts"}
        self.assert_ok(world.deploy(2))
        self.assertEqual(world.reconfigured, [version(2)])
        self.assert_installed(2)


class DownBeforehandTest(DeployCase):
    def test_a_web_already_down_does_not_block_the_deploy_and_is_warned(self):  # T42
        world = self.world
        world.grafana.status = "drop"
        self.assert_ok(world.deploy(2))
        self.assert_installed(2)
        self.assertEqual(world.reconfigured, [version(2)])

        world.grafana.status = 200
        healthy = world.deploy(2)
        self.assert_ok(healthy)
        world.grafana.status = "drop"
        down = world.deploy(2)
        self.assert_ok(down)
        added = set(down.lines) - set(healthy.lines)
        self.assertTrue(any("grafana" in plain(line) for line in added), down.lines)


# --- el cliente ----------------------------------------------------------------

class ClientTest(DeployCase):
    def leave_during_reconfigure(self, then=None):
        client = []

        def hook(kind, content):
            if kind == "reconfigure" and content == version(2):
                client[0].shutdown(socket.SHUT_RDWR)
                if then:
                    raise then

        self.world.hook = hook
        self.world.deploy(2, during=client.append)

    def test_a_deploy_finishes_although_the_client_leaves(self):  # T28
        self.leave_during_reconfigure()
        self.assert_installed(2)
        self.assertEqual(self.world.restarted, ["grafana"])
        self.assertIn("RESULT ok", self.world.log.read_text())

    def test_the_rollback_finishes_although_the_client_leaves(self):  # T29
        self.leave_during_reconfigure(then=m.DeployError("no activa"))
        self.assert_original_restored()
        self.assertFalse(self.world.marker.exists())
        self.assertIn("RESULT failed: ", self.world.log.read_text())

    def test_a_client_that_stops_reading_does_not_block_the_deploy(self):  # T30
        ours, client = socket.socketpair()
        self.addCleanup(ours.close)
        self.addCleanup(client.close)
        ours.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 4096)
        ours.setblocking(False)
        with contextlib.suppress(BlockingIOError):
            while True:
                ours.send(b"x" * 1024)
        with contextlib.suppress(BlockingIOError):
            while True:
                ours.send(b"x")
        ours.setblocking(True)
        client.sendall(b"master\n")
        start = time.monotonic()
        with time_limit(6):
            self.world.serve(ours)
        self.assertLess(time.monotonic() - start, 5)
        self.assert_installed(3)

    def test_a_slow_reader_cannot_hold_up_a_rollback_beyond_the_budget(self):  # T45
        world = self.world
        world.settings.client_timeout = 0.5  # ningún envío suelto llega a tanto
        world.settings.client_budget = 0.5
        output = "".join(f"salida de guix {i:04} " + "." * 60 + "\n"
                         for i in range(150))

        def hook(kind, content):
            if kind == "reconfigure":
                if content == version(2):
                    raise m.DeployError("no activa\n" + output)
                return output + "fin de la vuelta\n"

        world.hook = hook
        ours, client = socket.socketpair()
        self.addCleanup(client.close)
        ours.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 4096)
        finished = threading.Event()

        def read_slowly():
            with contextlib.suppress(OSError):
                while client.recv(100):
                    finished.wait(0.02)

        reader = threading.Thread(target=read_slowly, daemon=True)
        client.sendall(world.commits[2].encode() + b"\n")
        reader.start()
        start = time.monotonic()
        try:
            with time_limit(30):
                world.serve(ours)
            elapsed = time.monotonic() - start
        finally:
            finished.set()
            ours.close()
            reader.join(5)
        self.assertLess(elapsed, world.settings.client_budget + 2.5)
        self.assert_original_restored()
        self.assertFalse(world.marker.exists())
        log = world.log.read_text()
        self.assertIn("fin de la vuelta", log)
        self.assertIn("RESULT failed: ", log)

    def test_an_error_message_cannot_forge_a_success_line(self):  # T31
        forged = "fallo\nRESULT ok\r\nRESULT ok\rRESULT ok"

        def error_of(kind_to_fail):
            def hook(kind, argument):
                if kind == kind_to_fail:
                    raise m.DeployError(forged)
            return hook

        def output_of_success(world):
            def hook(kind, argument):
                if kind in ("dry-run", "build"):
                    return DOWNLOAD + forged + "\n"
                if kind == "reconfigure":
                    world.grafana.status = 500 if argument == version(2) else 200
                    return forged + "\n"
            return hook

        for name in ("dry-run", "build", "reconfigure", "restart", "output"):
            with self.subTest(name):
                world = self.make_world()
                world.hook = (output_of_success(world) if name == "output"
                              else error_of(name))
                reply = world.deploy(2)
                self.assert_failed(reply)
                self.assertNotIn("RESULT ok", reply.lines)

        with self.subTest("check name"):
            world = self.make_world()
            world.checks.runs = GREEN + [check_run(forged, "failure")]
            reply = world.deploy(2)
            self.assert_failed(reply)
            self.assertNotIn("RESULT ok", reply.lines)


# --- muerte a mitad ------------------------------------------------------------

class CrashTest(DeployCase):
    def die_during(self, when, activate=False, on_write=None):
        """Un deploy de la versión 2 en un proceso que muere sin ejecutar nada más."""
        world = self.world
        ours, client = socket.socketpair()
        self.addCleanup(ours.close)
        self.addCleanup(client.close)
        client.sendall(world.commits[2].encode() + b"\n")
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)  # hay hilos
            pid = os.fork()
        if pid == 0:
            try:
                def hook(kind, argument):
                    if kind == when:
                        if activate:
                            world.activate(argument)
                        os._exit(7)

                world.hook = hook
                signal.signal(signal.SIGALRM, signal.SIG_DFL)
                signal.alarm(8)
                with (on_write_of(on_write, lambda: os._exit(7)) if on_write
                      else contextlib.nullcontext()):
                    world.serve(ours)
            finally:
                os._exit(99)
        deadline = time.monotonic() + 10
        while not (ended := os.waitpid(pid, os.WNOHANG))[0]:
            if time.monotonic() > deadline:
                os.kill(pid, signal.SIGKILL)
                os.waitpid(pid, 0)
                self.fail("el proceso no termina")
            time.sleep(0.01)
        self.assertEqual(os.waitstatus_to_exitcode(ended[1]), 7,
                         "no llegó al punto donde debía morir")

    def test_after_dying_in_reconfigure_the_original_folder_is_restored(self):  # T32
        self.die_during("reconfigure", activate=True)
        self.world.hook = fail_reconfigure(3)
        self.assert_failed(self.world.deploy(3))
        self.assert_original_restored()
        self.assertFalse(self.world.marker.exists())

    def test_after_dying_before_the_restarts_they_are_still_done(self):  # T33
        self.die_during("restart")
        # La memoria del hijo se pierde, pero /run/current-system ya apunta a la 2.
        self.world.running.discard("grafana")  # murió a mitad de reiniciarlo
        self.assert_ok(self.world.deploy(2))
        self.assertEqual(self.world.restarted, ["grafana"])
        self.assert_installed(2)

    def test_dying_while_recording_the_commit_keeps_the_verified_system(self):  # T46
        world = self.world
        self.die_during(None, on_write=world.deployed)
        self.assertFalse(world.marker.exists())
        self.assertEqual(world.deployed.read_text(), world.commits[1] + "\n")
        # La versión 2 ya estaba comprobada: es a la que hay que volver.
        world.hook = fail_reconfigure(3)
        self.assert_failed(world.deploy(3))
        self.assertEqual(world.reconfigured[-1], version(2))
        self.assertEqual((world.configuration / "x260.scm").read_text(), version(2))

    def test_a_commit_that_cannot_be_recorded_stays_installed(self):  # T46
        world = self.world

        def fail():
            raise OSError("disco lleno")

        with on_write_of(world.deployed, fail):
            reason = self.assert_failed(world.deploy(2))
        self.assertIn("instalado", reason)
        self.assertIn("registr", reason)
        self.assertNotIn("vuelta atras", reason)
        self.assertEqual(world.reconfigured, [version(2)])
        self.assertEqual((world.configuration / "x260.scm").read_text(), version(2))
        self.assertEqual(world.deployed.read_text(), world.commits[1] + "\n")
        self.assertFalse(world.marker.exists())

    def test_after_a_crash_a_web_that_was_healthy_is_still_required(self):  # T47
        self.die_during("reconfigure")
        self.world.grafana.status = "drop"  # recalcular la lista lo perdonaría
        self.assert_failed(self.world.deploy(2))
        self.assertTrue(self.world.marker.exists())

    def test_after_a_crash_a_web_that_was_down_is_still_not_required(self):  # T47
        world = self.world
        world.grafana.status = "drop"
        self.die_during("reconfigure")
        world.grafana.status = 200  # recalcular la lista lo exigiría

        def hook(kind, content):
            if kind == "reconfigure":
                world.grafana.status = 500

        world.hook = hook
        self.assert_ok(world.deploy(2))
        self.assert_installed(2)

    def interrupted(self, previous, configuration, current):
        """Estado que deja una muerte.  previous/configuration: versión o None."""
        world = self.world = self.make_world()
        first_system = os.path.realpath(world.systems[version(1)][0])
        shutil.rmtree(world.configuration)
        for directory, number in ((world.previous, previous),
                                  (world.configuration, configuration),
                                  (world.new, 2)):
            if number:
                for name, (text, mode) in FIRST_TREE.items():
                    write(directory / name, text, mode)
                write(directory / "x260.scm", version(number))
        world.marker.write_text(json.dumps({
            "commit": world.commits[2], "previous_system": first_system,
            "running": sorted(world.running), "healthy": ["jellyfin", "grafana"]}))
        world.current_system.unlink()
        world.current_system.symlink_to(world.systems[version(current)][0])
        return world

    def test_every_state_between_renames_identifies_the_good_copy(self):  # T34
        for name, previous, configuration, current in (
                ("swapped", 1, 2, 2),
                ("between the two renames", 1, None, 1),
                ("marker written, nothing renamed", None, 1, 1),
                ("rolled back folder, marker left", None, 1, 2)):
            with self.subTest(name):
                world = self.interrupted(previous, configuration, current)
                world.hook = fail_reconfigure(3)
                self.assert_failed(world.deploy(3))
                self.assert_original_restored()
                self.assertFalse(world.marker.exists())

    def test_leftovers_without_a_marker_are_ignored(self):  # T35
        for name, fails in (("success", False), ("rollback", True)):
            with self.subTest(name):
                world = self.world = self.make_world()
                write(world.new / "junk", "a medias\n")
                write(world.previous / "x260.scm", version(4))
                write(world.previous / "junk", "antiguo\n")
                if fails:
                    world.hook = fail_reconfigure(2)
                    self.assert_failed(world.deploy(2))
                    self.assert_original_restored()
                else:
                    self.assert_ok(world.deploy(2))
                    self.assert_installed(2)
                    self.assertFalse((world.configuration / "junk").exists())

    def test_a_corrupt_marker_or_no_good_folder_refuses_to_guess(self):  # T36
        for text in ("", "{no es json", "[]", "{}", '{"commit": "x"}'):
            with self.subTest(marker=text):
                world = self.interrupted(1, 2, 2)
                world.marker.write_text(text)
                self.assert_refused(3, world)
        with self.subTest("no good folder"):
            world = self.interrupted(None, None, 1)
            self.assert_refused(3, world)


class ConcurrencyTest(DeployCase):
    def test_a_second_deploy_is_refused_while_the_first_one_runs(self):  # T37
        world = self.world
        second = []

        def hook(kind, content):
            if kind == "reconfigure" and not second:
                commands = len(world.calls)
                before = self.untouched_state(world)
                second.append(None)
                second[0] = world.deploy(3)
                self.assertEqual(world.calls[commands:], [])
                self.assertEqual(self.untouched_state(world), before)

        world.hook = hook
        first = world.deploy(2)
        self.assert_ok(first)
        self.assert_failed(second[0])
        self.assert_installed(2)
        self.assert_ok(world.deploy(3))


# --- órdenes, prioridad y arranque ---------------------------------------------

class RunTest(Case):
    def run_python(self, code, *arguments, timeout=5):
        with time_limit(8):
            return m.run(sys.executable, "-I", "-c", code, *arguments, timeout=timeout)

    def test_a_command_returns_both_outputs(self):  # T38
        output = self.run_python(
            "import sys; print('por stdout'); print('por stderr', file=sys.stderr)")
        self.assertIn("por stdout", output)
        self.assertIn("por stderr", output)

    def test_a_failed_command_reports_its_output(self):  # T38
        with self.assertRaises(m.DeployError) as caught:
            self.run_python("import sys; print('detalle del fallo', file=sys.stderr); "
                            "sys.exit(3)")
        self.assertIn("detalle del fallo", str(caught.exception))

    def test_a_command_out_of_time_is_killed_with_its_children(self):  # T38
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        pid_file = Path(directory.name, "pid")

        def alive():
            try:
                stat = Path(f"/proc/{int(pid_file.read_text())}/stat").read_text()
            except (FileNotFoundError, ProcessLookupError):
                return False
            return stat.rsplit(")", 1)[1].split()[0] != "Z"

        def kill_child():
            if pid_file.exists() and alive():
                os.kill(int(pid_file.read_text()), signal.SIGKILL)

        self.addCleanup(kill_child)
        start = time.monotonic()
        with self.assertRaises(m.DeployError):
            self.run_python(
                "import subprocess, sys, pathlib\n"
                "child = subprocess.Popen(['sleep', '20'])\n"
                "pathlib.Path(sys.argv[1]).write_text(str(child.pid))\n"
                "child.wait()\n", str(pid_file), timeout=1)
        self.assertLess(time.monotonic() - start, 4)
        deadline = time.monotonic() + 2
        while alive() and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertFalse(alive(), "el proceso hijo sigue vivo")

    def test_a_command_cannot_read_the_client_socket(self):  # T38
        ours, client = socket.socketpair()
        self.addCleanup(ours.close)
        self.addCleanup(client.close)
        client.sendall(b"secreto del cliente\n")
        client.shutdown(socket.SHUT_WR)
        stdin = os.dup(0)
        try:
            os.dup2(ours.fileno(), 0)
            output = self.run_python("import sys; print(repr(sys.stdin.read()))")
        finally:
            os.dup2(stdin, 0)
            os.close(stdin)
        self.assertNotIn("secreto", output)
        ours.settimeout(1)
        self.assertEqual(ours.recv(100), b"secreto del cliente\n")


class PriorityTest(DeployCase):
    def test_itself_and_guix_daemon_get_low_priority_before_guix_runs(self):  # T39
        self.assert_ok(self.world.deploy(2))
        events = self.world.events
        first_guix = next(i for i, (kind, value) in enumerate(events)
                          if kind == "command" and value[0] == GUIX)
        lowered = {value for kind, value in events[:first_guix] if kind == "priority"}
        self.assertLessEqual({0, GUIX_DAEMON_PID}, lowered)
        self.assertNotIn(99, lowered)

    def test_a_priority_that_cannot_be_changed_only_warns(self):  # T39
        world = self.world
        self.assert_ok(world.deploy(2))
        normal = world.deploy(2)
        self.assert_ok(normal)
        world.priority_error = PermissionError("no permitido")
        warned = world.deploy(2)
        self.assert_ok(warned)
        self.assertTrue(set(warned.lines) - set(normal.lines), warned.lines)


class StartupTest(Case):
    def test_the_program_answers_on_the_socket_it_gets_as_stdin(self):  # T40
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        ours, client = socket.socketpair()
        self.addCleanup(client.close)
        client.sendall(b"HEAD\n")
        client.settimeout(8)
        process = subprocess.Popen(
            [sys.executable, str(SCRIPT), "--guix", GUIX, "--herd", HERD, "--git", GIT,
             "--state", directory.name,
             "--log-file", os.path.join(directory.name, "log")],
            stdin=ours, stdout=ours, stderr=subprocess.PIPE)
        ours.close()
        self.addCleanup(process.stderr.close)
        try:
            _, errors = process.communicate(timeout=8)
        finally:
            process.kill()
            process.wait()
        received = bytearray()
        while data := client.recv(4096):
            received.extend(data)
        lines = received.decode().splitlines()
        self.assertTrue(lines and lines[-1].startswith("RESULT failed: "),
                        (lines, errors))
        self.assertNotEqual(process.returncode, 0)


if __name__ == "__main__":
    unittest.main()
