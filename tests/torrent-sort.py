"""Prueba con rtorrent de verdad que cada torrent terminado va a la carpeta de su etiqueta.

    torrent-sort.py RTORRENT RTORRENT.RC

Usa la configuración real del X260 en una carpeta temporal.
"""
import hashlib
import os
import re
import signal
import socket
import subprocess
import sys
import tempfile
import time

RTORRENT, CONFIG = sys.argv[1:]
PIECE = 1 << 15


def bencode(value):
    if isinstance(value, int):
        return b"i%de" % value
    if isinstance(value, str):
        value = value.encode()
    if isinstance(value, bytes):
        return b"%d:%s" % (len(value), value)
    return b"d" + b"".join(bencode(k) + bencode(value[k]) for k in sorted(value)) + b"e"


class Rtorrent:
    def __init__(self, base):
        Rtorrent.count = getattr(Rtorrent, "count", 0) + 1
        port = 50000 + os.getpid() % 5000 * 2 + Rtorrent.count
        self.base, self.root = base, base + "/torrents"
        self.socket = base + "/run/rpc.sock"
        for name in ("torrents/downloading", "torrents/completed", "state", "run"):
            os.makedirs(f"{base}/{name}")
        with open(CONFIG) as f:
            text = f.read()
        for old, new in (("/srv/pool/torrents", self.root), ("/var/lib/rtorrent", base + "/state"),
                         ("/var/run/rtorrent", base + "/run")):
            assert old in text, old
            text = text.replace(old, new)
        text = re.sub(r"(listen.port.range.set = ).*", rf"\g<1>{port}-{port}", text)
        # Cada segundo en vez de cada 30.
        text, changed = re.subn(r"(schedule = \w+), 30, 30,", r"\1, 1, 1,", text)
        assert changed == 1
        with open(base + "/rc", "w") as f:
            f.write(text)
        self.output = open(base + "/output", "w+")
        self.process = subprocess.Popen(
            [RTORRENT, "-n", "-o", f"import={base}/rc"], stdin=subprocess.DEVNULL,
            stdout=self.output, stderr=subprocess.STDOUT)
        self.wait(self.answers, "que arranque")

    def answers(self):
        try:
            return self.call("system.pid")
        except OSError:
            return False

    def wait(self, condition, what, seconds=15):
        end = time.monotonic() + seconds
        while not condition():
            if self.process.poll() is not None or time.monotonic() > end:
                self.output.seek(0)
                sys.exit(f"MAL: esperaba {what}\n{self.output.read()[-1500:]}")
            time.sleep(0.1)

    def call(self, method, *params):
        body = ("<?xml version='1.0'?><methodCall><methodName>" + method + "</methodName><params>"
                + "".join(f"<param><value><string>{p}</string></value></param>" for p in params)
                + "</params></methodCall>")
        head = f"CONTENT_LENGTH\0{len(body)}\0SCGI\x001\0"
        with socket.socket(socket.AF_UNIX) as s:
            s.settimeout(10)
            s.connect(self.socket)
            s.sendall(f"{len(head)}:{head},{body}".encode())
            answer = b"".join(iter(lambda: s.recv(65536), b"")).decode()
        assert "<fault>" not in answer, answer
        return re.search(r"<(?:string|i8|i4)>([^<]*)</|<string/>", answer).group(1) or ""

    def add(self, name, tag="", folder="downloading", complete=True):
        """Añade un torrent de un archivo; con `complete`, ya descargado."""
        data = name.encode() * 5000
        folder = f"{self.root}/{folder}"
        os.makedirs(folder, exist_ok=True)
        if complete:
            with open(f"{folder}/{name}", "wb") as f:
                f.write(data)
        info = {"length": len(data), "name": name, "piece length": PIECE, "pieces": b"".join(
            hashlib.sha1(data[i:i + PIECE]).digest() for i in range(0, len(data), PIECE))}
        path = f"{self.base}/{name}.torrent"
        with open(path, "wb") as f:
            f.write(bencode({"info": info}))
        self.call("load.start", "", path, f'd.directory.set="{folder}"', f"d.custom1.set={tag}")
        key = hashlib.sha1(bencode(info)).hexdigest().upper()
        self.wait(lambda: key in self.hashes(), f"{name} cargado")
        self.wait(lambda: self.call("d.hashing", key) == "0"
                  and (not complete or self.call("d.complete", key) == "1"), f"{name} comprobado")
        return key

    def hashes(self):
        return os.listdir(self.base + "/state") and " ".join(os.listdir(self.base + "/state"))

    def expect(self, key, name, folder, state="1"):
        def ready():
            return (os.path.exists(f"{self.root}/{folder}/{name}")
                    and self.call("d.directory", key) == f"{self.root}/{folder}"
                    and self.call("d.state", key) == state)
        self.wait(ready, f"{name} en {folder} con estado {state}")
        time.sleep(2.5)  # y que no se mueva más
        assert ready(), f"{name} no se quedó en {folder}"
        assert self.call("d.complete", key) == "1"
        assert self.call("d.message", key) == ""

    def stop(self):
        self.process.send_signal(signal.SIGINT)
        try:
            self.process.wait(10)
        except subprocess.TimeoutExpired:
            self.process.kill()


def download(r, seeder):
    seeder.add("descarga", folder="mio")
    key = r.add("descarga", "tv", complete=False)
    port = seeder.call("network.listen.port")
    assert r.call("d.complete", key) == "0"
    r.call("add_peer", key, "127.0.0.1:" + port)
    r.wait(lambda: r.call("d.complete", key) == "1", "que se descargue", 30)
    r.expect(key, "descarga", "completed/tv")
    with open(f"{r.root}/completed/tv/descarga", "rb") as f:
        assert f.read() == b"descarga" * 5000
    print("bien: una descarga real termina en su carpeta")


def main(r):
    a = r.add("con-etiqueta", "tv")
    r.expect(a, "con-etiqueta", "completed/tv")
    b = r.add("sin-etiqueta")
    r.expect(b, "sin-etiqueta", "completed/otros")
    print("bien: al terminar va a su carpeta")

    r.call("d.custom1.set", b, "movies")
    r.expect(b, "sin-etiqueta", "completed/movies")
    r.call("d.custom1.set", b, "Ciencia%20ficci%C3%B3n,vista")
    r.expect(b, "sin-etiqueta", "completed/Ciencia ficción")
    print("bien: al cambiar la etiqueta se mueve")

    r.call("d.custom1.set", b, "")
    r.expect(b, "sin-etiqueta", "completed/Ciencia ficción")
    print("bien: al quitar la etiqueta se queda donde está")

    r.call("d.stop", a)
    r.call("d.close", a)
    r.call("d.custom1.set", a, "anime")
    r.expect(a, "con-etiqueta", "completed/anime", state="0")
    print("bien: un torrent parado se mueve y sigue parado")

    with open(f"{r.root}/completed/tv/con-etiqueta", "w") as f:
        f.write("otro")
    r.call("d.custom1.set", a, "tv")
    r.expect(a, "con-etiqueta", "completed/anime", state="0")
    with open(f"{r.root}/completed/tv/con-etiqueta") as f:
        assert f.read() == "otro"
    print("bien: no sobrescribe")

    c = r.add("carpeta-propia", "tv", folder="mio")
    r.expect(c, "carpeta-propia", "mio")
    print("bien: fuera de downloading y completed no se toca")

    d = r.add("a-medias", "tv", complete=False)
    r.call("d.custom1.set", d, "movies")
    time.sleep(3)
    assert r.call("d.directory", d) == r.root + "/downloading"
    print("bien: a medio descargar no se mueve")


with tempfile.TemporaryDirectory(prefix="ts-") as base:
    r, seeder = Rtorrent(base + "/a"), Rtorrent(base + "/b")
    try:
        main(r)
        download(r, seeder)
    finally:
        r.stop()
        seeder.stop()
print("todo bien")
