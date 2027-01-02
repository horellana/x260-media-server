"""Pruebas de caja negra de `jellyfin-subtitles` con Stremio, OpenSubtitles, Jellyfin y
alineador simulados.  Los servidores son HTTP de verdad en 127.0.0.1, y el programa, un proceso.

    SUBTITLES_BIN=subtitles/target/.../jellyfin-subtitles            (--features test-hooks)
    SUBTITLES_RELEASE_BIN=subtitles/target/release/jellyfin-subtitles (sin la feature)
    python3 -m unittest -v test_jellyfin_subtitles

Toda la suite se aísla en un espacio de nombres de usuario y de red (solo loopback):
nunca puede llegar a los servicios reales.  Hacen falta Linux con espacios de nombres sin
privilegios (en Ubuntu, kernel.apparmor_restrict_unprivileged_userns=0) y Python 3.12;
la prueba del binario de producción necesita además `openssl` y `mount` en PATH.

LÍNEA DE ÓRDENES QUE SE PRUEBA (igual en los dos binarios; las pruebas pasan siempre
todas las opciones)

  jellyfin-subtitles run --jellyfin-url URL --state-dir DIR --opensubtitles-file F
        --account-file F --media-root DIR [--media-root DIR]... --ffmpeg RUTA
  jellyfin-subtitles register --jellyfin-url URL --account-file F --admin-key-file F
        --admin-user NOMBRE        (lee de la entrada una línea: la contraseña)
  jellyfin-subtitles clean --jellyfin-url URL --admin-key-file F

  --opensubtitles-file  JSON {"username", "password", "api_key"}; ausente o vacío: no hay
                        cuenta de OpenSubtitles.com (T75)
  --account-file        JSON {"username", "password"} de la cuenta no administradora;
                        lo escribe `register` y lo lee `run`
  --admin-key-file      la clave de API en una línea; la escribe `register`
  --state-dir           carpeta propia de `run`.  El estado es DIR/state.json, un objeto
                        con un entero "version".  Lo demás que guarde, como quiera.

Termina con 0 si todo fue bien y con otro código (sin pánico) si faltan credenciales o
las rechazan.  Los avisos van a la salida o a la de errores.

GANCHOS DE PRUEBA: SOLO con `--features test-hooks`.  Sin la feature, estas variables de
entorno se ignoran.

  SUBTITLES_TEST_API_URL       sustituye a https://api.opensubtitles.com/api/v1 (puede
                               ser http; no se compara con los dominios permitidos)
  SUBTITLES_TEST_STREMIO_URL   sustituye a https://opensubtitles-v3.strem.io (sin barra
                               final; se le añade /subtitles/...).  Puede ser http; no se
                               compara con los dominios permitidos
  SUBTITLES_TEST_ALLOWED_HOSTS lista separada por comas que sustituye a los dominios
                               permitidos de TODAS las fuentes (opensubtitles.com en una y
                               strem.io en otra).  Nombre exacto o subdominio; se aplica
                               a `base_url` de /login y a los enlaces de descarga
  SUBTITLES_TEST_ALLOW_HTTP    "1": admite enlaces de descarga http
  SUBTITLES_TEST_CLOCK         archivo con la hora (segundos Unix, decimal).  TODA fecha
                               actual se lee de él; una espera de S segundos no duerme:
                               reescribe el archivo (temporal y renombrado) con hora+S
  SUBTITLES_TEST_ALIGNER       ejecutable que `run` lanza en vez de su propio `align`:
                               ALIGNER --ffmpeg RUTA VIDEO ENTRADA.srt SALIDA.srt,
                               como hijo directo
  SUBTITLES_TEST_TIMEOUT_MS    tiempo máximo por operación de red
  SUBTITLES_TEST_DEADLINE_MS   tiempo máximo por petición completa (reloj real)
  SUBTITLES_TEST_MAX_RESPONSE_BYTES  tamaño máximo de una respuesta
  SUBTITLES_TEST_PASS_TIMEOUT_MS  (T74) límite de toda la pasada de `run`, en tiempo real
                               (sin el gancho, 8 h).  Vencido, `run` termina solo, con
                               error y sin dejar vivos el alineador ni sus hijos

`base_url` llega como "equipo[:puerto]": el esquema y la ruta son los de la URL de la API.
Las redirecciones de una descarga se rechazan.

FUENTES (S6 y S7, T75-T94).  En orden: el addon de Stremio "OpenSubtitles v3", sin cuenta
(GET /subtitles/movie/{imdb}.json y /subtitles/series/{imdb de la serie}:{temporada}:
{número}.json, que responde {"subtitles": [{"id", "url", "lang", "releaseGroup",
"releaseFormat", "movieReleaseName", "season", "episode", ...}]}; la url se baja tal
cual), y OpenSubtitles.com, solo si hay cuenta.  Sus nombres estables son "stremio" y
"opensubtitles".  El Stremio simulado responde con la lista vacía a lo que no se le haya
dado, y los vídeos sin id de IMDb no se le preguntan.

Lo común a las fuentes está en VariasFuentes y recorre Base.sources.  Para probar otra:
un simulado como FakeStremio (con la interfaz de SourceFake), añadirlo a esa lista y sus
pocas pruebas propias.

EXIGENCIA AL BINARIO DE PRODUCCIÓN para poder probarlo sin ganchos: usa el almacén de
certificados del sistema y respeta SSL_CERT_FILE (no raíces compiladas dentro), y
resuelve nombres con el sistema (/etc/hosts).

CONTENIDO RECIÉN DESCARGADO (T61-T68).  Sin opciones ni ganchos nuevos.
  - La antigüedad sale del DateCreated del elemento (reciente: menos de 72 h) comparado
    con la hora actual, es decir, con SUBTITLES_TEST_CLOCK.  Ausente o ilegible: antiguo.
  - "Todavía cambiando": fecha de modificación (mtime) del archivo a menos de 2 min de esa
    misma hora inyectada, no del reloj del sistema.  Por eso los vídeos de las pruebas
    llevan una mtime fija y vieja (OLD_MTIME).
  - Cada `run` cierra su sesión con POST /Sessions/Logout.
  - (T69) Además, lo que el programa ve por primera vez es reciente 72 h, según esa hora,
    salvo en la primera pasada de todas.  Lo recuerda en --state-dir; las pruebas no miran
    cómo.  (T70) La mtime solo aplaza si está a menos de 2 min, antes o después.

LO QUE SUPONEN LOS SERVIDORES SIMULADOS
Jellyfin 12.4 (comprobado en su código): cabecera `Authorization: MediaBrowser ...`
con Token="..." (las cabeceras X-Emby-* están desactivadas); al iniciar sesión, también
Client, Device, DeviceId y Version.  /Items solo da Path, MediaStreams y ProviderIds si
se piden en `fields`.  La subida guarda "Vídeo.<language>[.forced][.sdh][.N].srt", y de
ese nombre salen Language ("spa") y Title ("posible desfase" o "posible desfase.0").
Borrar exige administrador o clave de API.  DateCreated solo va si se pide en `fields`,
como "2027-01-01T11:00:00.0000000Z" (la fracción, sin ceros finales si no es cero).
POST /Sessions/Logout anula el token.  De OpenSubtitles (de memoria): /login da en
user.allowed_downloads el total diario, y /download, "remaining" y "requests".
OpenSubtitles (la documentación oficial no se pudo leer sin JavaScript): toda petición a
la API lleva Api-Key y un User-Agent propio; la búsqueda con parámetros sin ordenar o con
mayúsculas responde 301; /download exige el token; `base_url` es un nombre sin esquema;
sin cuota responde 406.
"""
import base64
import contextlib
import fcntl
import itertools
import json
import os
import re
import shutil
import socket
import ssl
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, parse_qsl, unquote, urlencode, urlsplit

START = 1798804800.0                    # 2027-01-01 12:00 UTC
HOUR, DAY = 3600, 86400
OLD_MTIME = START - 30 * DAY            # anterior a la hora inyectada y a la real
MARK = "posible desfase"
API_KEY = "clave-api-SECRETA-1"
OS_PASSWORD = "contrasena-os-SECRETA-2"
ADMIN_PASSWORD = "contrasena-admin-SECRETA-3"
ACCOUNT_PASSWORD = "contrasena-cuenta-SECRETA-4"
ADMIN_KEY = "a" * 24 + "5ec12e70"

# Alineador simulado: obedece la línea "#fake:{...}" del propio subtítulo y anota sus
# llamadas en "<él mismo>.log".
ALIGNER = r'''
import json, os, signal, sys
record, args = sys.argv[0] + ".log", sys.argv[1:]
assert args[0] == "--ffmpeg" and len(args) == 5, args
_, ffmpeg, video, source, target = args
text = open(source, encoding="utf-8-sig").read()
order = {}
for line in text.splitlines():
    if line.startswith("#fake:"):
        order = json.loads(line[6:])
with open(record, "a") as f:
    f.write(json.dumps({"argv": args, "env": dict(os.environ), "video": video,
                        "size": len(text), "id": order.get("id")}) + "\n")
if os.path.exists(record + ".kill"):
    os.remove(record + ".kill")
    os.kill(os.getppid(), signal.SIGKILL)
    sys.exit(3)
if os.path.exists(record + ".hang"):         # se cuelga, con un hijo, como con ffmpeg
    import subprocess, time
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", record])
    with open(record + ".pids", "w") as f:
        f.write(f"{os.getpid()} {child.pid}")
    time.sleep(60)
if os.path.exists(record + ".exit3"):
    sys.exit(3)
if order.get("exit") or "-->" not in text:
    sys.exit(order.get("exit") or 2)
confident = order.get("confident", True)
if confident:
    text = text.replace("00:00:01,000", "00:00:08,300")
if order.get("big"):                          # como un CP1252 que crece al pasar a UTF-8
    text += "x" * (6 * 1024 * 1024)
open(target, "w", encoding="utf-8").write(text)
print(json.dumps({"confident": confident, "score": order.get("score", 0.9),
                  "agree": 1.0, "coverage": 1.0}))
'''


def write_aligner(path):
    path.write_text(f"#!{sys.executable} -I\n{ALIGNER}")
    path.chmod(0o755)
    return path


def isolate(inner_uid, inner_gid, extra=0):
    """Mete este proceso en un espacio de nombres sin más red que su loopback."""
    uid, gid = os.getuid(), os.getgid()
    os.unshare(os.CLONE_NEWUSER | os.CLONE_NEWNET | extra)
    Path("/proc/self/setgroups").write_text("deny")
    Path("/proc/self/uid_map").write_text(f"{inner_uid} {uid} 1")
    Path("/proc/self/gid_map").write_text(f"{inner_gid} {gid} 1")
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        up, loopback, running = 0x1, 0x8, 0x40                  # SIOCSIFFLAGS
        fcntl.ioctl(s, 0x8914, struct.pack("16sH22x", b"lo", up | loopback | running))


def setUpModule():
    try:
        isolate(os.getuid(), os.getgid())
    except (OSError, AttributeError) as e:
        raise RuntimeError(
            "no se pudo aislar la red de las pruebas (espacios de nombres sin "
            f"privilegios y Python 3.12): {e}") from e


def binary(variable):
    value = os.environ.get(variable)
    if not value:
        raise AssertionError(f"falta la variable {variable} con la ruta del ejecutable")
    path = Path(value).resolve()
    if not os.access(path, os.X_OK):
        raise AssertionError(f"{variable}={value} no es un ejecutable")
    return str(path)


class Sub:
    """Un subtítulo de un catálogo simulado.  `attributes` sustituye campos de la
    respuesta de la fuente en la que se ponga."""

    def __init__(self, file_id, confident=True, score=0.9, exit=0, content=None,
                 file_name=None, release="Release", big=False, text=None,
                 **attributes):
        self.file_id = file_id
        order = {"id": file_id, "confident": confident, "score": score, "exit": exit,
                 "big": big}
        self.content = content if content is not None else (
            f"1\n00:00:01,000 --> 00:00:02,000\n{text or f'Canción número {file_id}'}\n"
            f"#fake:{json.dumps(order)}\n\n").encode()
        self.file_name = file_name or f"sub-{file_id}.srt"
        self.release, self.attributes = release, attributes

    def entry(self, hash_match):
        attributes = {
            "subtitle_id": str(self.file_id), "language": "es", "download_count": 10,
            "hearing_impaired": False, "foreign_parts_only": False,
            "ai_translated": False, "machine_translated": False,
            "moviehash_match": hash_match, "release": self.release,
            "files": [{"file_id": self.file_id, "cd_number": 1,
                       "file_name": self.file_name}], **self.attributes}
        return {"id": str(self.file_id), "type": "subtitle", "attributes": attributes}


class Server(ThreadingHTTPServer):
    daemon_threads = True
    block_on_close = False

    def __init__(self, port=0, tls=None):
        super().__init__(("127.0.0.1", port), Handler)
        if tls:
            self.socket = tls.wrap_socket(self.socket, server_side=True,
                                          do_handshake_on_connect=False)
        self.calls = []                 # (método, ruta, consulta, cabeceras, cuerpo, hora)
        self.clock = time.time
        self.journal = None             # lista común: qué servidor recibió cada petición
        self.lock = threading.Lock()
        self.closing = threading.Event()
        threading.Thread(target=self.serve_forever, args=(0.01,), daemon=True).start()

    def stop(self):
        self.closing.set()
        self.shutdown()
        self.server_close()

    def handle_error(self, request, client_address):
        pass                            # el cliente puede cortar cuando quiera

    @property
    def netloc(self):
        return f"127.0.0.1:{self.server_port}"

    @property
    def url(self):
        return f"http://{self.netloc}"

    def paths(self, path):
        return [c for c in self.calls if c[1] == path]

    def route(self, handler, method, path, query, body):
        handler.reply(404)


class Handler(BaseHTTPRequestHandler):
    timeout = 10

    def log_message(self, *_):
        pass

    def reply(self, status, body=b"", headers=(), length=True):
        if isinstance(body, (dict, list)):
            body = json.dumps(body).encode()
            headers = [("Content-Type", "application/json"), *headers]
        self.send_response(status)
        for name, value in headers:
            self.send_header(name, value)
        if length:
            self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        with contextlib.suppress(OSError):
            self.wfile.write(body)

    def drip(self):
        """Respuesta que nunca termina: un byte cada poco."""
        self.send_response(200)
        self.send_header("Content-Length", "100000")
        self.end_headers()
        with contextlib.suppress(OSError):
            while not self.server.closing.wait(0.05):
                self.wfile.write(b" ")
                self.wfile.flush()
        self.close_connection = True

    def mute(self):
        self.server.closing.wait(10)
        self.close_connection = True

    def handle_any(self):
        url = urlsplit(self.path)
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        try:
            body = json.loads(raw) if raw else None
        except ValueError:
            body = raw
        query = {k: v[0] for k, v in parse_qs(url.query).items()}
        with self.server.lock:
            self.server.calls.append((self.command, url.path, query,
                                      {k.lower(): v for k, v in self.headers.items()},
                                      body, self.server.clock()))
        if self.server.journal is not None:
            self.server.journal.append(self.server)
        self.server.route(self, self.command, url.path, query, body)

    do_GET = do_POST = do_DELETE = do_CONNECT = handle_any


class FakeFiles(Server):
    """Servidor desde el que se bajan los archivos."""

    def __init__(self):
        super().__init__()
        self.files = {}
        self.mode = None                # "drip", "redirect", "nolength"
        self.faults = []                # una por petición: estado o (estado, Retry-After)
        self.location = None            # redirige cualquier petición a otro servidor
        self.fault = None               # todas las peticiones: como en `faults`
        self.bad = {}                   # id -> como en `faults`, solo para ese archivo

    def route(self, h, method, path, query, body):
        if self.faults or self.fault:
            fault = self.faults.pop(0) if self.faults else self.fault
        else:
            fault = self.bad and self.bad.get(int(path.rsplit("/", 1)[1]))
        if fault:
            if fault == "drop":
                h.close_connection = True
                return
            status, after = fault if isinstance(fault, tuple) else (fault, None)
            return h.reply(status, b"fallo",
                           [("Retry-After", str(after))] if after else ())
        if self.location:
            return h.reply(302, headers=[("Location", f"{self.location}{path}")])
        if self.mode == "drip":
            return h.drip()
        if self.mode == "redirect" and not path.startswith("/otro/"):
            return h.reply(302, headers=[("Location", f"{self.url}/otro{path}")])
        content = self.files.get(int(path.rsplit("/", 1)[1]))
        if content is None:
            return h.reply(404)
        h.reply(200, content, length=self.mode != "nolength")


class SourceFake:
    """Lo que las pruebas comunes piden a una fuente: `name` (el estable), `files` (el
    servidor de sus archivos), `offer`, `downloads`, `break_down`, `break_video`, `repair`,
    `only_video` (un vídeo que solo ella puede buscar), `key_of` y `looked_up` (por qué
    vídeos se le ha preguntado, en orden)."""

    def searches_for(self, item):
        return self.looked_up().count(self.key_of(item))

    @property
    def servers(self):
        return (self, self.files)

    def requests(self):
        return sum(len(server.calls) for server in self.servers)


# --- fuente: Stremio ---------------------------------------------------------

STREMIO_PATH = "/en/download/subencoding-stremio-utf8/src-api/file/{}"


class FakeStremio(SourceFake, Server):
    """El addon "OpenSubtitles v3" de Stremio; los archivos los sirve `files`."""

    name = "stremio"

    def __init__(self, files=None, **server):
        super().__init__(**server)
        self.files = files
        self.catalog = {}               # "movie/tt..." o "series/tt...:t:n"
        self.content = {}
        self.link = None                # función(id) -> enlace
        self.search_faults = []         # una por búsqueda
        self.broken = set()             # claves cuya búsqueda responde 500
        self.fault = None               # todas las búsquedas: estado, (429, s), "drop",
        #                                 "mute", "drip" o bytes (cuerpo de un 200)

    def add(self, key, *entries):
        """`entries`: objetos Sub, o cualquier otra cosa que irá tal cual en la lista."""
        self.catalog.setdefault(key, []).extend(entries)
        for sub in entries:
            if isinstance(sub, Sub):
                self.content[sub.file_id] = sub.content
                if self.files:
                    self.files.files[sub.file_id] = sub.content

    def offer(self, item, *subs):
        """Candidatos para una película que tiene id de IMDb."""
        self.add(f"movie/{item['ProviderIds']['Imdb']}", *subs)

    def break_down(self):
        self.fault = 503

    def repair(self):
        self.fault = None
        self.broken.clear()

    def break_video(self, item):
        self.broken.add(self.key_of(item))

    def only_video(self, test, name, **item):
        test.without_account()
        return test.film(name, **item)

    def key_of(self, item):
        return f"movie/{item['ProviderIds']['Imdb']}"

    def looked_up(self):
        return self.searches()

    def url_of(self, file_id):
        if self.link:
            return self.link(file_id)
        return self.files.url + STREMIO_PATH.format(file_id)

    def entry(self, sub, key):
        if not isinstance(sub, Sub):
            return sub
        season, episode = map(int, key.split(":")[1:]) if ":" in key else (0, 0)
        return {"id": str(sub.file_id), "url": self.url_of(sub.file_id),
                "SubEncoding": "CP1252", "lang": "spa", "m": "i", "g": "2",
                "subtitleFileName": sub.file_name, "movieReleaseName": sub.release,
                "releaseGroup": "Otro", "releaseFormat": "HDTV", "fpsMilli": 23976,
                "season": season, "episode": episode, **sub.attributes}

    def searches(self):
        return [unquote(c[1]).removeprefix("/subtitles/").removesuffix(".json")
                for c in self.calls if c[1].startswith("/subtitles/")]

    def downloads(self):
        return [int(c[1].rsplit("/", 1)[1]) for c in self.files.calls]

    def route(self, h, method, path, query, body):
        if path.startswith("/en/"):             # solo en el aislamiento con TLS
            file_id = int(path.rsplit("/", 1)[1])
            if "/redirigir/" in path:
                return h.reply(302, headers=[
                    ("Location", f"https://evil.invalid/file/{file_id}")])
            return h.reply(200, self.content[file_id])
        found = re.fullmatch(r"/subtitles/((?:movie|series)/[^/]+)\.json", unquote(path))
        if method != "GET" or not found:
            return h.reply(404)
        fault = self.search_faults.pop(0) if self.search_faults else self.fault
        if found[1] in self.broken:
            fault = 500
        if fault == "drop":
            h.close_connection = True
            return
        if fault == "mute":
            return h.mute()
        if fault == "drip":
            return h.drip()
        if isinstance(fault, bytes):
            return h.reply(200, fault)
        if fault:
            status, after = fault if isinstance(fault, tuple) else (fault, None)
            return h.reply(status, b"fallo",
                           [("Retry-After", str(after))] if after else ())
        key = found[1]
        h.reply(200, {"subtitles": [self.entry(s, key) for s in self.catalog.get(key, ())]})


# --- fuente: OpenSubtitles.com -----------------------------------------------


class FakeOpenSubtitles(SourceFake, Server):
    name = "opensubtitles"
    stremio = None                      # solo en el aislamiento con TLS: comparten el 443

    def offer(self, item, *subs):
        self.add(video_hash(item["Path"]), *subs)

    def break_down(self):
        self.search_faults = [503] * 50

    def repair(self):
        self.search_faults = []
        self.broken = set()

    def break_video(self, item):
        self.broken.add(self.key_of(item))

    def only_video(self, test, name, **item):
        return test.video(name, **item)         # sin id: las demás no pueden buscarlo

    def key_of(self, item):
        return video_hash(item["Path"])

    def looked_up(self):
        return [q["moviehash"] for q in self.searches() if "moviehash" in q]

    def __init__(self, files=None, **server):
        super().__init__(**server)
        self.files = files
        self.catalog = {}               # hash o ("id", número, temporada, episodio)
        self.password, self.base_url = OS_PASSWORD, None
        self.tokens, self.logins = set(), 0
        self.allowed = 20               # total diario de la cuenta
        self.remaining, self.reset = 20, START + 12 * HOUR
        self.search_faults = []         # una por búsqueda: estado, (429, s), "drop"
        self.broken = set()             # hashes cuya búsqueda responde 500
        self.search_mode = None         # "mute", "drip"
        self.search_gate = None         # la búsqueda espera a este Event
        self.download_faults = []       # una por /download: "drop", "expire", "echo"
        self.login_fault = None         # "echo"
        self.link = None                # función(file_id) -> enlace

    def add(self, key, *subs):
        self.catalog.setdefault(key, []).extend(subs)
        if self.files:
            for sub in subs:
                self.files.files[sub.file_id] = sub.content

    def sub(self, file_id):
        return next(s for subs in self.catalog.values() for s in subs
                    if s.file_id == file_id)

    def downloads(self):
        return [c[4]["file_id"] for c in self.paths("/api/v1/download")]

    def searches(self):
        return [c[2] for c in self.paths("/api/v1/subtitles")]

    def route(self, h, method, path, query, body):
        if self.stremio and path.startswith(("/subtitles/", "/en/")):
            return self.stremio.route(h, method, path, query, body)
        if path.startswith("/file/"):           # solo en el aislamiento con TLS
            return h.reply(200, self.sub(int(path.rsplit("/", 1)[1])).content)
        agent = h.headers.get("User-Agent", "")
        if h.headers.get("Api-Key") != API_KEY or not agent:
            return h.reply(403, {"message": "You cannot consume this service"})
        if path == "/api/v1/login" and method == "POST":
            return self.login(h, body)
        if path == "/api/v1/subtitles" and method == "GET":
            return self.search(h, query)
        if path == "/api/v1/download" and method == "POST":
            return self.download(h, body)
        h.reply(404)

    def login(self, h, body):
        if self.login_fault == "echo":
            return h.reply(500, {"message": f"error {body} {h.headers.get('Api-Key')}"})
        if body.get("password") != self.password:
            return h.reply(401, {"message": "Error, invalid username/password", "status": 401})
        self.logins += 1
        token = f"token-os-SECRETO-{self.logins}"
        self.tokens.add(token)
        answer = {"token": token, "status": 200,
                  "user": {"allowed_downloads": self.allowed, "user_id": 1,
                           "vip": False}}
        if self.base_url:
            answer["base_url"] = self.base_url
        h.reply(200, answer)

    def search(self, h, query):
        pairs = parse_qsl(urlsplit(h.path).query, keep_blank_values=True)
        canonical = sorted((k.lower(), v.lower()) for k, v in pairs)
        if canonical != pairs:
            return h.reply(301, headers=[
                ("Location", f"/api/v1/subtitles?{urlencode(canonical)}")])
        if self.search_gate:
            self.search_gate.wait(10)
        if self.search_mode == "mute":
            return h.mute()
        if self.search_mode == "drip":
            return h.drip()
        if query.get("moviehash") in self.broken:
            return h.reply(500, {"message": "fallo"})
        if self.search_faults:
            fault = self.search_faults.pop(0)
            if fault == "drop":
                h.close_connection = True
                return
            status, after = fault if isinstance(fault, tuple) else (fault, None)
            return h.reply(status, {"message": "fallo"},
                           [("Retry-After", str(after))] if after else ())
        keys = []
        if "moviehash" in query:
            keys.append(query["moviehash"])
        for name in ("imdb_id", "tmdb_id", "parent_imdb_id", "parent_tmdb_id"):
            if name in query:
                keys.append(("id", int(query[name]), int(query.get("season_number", -1)),
                             int(query.get("episode_number", -1))))
        found = {}
        for key in keys:
            for sub in self.catalog.get(key, ()):
                found.setdefault(sub.file_id, sub.entry(isinstance(key, str)))
        h.reply(200, {"total_pages": 1 if found else 0, "total_count": len(found),
                      "per_page": 50, "page": 1, "data": list(found.values())})

    def download(self, h, body):
        fault = self.download_faults.pop(0) if self.download_faults else None
        token = h.headers.get("Authorization", "").removeprefix("Bearer ")
        if fault == "expire":
            self.tokens.clear()
        if fault == "echo":
            return h.reply(500, {"message": f"error {token} {h.headers.get('Api-Key')}"})
        if token not in self.tokens:
            return h.reply(401, {"message": "invalid token"})
        if fault == "drop":
            self.remaining -= 1
            h.close_connection = True
            return
        now = self.clock()
        if now >= self.reset:
            self.remaining, self.reset = self.allowed, now + DAY
        reset = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(self.reset))
        if self.remaining <= 0:
            return h.reply(406, {"remaining": 0, "reset_time_utc": reset,
                                 "message": "You have downloaded your allowed subtitles"})
        self.remaining -= 1
        file_id = body["file_id"]
        link = self.link(file_id) if self.link else f"{self.files.url}/file/{file_id}"
        h.reply(200, {"link": link, "file_name": self.sub(file_id).file_name,
                      "requests": self.allowed - self.remaining,
                      "remaining": self.remaining, "message": "ok",
                      "reset_time": "12 hours", "reset_time_utc": reset})


def stream(kind="Subtitle", language="spa", external=True, forced=False, codec="subrip",
           title=None):
    s = {"Type": kind, "Language": language, "IsExternal": external, "IsForced": forced,
         "IsHearingImpaired": False, "Codec": codec,
         "IsTextSubtitleStream": codec == "subrip"}
    if title:
        s["Title"] = title
    return s


def marked(language="spa", title=MARK):
    return stream(language=language, title=title)


class FakeJellyfin(Server):
    def __init__(self):
        super().__init__()
        self.items = []
        self.series = {}
        self.users = {}
        self.tokens = {}                # token -> usuario; solo las sesiones abiertas
        self.issued = []                # todos los entregados
        self.keys = []                  # {"AccessToken", "AppName"}
        self.upload_mode = None         # "fail", "ignore", "echo"
        self.upload_hook = None         # ("antes" | "después", función)
        self.reject_tokens = False
        self.list_fails = False         # la lista de vídeos responde 500
        self.failing_items = set()      # ids cuya consulta responde 500
        self.failing_uploads = set()    # ids a los que subir responde 500
        self.page = 2                   # como mucho, elementos por respuesta
        self.serial = 0
        self.add_user("hector", ADMIN_PASSWORD, admin=True)
        self.add_user("subtitulos", ACCOUNT_PASSWORD, manage=True)
        self.keys.append({"AccessToken": ADMIN_KEY, "AppName": "x260-subtitles-clean"})

    def new_id(self):
        self.serial += 1
        return f"{self.serial:032x}"

    def add_user(self, name, password, admin=False, manage=False):
        user = {"Id": self.new_id(), "Name": name, "password": password, "Policy": {
            "IsAdministrator": admin, "EnableSubtitleManagement": manage,
            "EnableAllFolders": True, "IsDisabled": False,
            "AuthenticationProviderId": "Jellyfin.Providers.DefaultAuthenticationProvider",
            "PasswordResetProviderId": "Jellyfin.Providers.DefaultPasswordResetProvider"}}
        self.users[user["Id"]] = user
        return user

    def add_item(self, path, streams=(), kind="Movie", providers=None, **extra):
        item = {"Id": self.new_id(), "Name": Path(path).stem, "Type": kind,
                "Path": str(path), "ProviderIds": providers or {},
                "MediaStreams": [stream("Video", None, False, codec="h264"),
                                 stream("Audio", "eng", False, codec="aac"), *streams],
                **extra}
        self.items.append(item)
        self.reindex(item)
        return item

    @staticmethod
    def reindex(item):
        for i, s in enumerate(item["MediaStreams"]):
            s["Index"] = i

    def subtitles(self, item):
        return [s for s in item["MediaStreams"] if s["Type"] == "Subtitle"]

    def uploads(self):
        return [c for c in self.calls
                if c[0] == "POST" and re.fullmatch(r"/Videos/[\w-]+/Subtitles", c[1])]

    def dto(self, item, fields):
        hidden = {"Path", "ProviderIds", "MediaStreams", "DateCreated"} - set(fields)
        return {k: v for k, v in item.items() if k not in hidden}

    def route(self, h, method, path, query, body):
        header = h.headers.get("Authorization", "")
        auth = dict(re.findall(r'(\w+)="([^"]*)"', header)) \
            if header.startswith("MediaBrowser ") else {}
        query = {k.lower(): v for k, v in query.items()}
        path = path.replace("-", "") if "/Videos/" in path else path
        if path == "/Users/AuthenticateByName" and method == "POST":
            if not all(auth.get(k) for k in ("Client", "Device", "DeviceId", "Version")):
                return h.reply(400)
            for user in self.users.values():
                if (user["Name"], user["password"]) == (body.get("Username"), body.get("Pw")):
                    token = f"token-jf-SECRETO-{self.new_id()}"
                    self.tokens[token] = user["Id"]
                    self.issued.append(token)
                    return h.reply(200, {"AccessToken": token, "User": self.user_dto(user)})
            return h.reply(401)
        token = auth.get("Token")
        is_key = any(k["AccessToken"] == token for k in self.keys)
        user = self.users.get(self.tokens.get(token))
        if self.reject_tokens or not (is_key or user):
            return h.reply(401)
        admin = is_key or user["Policy"]["IsAdministrator"]

        if path == "/Sessions/Logout" and method == "POST":
            self.tokens.pop(token, None)
            return h.reply(204)
        if match := re.fullmatch(r"(?:/Users/(\w+))?/Items(?:/(\w+))?", path):
            return self.list_items(h, query, match[2])
        if path == "/Users/Me" and user:
            return h.reply(200, self.user_dto(user))
        if method == "POST" and (match := re.fullmatch(r"/Videos/(\w+)/Subtitles", path)):
            if not (admin or user["Policy"]["EnableSubtitleManagement"]):
                return h.reply(403)
            return self.upload(h, match[1], body)
        if not admin:
            return h.reply(403)
        if method == "DELETE" and (
                match := re.fullmatch(r"/Videos/(\w+)/Subtitles/(\d+)", path)):
            return self.delete(h, match[1], int(match[2]))
        if path == "/Users" and method == "GET":
            return h.reply(200, [self.user_dto(u) for u in self.users.values()])
        if path == "/Users/New" and method == "POST":
            if any(u["Name"].lower() == body["Name"].lower() for u in self.users.values()):
                return h.reply(400)
            return h.reply(200, self.user_dto(self.add_user(body["Name"], body.get("Password"))))
        if match := re.fullmatch(r"/Users/(\w+)/Policy", path):
            if not (body.get("AuthenticationProviderId") and body.get("PasswordResetProviderId")):
                return h.reply(400)
            self.users[match[1]]["Policy"] = body
            return h.reply(204)
        if path == "/Auth/Keys" and method == "GET":
            return h.reply(200, {"Items": self.keys, "TotalRecordCount": len(self.keys),
                                 "StartIndex": 0})
        if path == "/Auth/Keys" and method == "POST" and query.get("app"):
            self.keys.append({"AccessToken": f"{self.new_id()[-24:]}5ec12e70",
                              "AppName": query["app"]})
            return h.reply(204)
        h.reply(404)

    @staticmethod
    def user_dto(user):
        return {k: v for k, v in user.items() if k != "password"}

    def list_items(self, h, query, item_id):
        fields = query.get("fields", "").split(",")
        everything = self.items + list(self.series.values())
        if item_id:
            item = next((i for i in everything if i["Id"] == item_id), None)
            return h.reply(200, item) if item else h.reply(404)
        if "ids" in query:
            ids = query["ids"].replace("-", "").split(",")
            if self.failing_items.intersection(ids):
                return h.reply(500)
            found = [i for i in everything if i["Id"] in ids]
        else:
            if self.list_fails:
                return h.reply(500)
            kinds = query.get("includeitemtypes", "").split(",")
            found = [i for i in everything if not kinds[0] or i["Type"] in kinds]
        start = int(query.get("startindex", 0))
        limit = min(int(query.get("limit", self.page)), self.page)
        h.reply(200, {"Items": [self.dto(i, fields) for i in found[start:start + limit]],
                      "TotalRecordCount": len(found), "StartIndex": start})

    def upload(self, h, item_id, body):
        item = next((i for i in self.items if i["Id"] == item_id), None)
        if not item:
            return h.reply(404)
        if self.upload_mode == "fail" or item_id in self.failing_uploads:
            return h.reply(500)
        if self.upload_mode == "echo":
            return h.reply(500, h.headers.get("Authorization", "").encode())
        if self.upload_hook and self.upload_hook[0] == "antes":
            self.upload_hook[1]()
            h.close_connection = True
            self.upload_hook = None
            return
        if self.upload_mode != "ignore":
            base = f"{Path(item['Path']).stem}.{body['Language'].lower()}"
            base += ".forced" * body["IsForced"] + ".sdh" * body["IsHearingImpaired"]
            names = {Path(s["Path"]).name for s in self.subtitles(item) if "Path" in s}
            name, n = f"{base}.{body['Format']}", 0
            while name in names:
                name, n = f"{base}.{n}.{body['Format']}", n + 1
            extra = name[len(Path(item["Path"]).stem) + 1:-len(body["Format"]) - 1]
            language, *title = [p for p in extra.split(".") if p not in ("forced", "sdh")]
            new = stream(language=language, forced=body["IsForced"],
                         title=".".join(title) or None)
            new["IsHearingImpaired"] = body["IsHearingImpaired"]
            new["Path"] = f"/var/lib/jellyfin/metadata/{item_id}/{name}"
            item["MediaStreams"].append(new)
            self.reindex(item)
        if self.upload_hook:
            self.upload_hook[1]()
            h.close_connection = True
            self.upload_hook = None
            return
        h.reply(204)

    def delete(self, h, item_id, index):
        item = next((i for i in self.items if i["Id"] == item_id), None)
        if not item or index >= len(item["MediaStreams"]) \
                or not item["MediaStreams"][index]["IsExternal"]:
            return h.reply(404)
        del item["MediaStreams"][index]
        self.reindex(item)
        h.reply(204)


def video_hash(path):
    """Implementación de referencia del hash de OpenSubtitles."""
    data = Path(path).read_bytes()
    words = struct.unpack("<16384Q", data[:65536] + data[-65536:])
    return f"{(len(data) + sum(words)) % 2**64:016x}"


class Base(unittest.TestCase):
    def setUp(self):
        self.program = binary("SUBTITLES_BIN")
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.media = self.tmp / "pool" / "media"
        self.state = self.tmp / "estado"
        self.secrets = self.tmp / "secretos"
        for d in (self.media, self.state, self.secrets):
            d.mkdir(parents=True)
        self.clock = self.tmp / "hora"
        self.now, self.log, self.serial = START, [], 0
        self.files = FakeFiles()
        self.osub = FakeOpenSubtitles(self.files)
        self.sfiles = FakeFiles()
        self.stremio = FakeStremio(self.sfiles)
        self.sources = [self.stremio, self.osub]        # en el orden del programa
        self.jf = FakeJellyfin()
        self.journal = []
        for server in (self.files, self.osub, self.sfiles, self.stremio, self.jf):
            server.clock = lambda: self.now
            server.journal = self.journal
            self.addCleanup(server.stop)
        self.aligner = write_aligner(self.tmp / "alineador")
        self.record = self.tmp / "alineador.log"
        self.write_secret("os.json", json.dumps(
            {"username": "usuario", "password": OS_PASSWORD, "api_key": API_KEY}))
        self.write_secret("cuenta.json", json.dumps(
            {"username": "subtitulos", "password": ACCOUNT_PASSWORD}))
        self.write_secret("clave", ADMIN_KEY + "\n")

    @property
    def now(self):
        return float(self.clock.read_text())

    @now.setter
    def now(self, value):
        new = self.clock.with_suffix(".nueva")
        new.write_text(f"{value}\n")
        new.replace(self.clock)

    def write_secret(self, name, text):
        path = self.secrets / name
        path.unlink(missing_ok=True)
        path.write_text(text)
        path.chmod(0o600)
        self.stamp = getattr(self, "stamp", 10**18) + 10**9
        os.utime(path, ns=(self.stamp, self.stamp))

    # --- el programa -------------------------------------------------------

    def environment(self, hooks):
        values = {"API_URL": self.osub.url + "/api/v1", "ALLOWED_HOSTS": "127.0.0.1",
                  "STREMIO_URL": self.stremio.url,
                  "ALLOW_HTTP": "1", "CLOCK": str(self.clock),
                  "ALIGNER": str(self.aligner), "TIMEOUT_MS": "2000",
                  "DEADLINE_MS": "4000", "MAX_RESPONSE_BYTES": "1000000", **hooks}
        return {"PATH": os.environ["PATH"], "HOME": str(self.tmp), "LANG": "C.UTF-8",
                **{f"SUBTITLES_TEST_{k}": str(v) for k, v in values.items()
                   if v is not None}}

    def command(self, order):
        jellyfin = ["--jellyfin-url", self.jf.url]
        account = ["--account-file", str(self.secrets / "cuenta.json")]
        key = ["--admin-key-file", str(self.secrets / "clave")]
        options = {
            "run": jellyfin + account + [
                "--state-dir", str(self.state),
                "--opensubtitles-file", str(self.secrets / "os.json"),
                "--media-root", str(self.media), "--ffmpeg", "/simulado/ffmpeg"],
            "register": jellyfin + account + key + ["--admin-user", "hector"],
            "clean": jellyfin + key}
        return [self.program, order, *options[order]]

    def execute(self, order, stdin="", **hooks):
        """Ejecuta una orden; su salida se acumula en self.log."""
        done = subprocess.run(self.command(order), env=self.environment(hooks),
                              input=stdin.encode(), capture_output=True, timeout=15,
                              cwd=self.tmp)
        output = (done.stdout + done.stderr).decode("utf-8", "replace")
        self.log.extend(output.splitlines())
        self.assertNotIn("panicked", output)
        return done.returncode

    def run_once(self, **hooks):
        return self.execute("run", **hooks)

    def start(self, order="run", **hooks):
        process = subprocess.Popen(
            self.command(order), env=self.environment(hooks), cwd=self.tmp,
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)

        def stop():
            process.kill()
            process.communicate()

        self.addCleanup(stop)
        return process

    # --- vídeos y comprobaciones -------------------------------------------

    def video_file(self, name, data=None):
        path = self.media / name
        path.parent.mkdir(parents=True, exist_ok=True)
        self.serial += 1
        if data is None:
            data = struct.pack("<Q", self.serial) + bytes(131072 - 8)
        path.write_bytes(data)
        os.utime(path, (OLD_MTIME, OLD_MTIME))
        return path

    def added(self, hours_ago, fraction="0000000"):
        """DateCreated de Jellyfin de algo añadido hace esas horas."""
        moment = time.gmtime(self.now - hours_ago * HOUR)
        return f"{time.strftime('%Y-%m-%dT%H:%M:%S', moment)}.{fraction}Z"

    def video(self, name, *subs, streams=(), data=None, **item):
        """Vídeo en disco y en Jellyfin, con sus candidatos por hash."""
        path = self.video_file(name, data)
        if subs:
            self.osub.add(video_hash(path), *subs)
        return self.jf.add_item(path, streams, **item)

    def hashes_searched(self):
        return [q["moviehash"] for q in self.osub.searches() if "moviehash" in q]

    def searched(self, item):
        return video_hash(item["Path"]) in self.hashes_searched()

    def uploaded(self, item):
        """[(cuerpo, texto)] de las subidas a ese vídeo."""
        return [(c[4], base64.b64decode(c[4]["Data"]).decode("utf-8-sig"))
                for c in self.jf.uploads() if item["Id"] in c[1].replace("-", "")]

    def aligned(self):
        if not self.record.exists():
            return []
        return [json.loads(line) for line in self.record.read_text().splitlines()]

    def spanish(self, item):
        return [(s["Language"], s.get("Title")) for s in self.jf.subtitles(item)]

    def network(self):
        return [call for source in self.sources for server in source.servers
                for call in server.calls] + self.jf.calls

    def film(self, name, *stremio, os=(), **item):
        """Película con id de IMDb: `stremio` va en Stremio y `os`, en OpenSubtitles.com."""
        self.film_number = getattr(self, "film_number", 0) + 1
        imdb = f"tt{2000000 + self.film_number}"
        if stremio:
            self.stremio.add(f"movie/{imdb}", *stremio)
        return self.video(name, *os, providers={"Imdb": imdb}, **item)

    def without_account(self):
        (self.secrets / "os.json").unlink(missing_ok=True)


class ElegirVideos(Base):
    def test_solo_busca_para_videos_sin_espanol_externo_o_incrustado(self):  # T18
        have = [self.video(f"tiene-{code}.mkv", streams=[stream(language=code)])
                for code in ("spa", "es", "es-419", "es-MX")]
        embedded = self.video("incrustado.mkv", streams=[stream(external=False)])
        english = self.video("en.mkv", Sub(1), streams=[stream(language="eng")])
        audio = self.video("audio.mkv", Sub(2))
        audio["MediaStreams"][1]["Language"] = "spa"
        episode = self.video("ep.mkv", Sub(3), kind="Episode")
        self.assertEqual(self.run_once(), 0, self.log)
        for item in (english, audio, episode):
            self.assertEqual(self.spanish(item)[-1:], [("spa", None)], self.log)
        for item in have + [embedded]:
            self.assertFalse(self.searched(item), item["Name"])
            self.assertEqual(self.uploaded(item), [])

    def test_forzado_no_cuenta_y_solo_pgs_queda_para_el_final(self):  # T19
        pgs = self.video("a-pgs.mkv", Sub(1),
                         streams=[stream(external=False, codec="PGSSUB")])
        forced = self.video("b-forzado.mkv", Sub(2), streams=[stream(forced=True)])
        bare = self.video("c-nada.mkv", Sub(3))
        self.assertEqual(self.run_once(), 0, self.log)
        for item in (pgs, forced, bare):
            self.assertEqual(len(self.uploaded(item)), 1, item["Name"])
        self.assertEqual(self.osub.downloads()[-1], 1)

    def test_recorre_todas_las_paginas(self):  # T20
        items = [self.video(f"v{n}.mkv", Sub(n)) for n in range(1, 6)]
        self.assertEqual(self.run_once(), 0, self.log)
        self.assertEqual([len(self.uploaded(i)) for i in items], [1] * 5)

    def test_ignora_rutas_fuera_de_las_carpetas_permitidas(self):  # T20
        data = bytes([7]) + bytes(131071)
        outside = self.tmp / "pool" / "media-privado" / "x.mkv"
        outside.parent.mkdir()
        outside.write_bytes(data)
        os.utime(outside, (OLD_MTIME, OLD_MTIME))
        items = [self.jf.add_item(outside),
                 self.jf.add_item(f"{self.media}/../media-privado/x.mkv")]
        inside = self.video("dentro.mkv", Sub(1))
        self.osub.add(video_hash(outside), Sub(2))
        self.assertEqual(self.run_once(), 0, self.log)
        self.assertEqual(len(self.uploaded(inside)), 1)
        self.assertNotIn(video_hash(outside), self.hashes_searched())
        for item in items:
            self.assertEqual(self.uploaded(item), [])

    def test_archivo_ausente_no_gasta_cuota_ni_deja_espera(self):  # T21
        path = self.media / "luego.mkv"
        item = self.jf.add_item(path)
        self.assertEqual(self.run_once(), 0, self.log)
        self.assertEqual(self.osub.searches(), [])
        self.assertEqual(self.osub.downloads(), [])
        self.video_file("luego.mkv")
        self.osub.add(video_hash(path), Sub(1))
        self.run_once()
        self.assertEqual(len(self.uploaded(item)), 1, self.log)


class Buscar(Base):
    def test_hash_de_ceros_y_orden_de_los_bytes(self):  # T22
        def data(position=None, value=1, length=1):
            content = bytearray(131072)
            if position is not None:
                content[position:position + length] = bytes([value]) * length
            return bytes(content)

        vectors = {"0000000000020000": data(),
                   "0000000000020001": data(0),
                   "0100000000020000": data(7),
                   "0000000000020100": data(65536 + 1),
                   "000000000001ffff": data(0, 0xff, 8)}
        for name, content in vectors.items():
            self.video(f"{name}.mkv", data=content)
        self.run_once()
        self.assertEqual(sorted(self.hashes_searched()), sorted(vectors), self.log)

    def test_archivo_menor_de_64_kb_se_busca_sin_hash(self):  # T22, T24
        self.video("corto.mkv", data=bytes(1000), providers={"Imdb": "tt0000042"})
        self.video("sin-nada.mkv", data=bytes(2000))
        self.assertEqual(self.run_once(), 0, self.log)
        searches = self.osub.searches()
        self.assertTrue(searches, self.log)
        for query in searches:
            self.assertNotIn("moviehash", query)
            self.assertEqual(int(query["imdb_id"]), 42)
        self.assertIn("es", searches[0]["languages"].split(","))

    def test_pelicula_se_busca_primero_por_hash_y_luego_por_id(self):  # T23
        item = self.video("peli.mkv", providers={"Imdb": "tt0133093", "Tmdb": "603"})
        self.osub.add(("id", 133093, -1, -1), Sub(1))
        self.osub.add(("id", 603, -1, -1), Sub(1))
        self.run_once()
        self.assertTrue(self.osub.searches(), self.log)
        first, *rest = self.osub.searches()
        self.assertEqual(first["moviehash"], video_hash(item["Path"]))
        self.assertFalse([k for k in first if k.endswith("_id")], first)
        self.assertTrue(any(k in q for q in rest for k in ("imdb_id", "tmdb_id")), rest)
        self.assertEqual(len(self.uploaded(item)), 1, self.log)

    def test_episodio_usa_el_id_de_la_serie_temporada_y_numero(self):  # T23
        series_id = self.jf.new_id()
        self.jf.series[series_id] = {
            "Id": series_id, "Name": "Serie", "Type": "Series",
            "ProviderIds": {"Imdb": "tt0903747", "Tmdb": "1396"}}
        items = []
        for season, number, file_id in ((2, 5, 1), (0, 3, 2)):
            items.append(self.video(
                f"serie/s{season}e{number}.mkv", kind="Episode", SeriesId=series_id,
                ParentIndexNumber=season, IndexNumber=number,
                providers={"Imdb": "tt9999999", "Tmdb": "999999"}))
            for ident in (903747, 1396):
                self.osub.add(("id", ident, season, number), Sub(file_id))
        self.assertEqual(self.run_once(), 0, self.log)
        self.assertEqual([len(self.uploaded(i)) for i in items], [1, 1], self.log)
        for query in self.osub.searches():
            self.assertFalse({"999999", "9999999"} & set(query.values()), query)

    def test_sin_identificadores_solo_busca_por_hash(self):  # T24
        item = self.video("rara.mkv")
        self.run_once()
        self.assertTrue(self.osub.searches(), self.log)
        for query in self.osub.searches():
            self.assertEqual(query["moviehash"], video_hash(item["Path"]))
            self.assertFalse([k for k in query if k.endswith("_id") or k == "query"])

    def test_descarta_partes_extranjeras_y_deja_la_traduccion_automatica_al_final(self):  # T25
        self.video("v.mkv",
                   Sub(1, confident=False, machine_translated=True),
                   Sub(2, confident=False, foreign_parts_only=True),
                   Sub(3, confident=False, ai_translated=True),
                   Sub(4, confident=False))
        self.run_once()
        downloads = self.osub.downloads()
        self.assertEqual(downloads[:1], [4], self.log)
        self.assertEqual(sorted(downloads), [1, 3, 4])

    def test_candidato_repetido_entre_busquedas_se_descarga_una_vez(self):  # T25
        same = Sub(1, confident=False)
        self.video("v.mkv", same, providers={"Imdb": "tt0000007"})
        self.osub.add(("id", 7, -1, -1), same)
        self.run_once()
        self.assertEqual(self.osub.downloads(), [1], self.log)


class Elegir(Base):
    def test_salida_del_alineador_demasiado_grande_invalida_el_candidato(self):  # T72
        first = self.video("a.mkv", Sub(1, big=True, download_count=1000), Sub(2))
        only = self.video("b.mkv", Sub(3, big=True))
        last = self.video("z.mkv", Sub(4))
        self.run_once()
        self.assertEqual(self.spanish(last), [("spa", None)], self.log)
        for _ in range(3):
            self.now += 60 * DAY
            self.run_once()
        self.assertEqual(self.spanish(first), [("spa", None)], self.log)
        self.assertIn("Canción número 2", self.uploaded(first)[-1][1])
        self.assertEqual(self.uploaded(only), [])
        aligned = [call["id"] for call in self.aligned()]
        self.assertEqual((aligned.count(1), aligned.count(3)), (1, 1), self.log)
        self.assertEqual(sorted(self.osub.downloads()), [1, 2, 3, 4])

    def test_se_detiene_en_el_primero_fiable_y_sube_el_alineado(self):  # T26, T43
        item = self.video("v.mkv", Sub(1), Sub(2), Sub(3))
        self.assertEqual(self.run_once(), 0, self.log)
        self.assertEqual(len(self.osub.downloads()), 1)
        [(body, text)] = self.uploaded(item)
        self.assertEqual(
            (body["Language"], body["Format"].lower(), body["IsForced"]),
            ("spa", "srt", False))
        self.assertIs(body["IsHearingImpaired"], False)
        self.assertIn("00:00:08,300", text)
        self.assertIn(f"Canción número {self.osub.downloads()[0]}", text)
        [call] = self.aligned()
        self.assertEqual(call["argv"][:3], ["--ffmpeg", "/simulado/ffmpeg", item["Path"]])

    def test_no_descarga_mas_de_tres_por_video(self):  # T26
        self.video("v.mkv", *(Sub(n, confident=False) for n in range(1, 6)))
        self.run_once()
        self.assertEqual(len(self.osub.downloads()), 3, self.log)

    def test_coincidir_el_hash_no_basta_si_no_es_fiable(self):  # T27
        item = self.video("v.mkv", Sub(1, confident=False))
        self.run_once()
        self.assertEqual([b["Language"] for b, _ in self.uploaded(item)],
                         [f"spa.{MARK}"], self.log)

    def test_sin_ninguno_fiable_sube_el_mejor_marcado_y_sin_mover(self):  # T28
        item = self.video("v.mkv", Sub(1, False, 0.2), Sub(2, False, 0.7),
                          Sub(3, False, 0.5))
        self.assertEqual(self.run_once(), 0, self.log)
        [(body, text)] = self.uploaded(item)
        self.assertEqual(body["Language"], f"spa.{MARK}")
        self.assertIn("Canción número 2", text)
        self.assertIn("00:00:01,000", text)
        self.assertEqual(self.spanish(item), [("spa", MARK)])

    def test_subtitulo_invalido_se_descarta_y_se_prueba_otro(self):  # T29
        item = self.video("v.mkv", Sub(1, exit=2), Sub(2))
        self.run_once()
        self.assertEqual(len(self.uploaded(item)), 1, self.log)
        self.assertIn("Canción número 2", self.uploaded(item)[0][1])

    def test_sin_resultados_o_todos_invalidos_espera_antes_de_repetir(self):  # T29
        items = [self.video("vacio.mkv"), self.video("roto.mkv", Sub(1, exit=2))]
        self.assertEqual(self.run_once(), 0, self.log)
        before = len(self.osub.searches())
        for wait in (0, HOUR):
            self.now += wait
            self.run_once()
        self.assertEqual(len(self.osub.searches()), before)
        self.assertEqual(self.jf.uploads(), [])
        self.now += 60 * DAY
        self.run_once()
        for item in items:
            self.assertEqual(self.hashes_searched().count(video_hash(item["Path"])), 2,
                             self.log)

    def test_fallo_tecnico_del_alineador_no_culpa_al_subtitulo(self):  # T29 (salida 3)
        item = self.video("v.mkv", Sub(1))
        flag = Path(f"{self.record}.exit3")
        flag.touch()
        self.run_once()
        self.assertTrue(self.aligned(), self.log)
        self.assertEqual(self.jf.uploads(), [])
        flag.unlink()
        self.now += 60 * DAY
        self.run_once()
        self.assertEqual(len(self.uploaded(item)), 1, self.log)
        self.assertEqual(self.osub.downloads(), [1])


class Cuota(Base):
    def exhaust(self, remaining):
        self.osub.remaining = remaining
        self.items = [self.video(f"v{n}.mkv", Sub(n)) for n in (1, 2, 3)]

    def uploads_count(self):
        return sum(len(self.uploaded(i)) for i in self.items)

    def test_agotada_no_descarga_hasta_la_hora_de_reinicio(self):  # T30
        self.exhaust(1)
        self.assertEqual(self.run_once(), 0, self.log)
        self.assertEqual((len(self.osub.downloads()), self.uploads_count()), (1, 1))
        self.assertLess(self.now, START + HOUR, "no debe quedarse esperando la cuota")
        self.now = self.osub.reset - 60
        self.run_once()
        self.assertEqual(len(self.osub.downloads()), 1)
        self.now = self.osub.reset + 60
        self.run_once()
        self.assertEqual(self.uploads_count(), 3, self.log)

    def test_respuesta_de_cuota_agotada_corta_las_descargas(self):  # T30
        self.exhaust(0)
        self.run_once()
        self.run_once()
        self.assertEqual(len(self.osub.downloads()), 1, self.log)
        self.assertEqual(self.jf.uploads(), [])
        self.now = self.osub.reset + 60
        self.run_once()
        self.assertEqual(self.uploads_count(), 3, self.log)

    def test_descarga_sin_respuesta_no_se_repite(self):  # T31
        self.video("v.mkv", Sub(1))
        self.osub.download_faults = ["drop"]
        self.run_once()
        self.assertEqual(self.osub.downloads(), [1], self.log)

    def test_descarga_sin_respuesta_cuenta_como_gastada(self):  # T31
        self.exhaust(2)                     # una responde "queda 1"; la otra se corta
        for item in self.items:             # recientes: pueden gastar hasta la última
            item["DateCreated"] = self.added(1)
        self.osub.download_faults = [None, "drop"]
        self.run_once()
        self.run_once()
        self.assertEqual(len(self.osub.downloads()), 2, self.log)

    def break_download(self, file_id):
        """/download contesta siempre 500 para ese candidato, y solo para él."""
        download = self.osub.download

        def answer(handler, body):
            if body["file_id"] == file_id:
                return handler.reply(500, {"message": "fallo"})
            return download(handler, body)

        self.osub.download = answer

    def test_candidato_que_no_se_deja_descargar_no_bloquea_a_los_demas(self):  # T31
        # El 1 va antes: el más descargado.
        item = self.video("v.mkv", Sub(1, download_count=1000), Sub(2))
        self.break_download(1)
        self.run_once()
        self.assertEqual(self.osub.downloads()[:1], [1], self.log)
        # Antes de cumplirse la espera no se vuelve a pedir nada.
        count = len(self.osub.downloads())
        self.now += HOUR
        self.run_once()
        self.assertEqual(len(self.osub.downloads()), count, self.log)
        for _ in range(5):
            self.now += 60 * DAY
            self.run_once()
        self.assertEqual(self.spanish(item), [("spa", None)],
                         (self.osub.downloads(), self.log))
        self.assertIn("Canción número 2", self.uploaded(item)[-1][1])

    def test_descarga_que_falla_gasta_cuota_y_despues_se_prueba_otro_candidato(self):  # T30, T31
        # Quedan dos: la de "a" responde "queda 1" y la que falla cuenta como la otra.
        self.osub.remaining, self.osub.reset = 2, START + 10 * DAY
        # Recientes (pueden gastar hasta la última descarga); "a", el más nuevo.
        self.video("a.mkv", Sub(10), DateCreated=self.added(1))
        item = self.video("b.mkv", Sub(1, download_count=1000), Sub(2),
                          DateCreated=self.added(2))
        self.break_download(1)
        self.run_once()
        self.assertEqual(self.osub.downloads(), [10, 1], self.log)
        # Cumplida la espera del vídeo, pero no la hora de reinicio: sin cuota.
        self.now += 5 * DAY
        self.run_once()
        self.assertEqual(self.osub.downloads(), [10, 1], self.log)
        self.now = self.osub.reset
        for _ in range(5):
            self.now += 60 * DAY
            self.run_once()
        self.assertEqual(self.spanish(item), [("spa", None)],
                         (self.osub.downloads(), self.log))


class Red(Base):
    def gaps(self):
        times = [c[5] for c in self.osub.paths("/api/v1/subtitles")]
        return [b - a for a, b in zip(times, times[1:])]

    def test_busqueda_que_falla_se_reintenta_pocas_veces_cada_vez_mas_tarde(self):  # T32
        sequences = []
        for n, fault in enumerate((500, 503, "drop", 429)):
            with self.subTest(fault=fault):
                self.osub.calls.clear()
                self.jf.items.clear()
                self.video(f"v{n}.mkv", Sub(n + 1))
                self.osub.search_faults = [fault] * 50
                self.run_once()
                gaps = self.gaps()
                self.assertTrue(1 <= len(gaps) <= 5, (gaps, self.log))
                self.assertGreater(gaps[0], 0)
                for a, b in zip(gaps, gaps[1:]):
                    self.assertGreater(b, a)
                sequences.append(tuple(round(g, 3) for g in gaps))
                self.now += 60 * DAY
        self.assertGreater(len(set(sequences)), 1, "las esperas no varían")

    def test_respeta_retry_after_y_luego_sigue(self):  # T32
        item = self.video("v.mkv", Sub(1))
        self.osub.search_faults = [(429, 30)]
        self.run_once()
        self.assertTrue(self.gaps(), self.log)
        self.assertGreaterEqual(self.gaps()[0], 30)
        self.assertEqual(len(self.uploaded(item)), 1, self.log)

    def test_servidor_mudo_o_a_goteo_no_cuelga_la_pasada(self):  # T33
        for n, where in enumerate(("mute", "drip", "archivo")):
            with self.subTest(where):
                self.jf.items.clear()
                self.osub.calls.clear()
                self.video(f"{where}.mkv", Sub(n + 1))
                self.osub.search_mode = where if where != "archivo" else None
                self.files.mode = "drip" if where == "archivo" else None
                began = time.monotonic()
                self.run_once(TIMEOUT_MS=250, DEADLINE_MS=350)
                self.assertLess(time.monotonic() - began, 4)
                self.assertTrue(self.osub.searches(), self.log)
                self.assertEqual(self.jf.uploads(), [])
                self.now += 60 * DAY

    def test_respuesta_mayor_que_el_limite_se_corta(self):  # T42
        for n, mode in enumerate((None, "nolength")):
            with self.subTest(mode=mode):
                self.jf.items.clear()
                huge = (b"1\n00:00:01,000 --> 00:00:02,000\n" + b"x" * 400_000 + b"\n")
                self.video(f"v{n}.mkv", Sub(n + 1, content=huge))
                self.files.mode = mode
                self.run_once(MAX_RESPONSE_BYTES=100_000)
                self.assertEqual(self.osub.downloads()[-1:], [n + 1], self.log)
                self.assertEqual(self.aligned(), [])
                self.assertEqual(self.jf.uploads(), [])


class Credenciales(Base):
    def test_contrasena_rechazada_se_prueba_una_vez_hasta_reescribirla(self):  # T34
        item = self.video("v.mkv", Sub(1))
        self.osub.password = "la-nueva"
        for _ in range(5):
            self.assertNotEqual(self.run_once(), 0, self.log)
            self.now += 10 * DAY
        self.assertEqual(len(self.osub.paths("/api/v1/login")), 1, self.log)
        self.write_secret("os.json", json.dumps(
            {"username": "usuario", "password": "la-nueva", "api_key": API_KEY}))
        self.assertEqual(self.run_once(), 0, self.log)
        self.assertEqual(len(self.uploaded(item)), 1)

    def test_reutiliza_el_token(self):  # T35
        for n in (1, 2, 3):
            self.video(f"v{n}.mkv", Sub(n))
        self.run_once()
        self.assertEqual((len(self.osub.downloads()), self.osub.logins), (3, 1), self.log)

    def test_token_caducado_se_renueva_con_un_solo_inicio_de_sesion(self):  # T35
        items = [self.video(f"v{n}.mkv", Sub(n)) for n in (1, 2, 3)]
        self.osub.download_faults = [None, "expire"]
        self.run_once()
        self.assertEqual(len(self.osub.paths("/api/v1/login")), 2, self.log)
        self.assertEqual([len(self.uploaded(i)) for i in items], [1, 1, 1], self.log)

    def test_sin_la_cuenta_de_jellyfin_avisa_y_no_contacta_con_nadie(self):  # T36
        self.film("v.mkv", Sub(1001), os=[Sub(1)])
        (self.secrets / "cuenta.json").unlink()
        self.assertNotEqual(self.run_once(), 0)
        self.assertIn(str(self.secrets / "cuenta.json"), "\n".join(self.log))
        self.assertEqual(self.network(), [])

    def test_jellyfin_que_responde_401_no_encadena_inicios_de_sesion(self):  # T37
        self.video("v.mkv", Sub(1))
        for case in ("token", "contraseña"):
            with self.subTest(case):
                self.jf.calls.clear()
                self.jf.reject_tokens = case == "token"
                if case == "contraseña":
                    self.write_secret("cuenta.json", json.dumps(
                        {"username": "subtitulos", "password": "mala"}))
                self.assertNotEqual(self.run_once(), 0, self.log)
                logins = len(self.jf.paths("/Users/AuthenticateByName"))
                self.assertIn(logins, (1, 2) if case == "token" else (1,), self.log)
                self.assertEqual(self.osub.downloads(), [])


class Seguridad(Base):
    def try_link(self, n, link, **hooks):
        self.jf.items.clear()
        self.video(f"l{n}.mkv", Sub(n))
        self.osub.link = lambda _: link
        self.run_once(**hooks)
        self.assertEqual(self.osub.downloads()[-1:], [n], self.log)
        self.now += 60 * DAY

    def test_rechaza_127_0_0_1_http_otros_equipos_y_rutas_locales(self):  # T38
        here = f"{self.files.url}/file/"
        # Con los dominios y el esquema de producción (gancho sin poner).
        self.try_link(1, here + "1", ALLOWED_HOSTS=None)
        self.try_link(2, here + "2", ALLOW_HTTP=None)
        self.try_link(3, f"http://localhost:{self.files.server_port}/file/3")
        self.try_link(4, (self.secrets / "os.json").as_uri())
        self.try_link(5, f"http://127.0.0.1@localhost:{self.files.server_port}/file/5")
        self.assertEqual(self.files.calls, [])
        self.assertEqual(self.aligned(), [])
        self.assertEqual(self.jf.uploads(), [])

    def test_no_sigue_redirecciones_al_descargar(self):  # T38
        self.video("v.mkv", Sub(1))
        self.files.mode = "redirect"
        self.run_once()
        self.assertEqual([c[1] for c in self.files.calls], ["/file/1"], self.log)
        self.assertEqual(self.jf.uploads(), [])

    def test_base_url_de_otro_equipo_no_recibe_nada(self):  # T38
        evil = Server()
        self.addCleanup(evil.stop)
        self.osub.base_url = f"localhost:{evil.server_port}"
        self.video("v.mkv", Sub(1))
        self.run_once()
        self.assertTrue(self.osub.paths("/api/v1/login"), self.log)
        self.assertEqual(evil.calls, [])

    def test_usa_el_base_url_permitido(self):  # T38
        other = FakeOpenSubtitles(self.files)
        self.addCleanup(other.stop)
        other.clock = self.osub.clock
        other.catalog = self.osub.catalog
        other.tokens = self.osub.tokens
        self.osub.base_url = other.netloc
        item = self.video("v.mkv", Sub(1))
        self.run_once()
        self.assertEqual(other.downloads(), [1], self.log)
        self.assertEqual(len(self.uploaded(item)), 1)

    def test_clave_y_token_no_llegan_al_servidor_de_descarga(self):  # T39
        self.video("v.mkv", Sub(1))
        self.run_once()
        self.assertEqual(len(self.files.calls), 1, self.log)
        headers = self.files.calls[0][3]
        self.assertNotIn("authorization", headers)
        self.assertNotIn("api-key", headers)
        self.assertNotIn("SECRET", str(headers))

    def test_ningun_secreto_en_el_registro_el_estado_ni_los_argumentos(self):  # T40
        self.video("v.mkv", Sub(1))
        self.video("w.mkv", Sub(2))
        arguments = []

        def attempt():
            process = self.start()
            with contextlib.suppress(OSError):
                arguments.append(Path(f"/proc/{process.pid}/cmdline").read_text())
            self.log.append(process.communicate(timeout=15)[0].decode("utf-8", "replace"))
            self.now += 60 * DAY

        self.osub.login_fault = "echo"
        attempt()
        self.osub.login_fault = None
        self.osub.download_faults = ["echo"]
        attempt()
        self.jf.upload_mode = "echo"
        attempt()
        self.jf.upload_mode = None
        attempt()
        self.assertTrue(self.aligned(), self.log)
        everything = self.log + arguments
        everything += [json.dumps([a["argv"], a["env"]]) for a in self.aligned()]
        everything += [p.read_bytes().decode("latin-1")
                       for p in self.state.rglob("*") if p.is_file()]
        text = "\n".join(everything)
        for secret in ("SECRET", "5ec12e70"):
            self.assertNotIn(secret, text)

    def test_nombre_remoto_no_afecta_a_rutas_ni_al_registro(self):  # T41
        evil = "../../../fuera-evil\nFALSO: linea.srt"
        self.video("v.mkv", Sub(1, file_name=evil, release=evil, confident=False))
        self.video("w.mkv", Sub(2, file_name="/etc/fuera-evil", release=evil, exit=2))
        self.run_once()
        self.assertTrue(self.jf.uploads(), self.log)
        self.assertEqual(list(self.tmp.rglob("*fuera-evil*")), [])
        self.assertEqual(list(self.tmp.parent.glob("*fuera-evil*")), [])
        for line in self.log:
            self.assertFalse(line.startswith("FALSO"), line)


class EstadoYSubida(Base):
    def test_subida_que_falla_o_no_aparece_se_repite_sin_volver_a_descargar(self):  # T43, T44
        for n, mode in enumerate(("fail", "ignore"), 1):
            with self.subTest(mode):
                self.jf.items.clear()
                item = self.video(f"v{n}.mkv", Sub(n))
                self.jf.upload_mode = mode
                self.run_once()
                self.assertEqual(len(self.uploaded(item)), 1, self.log)
                kept = [p for p in self.state.rglob("*") if p.is_file()
                        and f"Canción número {n}".encode() in p.read_bytes()]
                self.assertTrue(kept, "no conserva el .srt")
                self.jf.upload_mode = None
                self.now += 60 * DAY
                self.run_once()
                self.assertEqual(self.spanish(item), [("spa", None)], self.log)
                self.assertEqual(self.uploaded(item)[0], self.uploaded(item)[-1])
                self.assertEqual(self.osub.downloads().count(n), 1)
                # Ya visto en Jellyfin: no se vuelve a subir.
                count = len(self.uploaded(item))
                self.run_once()
                self.assertEqual(len(self.uploaded(item)), count)

    def resume(self, item, process):
        output = process.communicate(timeout=15)[0]
        self.assertEqual(process.returncode, -9, output)
        self.assertEqual(self.run_once(), 0, self.log)
        self.assertEqual(self.osub.downloads(), [1])
        self.assertEqual(self.spanish(item), [("spa", None)])

    def start_and_die_on_upload(self, when):
        ready = threading.Event()
        processes = []

        def kill():
            ready.wait(5)
            processes[0].kill()
            processes[0].wait()

        self.jf.upload_hook = (when, kill)
        processes.append(self.start())
        ready.set()
        return processes[0]

    def test_muerte_tras_descargar_no_repite_la_descarga(self):  # T45
        item = self.video("v.mkv", Sub(1))
        Path(f"{self.record}.kill").touch()
        self.resume(item, self.start())
        self.assertEqual(len(self.uploaded(item)), 1)

    def test_muerte_tras_alinear_no_repite_la_descarga(self):  # T45
        item = self.video("v.mkv", Sub(1))
        self.resume(item, self.start_and_die_on_upload("antes"))

    def test_muerte_tras_subir_no_repite_descarga_ni_subida(self):  # T45
        item = self.video("v.mkv", Sub(1))
        self.resume(item, self.start_and_die_on_upload("después"))
        self.assertEqual(len(self.uploaded(item)), 1)

    def test_estado_ilegible_o_futuro_se_aparta_y_no_descarga_en_esa_pasada(self):  # T46
        for n, content in enumerate(('{"version": 1, roto-n0',
                                     '{"version": 999, "otro": "n1"}'), 1):
            with self.subTest(content):
                self.jf.items.clear()
                item = self.video(f"v{n}.mkv", Sub(n))
                (self.state / "state.json").write_text(content)
                self.log.clear()
                before = len(self.osub.downloads())
                self.run_once()
                self.assertEqual(len(self.osub.downloads()), before, self.log)
                self.assertIn("state.json", "\n".join(self.log), "no avisa")
                self.assertIn(content, [p.read_text(errors="replace")
                                        for p in self.state.rglob("*") if p.is_file()],
                              "no conserva el estado apartado")
                self.run_once()
                self.assertEqual(len(self.uploaded(item)), 1, self.log)
                version = json.loads((self.state / "state.json").read_text())["version"]
                self.assertIsInstance(version, int)

    def test_mismo_video_con_id_nuevo_reutiliza_el_subtitulo(self):  # T47
        item = self.video("v.mkv", Sub(1))
        self.run_once()
        self.run_once()
        self.jf.items.remove(item)
        again = self.jf.add_item(item["Path"])
        self.run_once()
        self.assertEqual(self.spanish(again), [("spa", None)], self.log)
        self.assertEqual(self.osub.downloads(), [1])

    def test_subtitulo_borrado_a_mano_no_se_repone(self):  # T47
        item = self.video("v.mkv", Sub(1), Sub(2))
        self.run_once()
        self.run_once()
        self.assertEqual(len(self.uploaded(item)), 1, self.log)
        del item["MediaStreams"][2:]
        for _ in range(2):
            self.now += 60 * DAY
            self.run_once()
        self.assertEqual(self.spanish(item), [], self.log)
        self.assertEqual(len(self.osub.downloads()), 1)
        self.assertEqual(len(self.uploaded(item)), 1)

    def test_segunda_ejecucion_simultanea_sale_sin_hacer_nada(self):  # T48
        item = self.video("v.mkv", Sub(1))
        self.osub.search_gate = gate = threading.Event()
        self.addCleanup(gate.set)
        slow = {"TIMEOUT_MS": 8000, "DEADLINE_MS": 9000}
        first = self.start(**slow)
        limit = time.monotonic() + 3
        while not self.osub.searches() and time.monotonic() < limit:
            time.sleep(0.01)
        self.assertTrue(self.osub.searches(), self.log)
        before = len(self.network())
        began = time.monotonic()
        self.run_once(**slow)
        self.assertLess(time.monotonic() - began, 3, "se quedó esperando")
        self.assertEqual(len(self.network()), before, self.log)
        gate.set()
        output = first.communicate(timeout=10)[0]
        self.assertEqual(first.returncode, 0, output)
        self.assertEqual(len(self.uploaded(item)), 1)

    def test_marcado_se_reintenta_tras_la_espera_detras_de_los_nuevos(self):  # T49
        old = self.video("a-viejo.mkv", Sub(101, confident=False, score=0.5))
        self.run_once()
        self.assertEqual(self.spanish(old), [("spa", MARK)], self.log)
        self.now += 60
        self.run_once()
        self.assertEqual(len(self.hashes_searched()), 1)

        self.osub.add(video_hash(old["Path"]), Sub(102))
        new = self.video("b-nuevo.mkv", Sub(201))
        self.now += 60 * DAY
        self.run_once()
        self.assertEqual(self.osub.downloads(), [101, 201, 102], self.log)
        self.assertEqual(len(self.uploaded(new)), 1)
        body, text = self.uploaded(old)[-1]
        self.assertEqual(body["Language"], "spa")
        self.assertIn("Canción número 102", text)
        # Con uno bueno ya no se busca más, aunque el marcado siga ahí.
        searches = len(self.osub.searches())
        self.now += 60 * DAY
        self.run_once()
        self.assertEqual(len(self.osub.searches()), searches)

    def test_marcado_sin_candidatos_nuevos_no_repite_descarga_ni_subida(self):  # T49
        item = self.video("v.mkv", Sub(1, confident=False))
        for _ in range(3):
            self.run_once()
            self.now += 60 * DAY
        self.assertEqual(self.osub.downloads(), [1], self.log)
        self.assertEqual(len(self.uploaded(item)), 1)


class RecienDescargado(Base):
    def requests_to_opensubtitles(self):
        return len(self.osub.calls) + len(self.files.calls)

    def test_video_nuevo_con_espanol_completo_no_se_busca(self):  # T61
        recent = self.added(1)
        items = [self.video("a.mkv", Sub(1), DateCreated=recent,
                            streams=[stream(external=False)]),
                 self.video("b.mkv", Sub(2), DateCreated=recent, streams=[stream()]),
                 self.video("c.mkv", Sub(3), DateCreated=recent,
                            streams=[stream(language="es-419")])]
        self.assertEqual(self.run_once(), 0, self.log)
        self.assertTrue(self.jf.paths("/Items"), self.log)
        self.assertEqual(self.requests_to_opensubtitles(), 0, self.log)
        for item in items:
            self.assertEqual(self.uploaded(item), [])

    def test_video_nuevo_se_busca_en_su_primera_pasada_aunque_otros_esperen(self):  # T62
        waiting = [self.video("a.mkv"), self.video("b.mkv", Sub(1, confident=False))]
        self.run_once()
        self.now += 600
        searched = len(self.hashes_searched())
        new = self.video("c.mkv", Sub(2), DateCreated=self.added(0))
        os.utime(new["Path"], (self.now - 300, self.now - 300))
        self.assertEqual(self.run_once(), 0, self.log)
        self.assertEqual(self.hashes_searched()[searched:], [video_hash(new["Path"])],
                         self.log)
        self.assertEqual(self.spanish(new), [("spa", None)], self.log)
        self.assertEqual([len(self.uploaded(i)) for i in waiting], [0, 1])

    def test_primero_lo_reciente_mas_nuevo_antes_y_al_final_pgs_y_marcados(self):  # T63
        # Las rutas van en otro orden que el esperado.
        self.video("a-pgs.mkv", Sub(1), DateCreated=self.added(0.5),
                   streams=[stream(external=False, codec="PGSSUB")])
        self.video("b-marcado.mkv", Sub(2), DateCreated=self.added(0.5),
                   streams=[marked()])
        self.video("c-viejo.mkv", Sub(3), DateCreated=self.added(24 * 40))
        self.video("d-73h.mkv", Sub(4), DateCreated=self.added(73))
        self.video("e-71h.mkv", Sub(5), DateCreated=self.added(71, "5"))
        self.video("f-10h.mkv", Sub(6), DateCreated=self.added(10))
        self.video("g-1h.mkv", Sub(7), DateCreated=self.added(1, "1234567"))
        self.assertEqual(self.run_once(), 0, self.log)
        downloads = self.osub.downloads()
        self.assertEqual(downloads[:3], [7, 6, 5], self.log)
        self.assertEqual(sorted(downloads[3:5]), [3, 4], self.log)
        self.assertEqual(sorted(downloads[5:]), [1, 2], self.log)

    def test_fecha_ausente_o_ilegible_cuenta_como_antiguo(self):  # T68
        dates = [None, "", "ayer", "2027-99-99T99:99:99.0000000Z", "ñññññññññññññññññññññ",
                 "0001-01-01T00:00:00.0000000Z"]
        items = [self.video("a-sin-fecha.mkv", Sub(1))]
        items += [self.video(f"b{n}.mkv", Sub(n + 2), DateCreated=date)
                  for n, date in enumerate(dates)]
        items.append(self.video("z-nuevo.mkv", Sub(100), DateCreated=self.added(1)))
        self.assertEqual(self.run_once(), 0, self.log)
        self.assertEqual(self.osub.downloads()[:1], [100], self.log)
        self.assertEqual([len(self.uploaded(i)) for i in items], [1] * len(items),
                         self.log)

    def test_lo_antiguo_deja_cinco_descargas_para_lo_nuevo(self):  # T64
        old = [self.video(f"viejo{n:02}.mkv", Sub(n), DateCreated=self.added(24 * 40))
               for n in range(1, 19)]
        for _ in range(2):
            self.assertEqual(self.run_once(), 0, self.log)
            self.now += 600
        self.assertEqual(len(self.osub.downloads()), 15, self.log)
        new = []
        for n in range(101, 107):
            new.append(self.video(f"nuevo{n}.mkv", Sub(n), DateCreated=self.added(1)))
        self.run_once()
        self.assertEqual(len(self.osub.downloads()), 20, self.log)
        self.assertTrue(all(n > 100 for n in self.osub.downloads()[15:]), self.log)
        self.assertEqual(sum(len(self.uploaded(i)) for i in new), 5)
        # Al día siguiente sigue lo pendiente, sin esperas anotadas.
        self.now = self.osub.reset + 60
        self.run_once()
        self.assertEqual([len(self.uploaded(i)) for i in old + new], [1] * 24, self.log)

    def test_con_un_limite_de_cinco_o_menos_lo_antiguo_usa_al_menos_la_mitad(self):  # T64
        for limit in (5, 4, 1):
            with self.subTest(limit=limit):
                self.jf.items.clear()
                self.osub.calls.clear()
                shutil.rmtree(self.state)
                self.state.mkdir()
                self.osub.allowed = self.osub.remaining = limit
                self.osub.reset = self.now + 12 * HOUR
                for n in range(limit + 2):
                    number = limit * 100 + n
                    self.video(f"l{number}.mkv", Sub(number),
                               DateCreated=self.added(24 * 40))
                for _ in range(2):
                    self.run_once()
                    self.now += 600
                used = len(self.osub.downloads())
                self.assertTrue((limit + 1) // 2 <= used <= limit, (used, self.log))

    def test_video_sin_analizar_se_deja_para_la_siguiente_pasada(self):  # T65
        items = [self.video(f"{name}.mkv", Sub(n), DateCreated=self.added(1))
                 for n, name in enumerate(("sin-pistas", "vacio", "sin-video"), 1)]
        analyzed = [item["MediaStreams"] for item in items]
        del items[0]["MediaStreams"]
        items[1]["MediaStreams"] = []
        items[2]["MediaStreams"] = analyzed[2][1:]
        self.assertEqual(self.run_once(), 0, self.log)
        self.assertTrue(self.jf.paths("/Items"), self.log)
        self.assertEqual(self.requests_to_opensubtitles(), 0, self.log)
        self.assertEqual(self.jf.uploads(), [])
        for item, streams in zip(items, analyzed):
            item["MediaStreams"] = streams
        self.now += 600
        self.run_once()
        self.assertEqual([len(self.uploaded(i)) for i in items], [1, 1, 1], self.log)
        self.assertEqual(self.osub.logins, 1)

    def test_video_sin_analizar_no_se_toma_por_un_subtitulo_borrado(self):  # T65
        item = self.video("v.mkv", Sub(1))
        self.run_once()
        self.assertEqual(self.spanish(item), [("spa", None)], self.log)
        analyzed = item["MediaStreams"]
        item["MediaStreams"] = []
        self.now += 600
        self.run_once()
        # Jellyfin termina de analizarlo y el subtítulo sigue ahí; después se pierde
        # al indexarlo de nuevo: hay que reponerlo.
        item["MediaStreams"] = analyzed
        self.now += 600
        self.run_once()
        self.jf.items.remove(item)
        again = self.jf.add_item(item["Path"])
        self.now += 600
        self.run_once()
        self.assertEqual(self.spanish(again), [("spa", None)], self.log)
        self.assertEqual(self.osub.downloads(), [1])

    def test_archivo_que_aun_cambia_se_deja_para_la_siguiente_pasada(self):  # T66
        changing = self.video("a.mkv", Sub(1), DateCreated=self.added(1))
        stable = self.video("b.mkv", Sub(2), DateCreated=self.added(1))
        os.utime(changing["Path"], (self.now - 60, self.now - 60))
        os.utime(stable["Path"], (self.now - 180, self.now - 180))
        self.assertEqual(self.run_once(), 0, self.log)
        self.assertEqual(self.hashes_searched(), [video_hash(stable["Path"])], self.log)
        self.assertEqual(self.osub.downloads(), [2])
        self.assertEqual(self.uploaded(changing), [])
        self.now += 90                  # ya hace 150 s que no cambia
        self.run_once()
        self.assertEqual(self.spanish(changing), [("spa", None)], self.log)

    def assert_idle_pass(self):
        """Una pasada que no molesta a OpenSubtitles y cierra su única sesión."""
        before = self.requests_to_opensubtitles()
        logins = len(self.jf.paths("/Users/AuthenticateByName"))
        logouts = len(self.jf.paths("/Sessions/Logout"))
        self.assertEqual(self.run_once(), 0, self.log)
        self.assertEqual(self.requests_to_opensubtitles(), before, self.log)
        self.assertEqual(
            (len(self.jf.paths("/Users/AuthenticateByName")) - logins,
             len(self.jf.paths("/Sessions/Logout")) - logouts, len(self.jf.tokens)),
            (1, 1, 0), "inicios, cierres y sesiones abiertas")

    def test_pasada_sin_pendientes_no_contacta_con_opensubtitles(self):  # T67
        self.video("a.mkv", streams=[stream()])
        self.video("b.mkv", streams=[stream(external=False)])
        self.assert_idle_pass()
        self.assertEqual(self.requests_to_opensubtitles(), 0)

    def test_150_pasadas_en_espera_no_dejan_sesiones_ni_engordan_el_estado(self):  # T67
        self.video("a.mkv", streams=[stream()])
        self.video("b.mkv")
        self.video("c.mkv", Sub(1, confident=False))
        self.assertEqual(self.run_once(), 0, self.log)
        self.jf.tokens.clear()

        def state():
            files = sorted(str(p.relative_to(self.state)) for p in self.state.rglob("*"))
            return files, (self.state / "state.json").stat().st_size

        self.now += 20
        self.assert_idle_pass()
        files, size = state()
        for _ in range(149):
            self.now += 20
            self.assert_idle_pass()
        self.assertEqual(state()[0], files)
        self.assertLessEqual(state()[1], size + 64)

    def test_mtime_futura_no_aplaza_para_siempre(self):  # T70
        items = {offset: self.video(f"m{n}.mkv", Sub(n))
                 for n, offset in enumerate((DAY, 180, 60, -60, -180), 1)}
        for offset, item in items.items():
            os.utime(item["Path"], (self.now + offset, self.now + offset))
        self.assertEqual(self.run_once(), 0, self.log)
        searched = {offset for offset, item in items.items() if self.searched(item)}
        self.assertEqual(searched, {DAY, 180, -180}, self.log)


# state.json tal como lo escribía la versión anterior a T69: no sabe qué se ha visto.
def state_without_seen(path):
    return json.dumps({
        "version": 1, "quota": {"remaining": None, "reset": 0.0}, "rejected": None,
        "serial": 1, "videos": {str(path): {
            "serial": 1, "size": 131072, "next": 0.0, "rounds": 0, "downloaded": 0,
            "candidates": {}, "failures": {}, "pending": None, "unseen": 0,
            "uploaded": None, "dismissed": False}}})


class VistoPorPrimeraVez(Base):
    """Jellyfin fecha por la creación del archivo: una descarga lenta parece antigua."""

    def old_video(self, name, file_id, **item):
        return self.video(name, Sub(file_id), DateCreated=self.added(24 * 40), **item)

    def fresh_library(self):
        """Biblioteca y estado nuevos; devuelve un vídeo que ya trae subtítulos."""
        self.jf.items.clear()
        self.osub.calls.clear()
        shutil.rmtree(self.state)
        self.state.mkdir()
        return self.old_video(f"presente{self.serial}.mkv", 900 + self.serial,
                              streams=[stream()])

    def lose_subtitles(self, item):
        item["MediaStreams"] = item["MediaStreams"][:2]

    def counts_as_recent(self, item):
        """Quedan 6 descargas: la primera es para algo añadido hace una hora; las 5 de la
        reserva solo las puede usar `item` si cuenta como reciente."""
        file_id = 500 + self.serial
        other = self.video(f"otro{file_id}.mkv", Sub(file_id), DateCreated=self.added(1))
        self.osub.remaining, self.osub.reset = 6, self.now + 12 * HOUR
        self.assertEqual(self.run_once(), 0, self.log)
        self.assertEqual(len(self.uploaded(other)), 1, self.log)
        return bool(self.uploaded(item))

    def test_descarga_lenta_va_antes_que_el_atraso(self):  # T69
        self.osub.remaining, self.osub.reset = 0, START + HOUR
        for n in (1, 2, 3):
            self.old_video(f"a{n}.mkv", n)
        self.run_once()
        self.assertEqual(self.jf.uploads(), [])
        self.now = self.osub.reset + 60
        before = len(self.osub.downloads())
        self.old_video("z-lenta.mkv", 50)
        self.assertEqual(self.run_once(), 0, self.log)
        downloads = self.osub.downloads()[before:]
        self.assertEqual(downloads[:1], [50], self.log)
        self.assertEqual(sorted(downloads), [1, 2, 3, 50], self.log)

    def test_descarga_lenta_puede_usar_la_reserva(self):  # T69
        backlog = [self.old_video(f"a{n:02}.mkv", n) for n in range(1, 19)]
        self.run_once()
        # Primera pasada de todas: el atraso no es nuevo y respeta la reserva.
        self.assertEqual(len(self.osub.downloads()), 15, self.log)
        self.now += 600
        slow = self.old_video("z-lenta.mkv", 50)
        self.run_once()
        self.assertEqual(self.osub.downloads()[15:], [50], self.log)
        self.assertEqual(len(self.uploaded(slow)), 1)
        self.assertEqual(sum(len(self.uploaded(i)) for i in backlog), 15)

    def test_lo_visto_por_primera_vez_es_reciente_solo_72_horas(self):  # T69
        for hours, recent in ((71, True), (73, False)):
            with self.subTest(hours=hours):
                self.fresh_library()
                self.run_once()
                self.osub.remaining, self.osub.reset = 0, self.now + HOUR
                slow = self.old_video(f"lenta{hours}.mkv", hours)
                self.run_once()             # se ve, pero no hay cuota
                self.assertEqual(self.uploaded(slow), [])
                self.now += hours * HOUR
                self.assertEqual(self.counts_as_recent(slow), recent, self.log)

    def test_estado_anterior_sin_este_dato_no_hace_nuevo_el_atraso(self):  # T69
        present = self.old_video("presente.mkv", 900, streams=[stream()])
        (self.state / "state.json").write_text(state_without_seen(present["Path"]))
        backlog = [self.old_video(f"a{n:02}.mkv", n) for n in range(1, 19)]
        self.assertEqual(self.run_once(), 0, self.log)
        self.assertEqual(len(self.osub.downloads()), 15, self.log)
        self.assertEqual(sum(len(self.uploaded(i)) for i in backlog), 15)
        # Desde esa pasada ya se sabe qué había: lo siguiente sí es nuevo.
        self.now += 600
        self.old_video("z-lenta.mkv", 50)
        self.run_once()
        self.assertEqual(self.osub.downloads()[15:], [50], self.log)

    def test_lista_vacia_o_fallida_no_cuenta_como_primera_pasada(self):  # T69
        for case in ("vacía", "fallida"):
            with self.subTest(case):
                self.fresh_library()
                kept, self.jf.items = self.jf.items, []
                self.jf.list_fails = case == "fallida"
                self.run_once()
                self.assertTrue(self.jf.paths("/Items"), self.log)
                self.jf.list_fails = False
                self.jf.items = kept
                self.now += 600
                self.osub.remaining = self.osub.allowed = 20
                self.osub.reset = self.now + 12 * HOUR
                first = 100 if case == "vacía" else 200
                for n in range(first, first + 18):
                    self.old_video(f"v{n}.mkv", n)
                self.run_once()
                self.assertEqual(len(self.osub.downloads()), 15, self.log)
                self.now += DAY

    def test_lo_ya_visto_no_vuelve_a_ser_nuevo(self):  # T69
        for case in ("pierde sus subtítulos", "cambia de identificador",
                     "falta unos días"):
            with self.subTest(case):
                present = self.fresh_library()
                self.run_once()
                if case == "falta unos días":       # un disco USB quitado
                    self.jf.items.remove(present)
                    keep = self.old_video(f"queda{self.serial}.mkv", 800 + self.serial,
                                          streams=[stream()])
                    for _ in range(2):
                        self.now += 10 * DAY
                        self.run_once()
                    self.now += 9 * DAY             # 29 días sin aparecer
                    present = self.jf.add_item(present["Path"],
                                               DateCreated=present["DateCreated"])
                    self.assertIn(keep, self.jf.items)
                else:
                    self.now += DAY
                    if case == "cambia de identificador":
                        self.jf.items.remove(present)
                        present = self.jf.add_item(present["Path"],
                                                   DateCreated=present["DateCreated"])
                    else:
                        self.lose_subtitles(present)
                self.assertFalse(self.counts_as_recent(present), self.log)

    def test_tras_mas_de_30_dias_fuera_vuelve_a_ser_nuevo(self):  # T69
        present = self.fresh_library()
        self.run_once()
        self.jf.items.remove(present)
        self.old_video("queda.mkv", 800, streams=[stream()])
        for days in (15, 15, 2):
            self.now += days * DAY
            self.run_once()
        present = self.jf.add_item(present["Path"], DateCreated=present["DateCreated"])
        self.assertTrue(self.counts_as_recent(present), self.log)


class Reaparece(Base):
    """T71: sale de la lista (un disco USB quitado) y vuelve con el mismo identificador,
    pero Jellyfin ha perdido lo subido."""

    def lose_subtitles(self, item):
        item["MediaStreams"] = item["MediaStreams"][:2]

    def pass_later(self):
        self.now += 600
        self.assertEqual(self.run_once(), 0, self.log)

    def uploaded_videos(self):
        """Uno subido como bueno, otro marcado y un tercero que siempre sigue ahí."""
        self.video("z-queda.mkv", streams=[stream()])
        videos = [(self.video("a.mkv", Sub(1)), [("spa", None)]),
                  (self.video("b.mkv", Sub(2, confident=False)), [("spa", MARK)])]
        self.assertEqual(self.run_once(), 0, self.log)
        self.pass_later()
        for item, expected in videos:
            self.assertEqual(self.spanish(item), expected, self.log)
        return videos

    def test_se_vuelve_a_subir_lo_guardado_sin_buscar_ni_gastar_cuota(self):  # T71
        videos = self.uploaded_videos()
        downloads, searches = self.osub.downloads(), len(self.osub.searches())
        for item, _ in videos:
            self.jf.items.remove(item)
        self.pass_later()
        for item, _ in videos:
            self.lose_subtitles(item)
            self.jf.items.append(item)
        self.pass_later()
        for item, expected in videos:
            with self.subTest(item["Name"]):
                self.assertEqual(self.spanish(item), expected, self.log)
                self.assertEqual(self.uploaded(item)[0], self.uploaded(item)[-1])
        self.assertEqual(self.osub.downloads(), downloads)
        self.assertEqual(len(self.osub.searches()), searches)
        # Repuesto y visto: si ahora alguien lo borra, es a mano.
        self.pass_later()
        uploads = len(self.jf.uploads())
        for item, _ in videos:
            self.lose_subtitles(item)
        self.pass_later()
        self.pass_later()
        self.assertEqual(len(self.jf.uploads()), uploads, self.log)

    def test_si_vuelve_entero_y_despues_se_borra_a_mano_no_se_repone(self):  # T71, T47
        videos = self.uploaded_videos()
        for item, _ in videos:
            self.jf.items.remove(item)
        self.pass_later()
        self.jf.items.extend(item for item, _ in videos)
        self.pass_later()                   # está otra vez, con su subtítulo
        uploads, downloads = len(self.jf.uploads()), self.osub.downloads()
        for item, _ in videos:
            self.lose_subtitles(item)
        self.pass_later()
        self.pass_later()
        self.assertEqual([self.spanish(item) for item, _ in videos], [[], []], self.log)
        self.assertEqual((len(self.jf.uploads()), self.osub.downloads()),
                         (uploads, downloads))

    def test_tras_una_lista_vacia_o_fallida_no_se_toma_por_borrado_a_mano(self):  # T71
        for n, case in enumerate(("vacía", "fallida"), 1):
            with self.subTest(case):
                self.jf.items.clear()
                item = self.video(f"v{n}.mkv", Sub(n))
                self.run_once()
                self.pass_later()
                self.assertEqual(self.spanish(item), [("spa", None)], self.log)
                kept, self.jf.items = self.jf.items, []
                self.jf.list_fails = case == "fallida"
                self.now += 600
                self.run_once()
                self.jf.list_fails, self.jf.items = False, kept
                self.lose_subtitles(item)
                self.pass_later()
                self.assertEqual(self.spanish(item), [("spa", None)], self.log)
                self.assertEqual(self.osub.downloads().count(n), 1)


class FalloDeUnSoloVideo(Base):
    """T73: un error que se repite en un vídeo o una serie no detiene a los demás."""

    def series_queries(self, series_id):
        return [c for c in self.jf.paths("/Items") if series_id in c[2].values()]

    def test_serie_que_no_se_deja_consultar_espera_y_los_demas_siguen(self):  # T73
        series_id = self.jf.new_id()
        self.jf.series[series_id] = {"Id": series_id, "Name": "Serie", "Type": "Series",
                                     "ProviderIds": {"Imdb": "tt0903747"}}
        self.jf.failing_items.add(series_id)
        episodes = [self.video(f"a-serie/e{n}.mkv", Sub(n), kind="Episode",
                               SeriesId=series_id, ParentIndexNumber=1, IndexNumber=n)
                    for n in (1, 2)]
        other = self.video("z.mkv", Sub(9))
        self.run_once()
        self.assertTrue(self.series_queries(series_id), self.log)
        self.assertEqual(self.spanish(other), [("spa", None)], self.log)
        queries = len(self.series_queries(series_id))
        self.now += 600
        self.run_once()
        self.assertEqual(len(self.series_queries(series_id)), queries, self.log)
        self.jf.failing_items.clear()
        self.now += 60 * DAY
        self.run_once()
        self.assertEqual([self.spanish(e) for e in episodes], [[("spa", None)]] * 2,
                         self.log)

    def test_consulta_del_video_que_falla_tras_subir_no_detiene_a_los_demas(self):  # T73
        broken = self.video("a.mkv", Sub(1))
        other = self.video("z.mkv", Sub(2))
        self.jf.failing_items.add(broken["Id"])
        self.run_once()
        self.assertEqual(len(self.uploaded(broken)), 1, self.log)
        self.assertEqual(self.spanish(other), [("spa", None)], self.log)
        self.now += 600
        self.run_once()
        self.assertEqual(len(self.uploaded(broken)), 1, self.log)
        self.assertEqual(sorted(self.osub.downloads()), [1, 2])

    def test_subida_que_siempre_falla_en_un_video_espera_y_los_demas_siguen(self):  # T73
        broken = self.video("a.mkv", Sub(1))
        other = self.video("z.mkv", Sub(2))
        self.jf.failing_uploads.add(broken["Id"])
        self.run_once()
        self.assertEqual(self.spanish(other), [("spa", None)], self.log)
        self.assertEqual(len(self.uploaded(broken)), 1, self.log)
        self.now += 600
        self.run_once()
        self.assertEqual(len(self.uploaded(broken)), 1, self.log)
        self.now += 60 * DAY
        later = self.video("zz.mkv", Sub(3))
        self.run_once()
        self.assertEqual(len(self.uploaded(broken)), 2, self.log)
        self.assertEqual(self.spanish(later), [("spa", None)], self.log)
        self.assertEqual(self.osub.downloads().count(1), 1)


class LimiteDeLaPasada(Base):
    @staticmethod
    def alive(pid):
        try:
            return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] != "Z"
        except OSError:
            return False

    def hung_processes(self):
        """(alineador, su hijo), en cuanto se cuelgan."""
        pids = Path(f"{self.record}.pids")
        limit = time.monotonic() + 5
        while not (pids.exists() and len(pids.read_text().split()) == 2):
            self.assertLess(time.monotonic(), limit, "el alineador no llegó a ejecutarse")
            time.sleep(0.01)
        found = [int(pid) for pid in pids.read_text().split()]

        def stop():                     # solo los de esta prueba, si han quedado vivos
            for pid in found:
                with contextlib.suppress(OSError):
                    if str(self.tmp).encode() in Path(f"/proc/{pid}/cmdline").read_bytes():
                        os.kill(pid, 9)

        self.addCleanup(stop)
        return found

    def test_vencido_el_limite_termina_solo_sin_dejar_procesos_y_la_siguiente_sigue(self):  # T74
        item = self.video("v.mkv", Sub(1))
        hang = Path(f"{self.record}.hang")
        hang.touch()
        process = self.start(PASS_TIMEOUT_MS=1000)
        processes = self.hung_processes()
        try:
            output = process.communicate(timeout=6)[0].decode("utf-8", "replace")
        except subprocess.TimeoutExpired:
            self.fail("la pasada no termina al vencer su límite")
        self.assertNotEqual(process.returncode, 0, output)
        self.assertNotIn("panicked", output)
        limit = time.monotonic() + 3
        while any(map(self.alive, processes)) and time.monotonic() < limit:
            time.sleep(0.02)
        self.assertEqual([self.alive(pid) for pid in processes], [False, False],
                         "quedan vivos (alineador, su hijo)")
        version = json.loads((self.state / "state.json").read_text())["version"]
        self.assertIsInstance(version, int)
        hang.unlink()
        self.now += 60 * DAY
        self.assertEqual(self.run_once(), 0, self.log)
        self.assertEqual(self.spanish(item), [("spa", None)], self.log)
        self.assertEqual(self.osub.downloads(), [1])


# --- S6: lo común a todas las fuentes ----------------------------------------
# Nada de aquí nombra una fuente: se recorre self.sources, en su orden.


class VariasFuentes(Base):
    def consulted(self):
        """Nombres de las fuentes contactadas, en el orden de su primera petición."""
        names = [source.name for server in self.journal for source in self.sources
                 if server in source.servers]
        return list(dict.fromkeys(names))

    def test_se_para_en_la_primera_fuente_que_da_uno_fiable(self):  # T76
        for first, previous in itertools.product(range(len(self.sources)),
                                                 ("sin nada", "no fiable")):
            with self.subTest(fiable=self.sources[first].name, anteriores=previous):
                self.jf.items.clear()
                self.journal.clear()
                item = self.film(f"{first}-{previous}.mkv")
                base = 100 * first + (50 if previous == "no fiable" else 0)
                for n, source in enumerate(self.sources):
                    if n >= first:
                        source.offer(item, Sub(base + n + 1))
                    elif previous == "no fiable":
                        source.offer(item, Sub(base + n + 1, confident=False))
                self.assertEqual(self.run_once(), 0, self.log)
                self.assertEqual(self.spanish(item), [("spa", None)], self.log)
                self.assertIn(f"Canción número {base + first + 1}\n",
                              self.uploaded(item)[-1][1])
                self.assertEqual(self.consulted(),
                                 [s.name for s in self.sources[:first + 1]], self.log)
                self.now += HOUR

    def test_como_mucho_tres_descargas_por_video_y_fuente(self):  # T76
        item = self.film("v.mkv")
        for n, source in enumerate(self.sources):
            source.offer(item, *(Sub(100 * n + i, confident=False) for i in range(1, 6)))
        self.run_once()
        self.assertEqual([len(s.downloads()) for s in self.sources],
                         [3] * len(self.sources), self.log)

    def test_el_mismo_contenido_de_varias_entradas_o_fuentes_se_alinea_una_vez(self):  # T80
        first, *rest = self.sources
        item = self.film("v.mkv")
        sub = Sub(1, confident=False)
        dressed = b"\xef\xbb\xbf" + sub.content.replace(b"\n", b"\r\n")
        first.offer(item, sub, Sub(2, content=sub.content))
        for n, source in enumerate(rest):
            source.offer(item, Sub(3 + n, content=dressed))
        self.run_once()
        self.assertEqual(sum(len(s.downloads()) for s in self.sources),
                         2 + len(rest), self.log)
        self.assertEqual(len(self.aligned()), 1, self.log)
        self.assertEqual(len(self.jf.uploads()), 1, self.log)

    def test_el_contenido_ya_visto_no_se_alinea_en_una_busqueda_posterior(self):  # T80
        item = self.film("v.mkv")
        sub = Sub(1, confident=False)
        self.sources[0].offer(item, sub)
        self.run_once()
        self.assertEqual((self.sources[0].downloads(), len(self.aligned())), ([1], 1),
                         self.log)
        self.sources[-1].offer(item, Sub(2, content=sub.content))
        self.now += 60 * DAY
        self.run_once()
        self.assertEqual(self.sources[-1].downloads(), [2], self.log)
        self.assertEqual(len(self.aligned()), 1, self.log)

    def test_una_fuente_caida_se_pausa_una_hora_y_no_impide_usar_las_demas(self):  # T83
        for n, broken in enumerate(self.sources):
            with self.subTest(caida=broken.name):
                self.jf.items.clear()
                healthy = [s for s in self.sources if s is not broken]
                broken.break_down()
                before = broken.requests()
                # El más nuevo: llega antes a la fuente que falla.
                only = self.film(f"{n}a.mkv", DateCreated=self.added(1))
                broken.offer(only, Sub(100 * n + 1))
                items = []
                for i, source in enumerate(healthy):
                    items.append(self.film(f"{n}b{i}.mkv", DateCreated=self.added(2)))
                    source.offer(items[-1], Sub(100 * n + 10 + i))
                self.run_once()
                self.assertGreater(broken.requests(), before, self.log)
                self.assertEqual([self.spanish(i) for i in items],
                                 [[("spa", None)]] * len(items), self.log)
                requests = broken.requests()
                broken.repair()                 # vuelve, pero la pausa dura una hora
                self.now += 30 * 60
                early = self.film(f"{n}c.mkv", DateCreated=self.added(0))
                healthy[0].offer(early, Sub(100 * n + 20))
                self.run_once()
                self.assertEqual(broken.requests(), requests, self.log)
                self.assertEqual(self.spanish(early), [("spa", None)], self.log)
                self.now += 31 * 60
                later = self.film(f"{n}d.mkv", DateCreated=self.added(0))
                broken.offer(later, Sub(100 * n + 30))
                self.run_once()
                self.assertEqual(self.spanish(later), [("spa", None)], self.log)
                self.now += 2 * HOUR

    def test_con_todas_caidas_no_cuenta_contra_el_video(self):  # T83
        item = self.film("v.mkv")
        self.sources[0].offer(item, Sub(1))
        for _ in range(4):
            for source in self.sources:
                source.break_down()
            self.run_once()
            self.assertEqual(self.uploaded(item), [])
            self.now += 2 * HOUR
        for source in self.sources:
            source.repair()
        self.run_once()
        self.assertEqual(self.spanish(item), [("spa", None)], self.log)

    def test_sin_ninguno_fiable_sube_marcado_el_mejor_de_todas(self):  # T84
        for best in self.sources:
            with self.subTest(mejor=best.name):
                item = self.film(f"{best.name}.mkv")
                for source in self.sources:
                    # El mismo identificador en dos fuentes no es el mismo subtítulo.
                    source.offer(item, Sub(
                        7 + len(self.jf.items), False, 0.7 if source is best else 0.3,
                        text=f"De {source.name} para {best.name}"))
                self.assertEqual(self.run_once(), 0, self.log)
                [(body, text)] = self.uploaded(item)
                self.assertEqual(body["Language"], f"spa.{MARK}")
                self.assertIn(f"De {best.name} para", text)

    def test_un_marcado_se_mejora_despues_con_cualquier_fuente(self):  # T84
        pairs = itertools.permutations(self.sources, 2)
        for n, (before, after) in enumerate(pairs, 1):
            with self.subTest(marcado=before.name, mejora=after.name):
                self.jf.items.clear()
                item = self.film(f"v{n}.mkv")
                before.offer(item, Sub(100 * n + 1, confident=False, score=0.5))
                self.run_once()
                self.assertEqual(self.spanish(item), [("spa", MARK)], self.log)
                after.offer(item, Sub(100 * n + 2))
                self.now += 60 * DAY
                self.assertEqual(self.run_once(), 0, self.log)
                body, text = self.uploaded(item)[-1]
                self.assertEqual(body["Language"], "spa", self.log)
                self.assertIn(f"Canción número {100 * n + 2}", text)

    def test_estado_con_una_fuente_desconocida_se_lee_y_respeta_lo_subido(self):  # T87
        state = self.state / "state.json"
        for n, gone in enumerate(self.sources):
            with self.subTest(desconocida=gone.name):
                self.jf.items.clear()
                shutil.rmtree(self.state)
                self.state.mkdir()
                good = self.film(f"{n}a.mkv", DateCreated=self.added(1))
                poor = self.film(f"{n}b.mkv", DateCreated=self.added(2))
                gone.offer(good, Sub(100 * n + 1))
                gone.offer(poor, Sub(100 * n + 2, confident=False))
                self.assertEqual(self.run_once(), 0, self.log)
                self.now += 600
                # Además, una pausa de esa fuente.
                gone.break_down()
                self.film(f"{n}c.mkv", DateCreated=self.added(0))
                self.run_once()
                gone.repair()
                self.assertEqual([self.spanish(good), self.spanish(poor)],
                                 [[("spa", None)], [("spa", MARK)]], self.log)
                saved = state.read_text()
                self.assertIn(gone.name, saved, "el estado no nombra la fuente")
                state.write_text(saved.replace(gone.name, "fuente-retirada"))

                self.log.clear()
                self.now += 60 * DAY
                other = next(s for s in self.sources if s is not gone)
                new = self.film(f"{n}d.mkv")
                other.offer(new, Sub(100 * n + 3))
                uploads = [len(self.uploaded(i)) for i in (good, poor)]
                self.assertEqual(self.run_once(), 0, self.log)
                # Apartado, no descargaría nada en esta pasada.
                self.assertEqual(self.spanish(new), [("spa", None)], self.log)
                self.assertNotIn("state.json", "\n".join(self.log))
                self.assertEqual([len(self.uploaded(i)) for i in (good, poor)], uploads,
                                 self.log)
                # Borrado a mano: sigue sin reponerse.
                del good["MediaStreams"][2:]
                for _ in range(2):
                    self.now += 60 * DAY
                    self.assertEqual(self.run_once(), 0, self.log)
                self.assertEqual(self.spanish(good), [], self.log)
                self.assertEqual([len(self.uploaded(i)) for i in (good, poor)], uploads,
                                 self.log)
                self.now += 60 * DAY


# --- S6: fuente Stremio (y cómo convive con OpenSubtitles.com) ---------------


class SinCuentaDeOpenSubtitles(Base):
    def test_sin_cuenta_funciona_entero_con_stremio_y_no_avisa_cada_vez(self):  # T75
        for n, case in enumerate(("ausente", "vacío"), 1):
            with self.subTest(case):
                self.without_account()
                if case == "vacío":
                    self.write_secret("os.json", "")
                self.jf.items.clear()
                found = self.film(f"{n}a.mkv", Sub(1000 + n))
                nothing = self.film(f"{n}b.mkv")
                unknown = self.video(f"{n}c.mkv", Sub(n))
                self.assertEqual(self.run_once(), 0, self.log)
                self.assertEqual(self.spanish(found), [("spa", None)], self.log)
                self.assertEqual([self.spanish(i) for i in (nothing, unknown)], [[], []])
                for _ in range(2):
                    self.now += 60 * DAY
                    self.log.clear()
                    self.assertEqual(self.run_once(), 0, self.log)
                    output = "\n".join(self.log)
                    self.assertNotIn(str(self.secrets / "os.json"), output)
                    self.assertNotIn("credencial", output.lower())
                self.assertEqual((self.osub.calls, self.files.calls), ([], []), self.log)

    def test_sin_cuenta_tambien_son_como_mucho_tres_descargas(self):  # T76
        self.without_account()
        self.film("v.mkv", *(Sub(n, confident=False) for n in range(1001, 1006)))
        self.run_once()
        self.assertEqual(len(self.stremio.downloads()), 3, self.log)

    def test_las_peticiones_a_stremio_no_llevan_credenciales(self):  # T76
        item = self.film("v.mkv", Sub(1001))
        self.run_once()
        self.assertEqual(self.spanish(item), [("spa", None)], self.log)
        headers = str([c[3] for c in self.stremio.calls + self.sfiles.calls])
        for secret in ("authorization", "api-key", "SECRET"):
            self.assertNotIn(secret, headers)

    def test_caida_sin_cuenta_no_cuenta_contra_el_video(self):  # T83
        self.without_account()
        item = self.film("v.mkv", Sub(1001))
        self.stremio.break_down()
        for _ in range(4):
            self.run_once()
            self.assertEqual(self.uploaded(item), [])
            self.now += 2 * HOUR
        self.stremio.repair()
        self.run_once()
        self.assertEqual(self.spanish(item), [("spa", None)], self.log)


class Identificadores(Base):
    def episode(self, name, series_imdb, season, number, **item):
        series_id = self.jf.new_id()
        self.jf.series[series_id] = {
            "Id": series_id, "Name": "Serie", "Type": "Series",
            "ProviderIds": {"Imdb": series_imdb} if series_imdb else {"Tmdb": "1400"}}
        return self.video(name, kind="Episode", SeriesId=series_id,
                          ParentIndexNumber=season, IndexNumber=number, **item)

    def test_pelicula_por_imdb_y_episodio_por_imdb_de_la_serie(self):  # T77
        self.without_account()
        film = self.video("peli.mkv", providers={"Imdb": "tt0111161", "Tmdb": "278"})
        self.stremio.add("movie/tt0111161", Sub(1001))
        # El id propio del episodio no es el que vale.
        episode = self.episode("serie/e.mkv", "tt0098904", 9, 2,
                               providers={"Imdb": "tt0697784"})
        self.stremio.add("series/tt0098904:9:2", Sub(1002))
        special = self.episode("serie/s.mkv", "tt0098904", 0, 3)
        self.stremio.add("series/tt0098904:0:3", Sub(1003))
        self.assertEqual(self.run_once(), 0, self.log)
        self.assertEqual(sorted(self.stremio.searches()),
                         ["movie/tt0111161", "series/tt0098904:0:3",
                          "series/tt0098904:9:2"], self.log)
        for item, file_id in ((film, 1001), (episode, 1002), (special, 1003)):
            with self.subTest(item["Name"]):
                self.assertEqual(self.spanish(item), [("spa", None)], self.log)
                self.assertIn(f"Canción número {file_id}", self.uploaded(item)[-1][1])

    def test_sin_imdb_no_se_pregunta_a_stremio_y_se_pasa_a_opensubtitles(self):  # T77
        items = [
            self.video("a.mkv", Sub(1)),
            self.video("b.mkv", Sub(2), providers={"Tmdb": "603"}),
            self.video("c.mkv", Sub(3), providers={"Imdb": "tt1/../../fuera?x="}),
            self.video("d.mkv", Sub(4), providers={"Imdb": ""}),
            self.episode("e/e1.mkv", None, 1, 1),
            self.episode("e/e2.mkv", "tt0903747", None, None),
        ]
        self.osub.add(video_hash(items[4]["Path"]), Sub(5))
        self.osub.add(video_hash(items[5]["Path"]), Sub(6))
        self.assertEqual(self.run_once(), 0, self.log)
        self.assertEqual(self.stremio.calls, [], self.log)
        self.assertEqual([self.spanish(i) for i in items], [[("spa", None)]] * 6,
                         self.log)

    def test_sin_imdb_ni_cuenta_no_es_un_error(self):  # T77
        self.without_account()
        self.video("a.mkv")
        self.episode("e/e1.mkv", None, 1, 1)
        self.assertEqual(self.run_once(), 0, self.log)
        self.assertEqual(self.network(), self.jf.calls, self.log)
        self.assertEqual(self.jf.uploads(), [])


class RespuestaDeStremio(Base):
    def raw(self, file_id, without=(), **fields):
        """Una entrada cruda que, si se usara, bajaría el archivo `file_id`."""
        self.sfiles.files[file_id] = Sub(file_id).content
        entry = self.stremio.entry(Sub(file_id, **fields), "movie/x")
        return {k: v for k, v in entry.items() if k not in without}

    def test_solo_usa_entradas_en_espanol(self):  # T78
        self.without_account()
        good = [self.film(f"si{n}.mkv", Sub(1000 + n, lang=lang))
                for n, lang in enumerate(("spa", "es", "es-419", "spa-MX"))]
        bad = [self.film(f"no{n}.mkv", Sub(2000 + n, lang=lang))
               for n, lang in enumerate(("eng", "por", "pob", "ita", ""))]
        self.assertEqual(self.run_once(), 0, self.log)
        self.assertEqual([self.spanish(i) for i in good], [[("spa", None)]] * len(good),
                         self.log)
        self.assertEqual([self.spanish(i) for i in bad], [[]] * len(bad), self.log)
        self.assertEqual(sorted(self.stremio.downloads()), [1000, 1001, 1002, 1003])

    def test_ignora_entradas_incompletas_o_con_tipos_raros(self):  # T78
        self.without_account()
        junk = [None, "spa", 5, [], {},
                self.raw(1, without=("url",)), self.raw(2, without=("lang",)),
                self.raw(3, without=("id",)), self.raw(4, url=12),
                self.raw(5, url=None), self.raw(6, lang=["spa"]),
                self.raw(7, lang=None), self.raw(8, id={"n": 8})]
        item = self.film("v.mkv", *junk, Sub(1001))
        self.assertEqual(self.run_once(), 0, self.log)
        self.assertEqual(self.stremio.downloads(), [1001], self.log)
        self.assertEqual(self.spanish(item), [("spa", None)], self.log)

    def test_respuesta_sin_lista_de_subtitulos_no_impide_usar_la_otra_fuente(self):  # T78
        for n, body in enumerate((b"[]", b"{}", b'{"subtitles": null}',
                                  b'{"subtitles": {"a": 1}}'), 1):
            with self.subTest(body):
                self.stremio.fault = body
                item = self.film(f"v{n}.mkv", os=[Sub(n)], DateCreated=self.added(1))
                self.run_once()
                self.assertTrue(self.stremio.calls, self.log)
                self.assertEqual(self.spanish(item), [("spa", None)], self.log)
                self.now += 2 * HOUR

    def test_un_id_repetido_se_descarga_una_vez(self):  # T78
        self.without_account()
        self.film("v.mkv", Sub(1001, confident=False), self.raw(1002, id="1001"))
        self.run_once()
        self.assertEqual(self.stremio.downloads(), [1001], self.log)

    def test_ignora_las_entradas_de_otro_episodio(self):  # T78
        self.without_account()
        series_id = self.jf.new_id()
        self.jf.series[series_id] = {"Id": series_id, "Name": "Serie", "Type": "Series",
                                     "ProviderIds": {"Imdb": "tt0098904"}}
        item = self.video("e.mkv", kind="Episode", SeriesId=series_id,
                          ParentIndexNumber=9, IndexNumber=2)
        self.stremio.add("series/tt0098904:9:2", Sub(1001, episode=3),
                         Sub(1002, season=8), Sub(1003))
        self.assertEqual(self.run_once(), 0, self.log)
        self.assertEqual(self.stremio.downloads(), [1003], self.log)
        self.assertEqual(self.spanish(item), [("spa", None)], self.log)

    def test_antes_los_del_mismo_grupo_y_luego_los_del_mismo_formato(self):  # T79
        self.without_account()
        entries = [(1001, "Otro", "HDTV"), (1002, "Otro", "BluRay"),
                   (1003, "SiNNERS", "HDTV"), (1004, "SiNNERS", "BluRay")]
        item = self.film("Peli.2001.1080p.BluRay.x264-SiNNERS.mkv",
                         *(Sub(n, confident=False, releaseGroup=group, releaseFormat=kind)
                           for n, group, kind in entries))
        self.run_once()
        self.assertEqual(self.stremio.downloads(), [1004, 1003, 1002], self.log)
        # Parecerse al archivo no lo da por sincronizado.
        self.assertEqual(self.spanish(item), [("spa", MARK)], self.log)

    def test_sin_coincidencias_se_respeta_el_orden_del_servicio(self):  # T79
        self.without_account()
        # Un grupo o formato vacío o ausente no coincide con nada.
        empty = Sub(1009, confident=False, releaseGroup="", releaseFormat="")
        absent = self.raw(1003, confident=False,
                          without=("releaseGroup", "releaseFormat"))
        self.film("Peli.2001.1080p.WEB-DL.x264-GRUPO.mkv", empty, absent,
                  Sub(1001, confident=False),
                  Sub(1002, confident=False, releaseFormat="WEB-DL"))
        self.sfiles.files[1003] = Sub(1003, confident=False).content
        self.run_once()
        self.assertEqual(self.stremio.downloads(), [1002, 1009, 1003], self.log)


class EnlacesDeStremio(Base):
    def setUp(self):
        super().setUp()
        self.without_account()
        self.other = Server()
        self.addCleanup(self.other.stop)

    def nothing_usable(self, item):
        self.assertEqual(self.other.calls, [])
        self.assertEqual(self.aligned(), [])
        self.assertEqual(self.uploaded(item), [])

    def test_rechaza_otros_equipos_http_y_rutas_locales(self):  # T81
        here = f"{self.sfiles.url}/file/"
        port = self.sfiles.server_port
        cases = [(here + "{}", {"ALLOWED_HOSTS": None}),     # dominios de producción
                 (here + "{}", {"ALLOW_HTTP": None}),
                 (f"http://localhost:{port}/file/{{}}", {}),
                 ((self.secrets / "cuenta.json").as_uri(), {}),
                 (f"http://127.0.0.1@localhost:{port}/file/{{}}", {})]
        for n, (link, hooks) in enumerate(cases, 1001):
            with self.subTest(link, **hooks):
                self.jf.items.clear()
                self.stremio.calls.clear()
                self.stremio.link = lambda file_id, link=link: link.format(file_id)
                item = self.film(f"v{n}.mkv", Sub(n))
                self.run_once(**hooks)
                self.assertTrue(self.stremio.calls, self.log)
                self.assertEqual(self.sfiles.calls, [])
                self.nothing_usable(item)
                self.now += 60 * DAY

    def test_no_sigue_redirecciones_a_otro_sitio(self):  # T81
        with self.subTest("descarga"):
            self.sfiles.location = self.other.url
            item = self.film("a.mkv", Sub(1001))
            self.run_once()
            self.assertEqual(self.stremio.downloads(), [1001], self.log)
            self.nothing_usable(item)
        with self.subTest("búsqueda"):
            self.now += 60 * DAY
            self.jf.items.clear()
            self.stremio.calls.clear()
            item = self.film("b.mkv", Sub(1002))
            location = [("Location", f"{self.other.url}/subtitles/movie/tt1.json")]
            self.stremio.route = lambda h, *_: h.reply(302, headers=location)
            self.run_once()
            self.assertTrue(self.stremio.calls, self.log)
            self.nothing_usable(item)

    def test_corta_las_respuestas_demasiado_grandes(self):  # T81
        huge = b"1\n00:00:01,000 --> 00:00:02,000\n" + b"x" * 400_000 + b"\n"
        for n, mode in enumerate((None, "nolength"), 1001):
            with self.subTest("descarga", mode=mode):
                self.jf.items.clear()
                self.sfiles.mode = mode
                item = self.film(f"v{n}.mkv", Sub(n, content=huge))
                self.run_once(MAX_RESPONSE_BYTES=100_000)
                self.assertEqual(self.stremio.downloads()[-1:], [n], self.log)
                self.nothing_usable(item)
                self.now += 60 * DAY
        with self.subTest("búsqueda"):
            self.jf.items.clear()
            self.sfiles.mode = None
            self.sfiles.calls.clear()
            self.stremio.calls.clear()
            item = self.film("w.mkv", Sub(1003), Sub(1004, releaseGroup="x" * 400_000))
            self.run_once(MAX_RESPONSE_BYTES=100_000)
            self.assertTrue(self.stremio.calls, self.log)
            self.assertEqual(self.sfiles.calls, [])
            self.nothing_usable(item)

    def test_servidor_mudo_o_a_goteo_no_cuelga_la_pasada(self):  # T81
        for n, where in enumerate(("mute", "drip", "archivo"), 1001):
            with self.subTest(where):
                self.jf.items.clear()
                self.stremio.calls.clear()
                self.stremio.fault = None if where == "archivo" else where
                self.sfiles.mode = "drip" if where == "archivo" else None
                item = self.film(f"{where}.mkv", Sub(n))
                began = time.monotonic()
                self.run_once(TIMEOUT_MS=250, DEADLINE_MS=350)
                self.assertLess(time.monotonic() - began, 4)
                self.assertTrue(self.stremio.calls, self.log)
                self.nothing_usable(item)
                self.now += 60 * DAY


class CortesiaConStremio(Base):
    def setUp(self):
        super().setUp()
        self.without_account()

    def films(self, prefix, count, first_id, **item):
        return [self.film(f"{prefix}{n:02}.mkv", Sub(first_id + n), **item)
                for n in range(count)]

    def done(self, items):
        return sum(self.spanish(i) == [("spa", None)] for i in items)

    def test_ciento_cincuenta_descargas_al_dia_con_diez_reservadas_para_lo_nuevo(self):  # T82
        old = self.films("viejo", 143, 1000)
        self.assertEqual(self.run_once(), 0, self.log)
        self.assertEqual((len(self.sfiles.calls), self.done(old)), (140, 140),
                         self.log[-5:])
        times = [c[5] for c in self.sfiles.calls]
        self.assertGreaterEqual(min(b - a for a, b in zip(times, times[1:])), 0.999,
                                "menos de 1 s entre descargas")
        # Lo recordado entre pasadas: lo nuevo gasta las diez que quedaban y no más.
        self.now += 600
        new = self.films("nuevo", 12, 2000, DateCreated=self.added(0))
        self.assertEqual(self.run_once(), 0, self.log)
        self.assertEqual((len(self.sfiles.calls), self.done(new), self.done(old)),
                         (150, 10, 140), self.log[-5:])
        self.now += HOUR
        self.run_once()
        self.assertEqual(len(self.sfiles.calls), 150, self.log[-5:])
        self.now = START + 25 * HOUR
        self.assertEqual(self.run_once(), 0, self.log)
        self.assertEqual((self.done(old), self.done(new)), (143, 12), self.log[-5:])

    def test_429_en_una_descarga_pausa_la_fuente(self):  # T82
        for n, fault in enumerate(((429, 2 * HOUR), 429)):
            with self.subTest(fault=fault):
                self.jf.items.clear()
                self.sfiles.calls.clear()
                self.sfiles.faults = [fault] * 20
                items = self.films(f"v{n}-", 2, 1000 + 10 * n)
                self.run_once()
                self.assertTrue(self.sfiles.calls, self.log)
                self.assertEqual(len({c[1] for c in self.sfiles.calls}), 1, self.log)
                requests = len(self.sfiles.calls)
                self.sfiles.faults = []
                # Con Retry-After, no antes de lo que pide.
                self.now += 90 * 60 if isinstance(fault, tuple) else 600
                self.run_once()
                self.assertEqual(len(self.sfiles.calls), requests, self.log)
                self.now += 60 * DAY
                self.run_once()
                self.assertEqual(self.done(items), 2, self.log)

    def test_retry_after_en_una_busqueda_pausa_la_fuente(self):  # T82
        self.stremio.search_faults = [(429, 2 * HOUR)]
        items = self.films("v", 2, 1000)
        self.run_once()
        self.assertEqual(len(self.stremio.calls), 1, self.log)
        self.now += 90 * 60
        self.run_once()
        self.assertEqual(len(self.stremio.calls), 1, self.log)
        self.now += DAY
        self.run_once()
        self.assertEqual(self.done(items), 2, self.log)


class StremioCaido(Base):
    def test_cada_forma_de_fallar_la_pausa_y_se_usa_opensubtitles(self):  # T83
        cases = (("500", 500), ("corte", "drop"), ("html", b"<html>"),
                 ("descarga", None))
        for n, (case, fault) in enumerate(cases):
            with self.subTest(case):
                self.jf.items.clear()
                self.stremio.calls.clear()
                self.stremio.fault = fault
                self.sfiles.faults = [503] * 20 if case == "descarga" else []
                items = [self.film(f"{case}-{i}.mkv", Sub(1000 + 10 * n + i),
                                   os=[Sub(1 + 10 * n + i)], DateCreated=self.added(1))
                         for i in (0, 1)]
                self.run_once()
                self.assertEqual([self.spanish(i) for i in items],
                                 [[("spa", None)]] * 2, self.log)
                # Con el primer fallo ya no se pregunta por el segundo.
                self.assertEqual(len(set(self.stremio.searches())), 1, self.log)
                self.stremio.fault, self.sfiles.faults = None, []
                self.now += 2 * HOUR

    def test_contrasena_rechazada_en_opensubtitles_no_impide_usar_stremio(self):  # T83
        self.osub.password = "la-nueva"
        self.film("a.mkv", os=[Sub(1)], DateCreated=self.added(1))
        item = self.film("b.mkv", Sub(1001), DateCreated=self.added(2))
        self.run_once()
        self.assertTrue(self.osub.paths("/api/v1/login"), self.log)
        self.assertEqual(self.spanish(item), [("spa", None)], self.log)
        self.now += 600
        later = self.film("c.mkv", Sub(1002), DateCreated=self.added(0))
        self.run_once()
        self.assertEqual(self.spanish(later), [("spa", None)], self.log)
        self.assertEqual(len(self.osub.paths("/api/v1/login")), 1, self.log)


class CuotaDeCadaFuente(Base):
    def test_las_descargas_de_stremio_no_gastan_cuota_ni_reserva(self):  # T85
        self.osub.remaining = 6             # lo antiguo solo puede gastar una
        items = [self.film(f"v{n}.mkv",
                           *(Sub(1000 + 10 * n + i, confident=False) for i in range(3)),
                           os=[Sub(n)]) for n in (1, 2, 3)]
        self.assertEqual(self.run_once(), 0, self.log)
        self.assertEqual((len(self.stremio.downloads()), len(self.osub.downloads())),
                         (9, 1), self.log)
        self.now += 600
        for n in (4, 5):
            items.append(self.film(f"v{n}.mkv", os=[Sub(n)], DateCreated=self.added(0)))
        self.run_once()
        self.assertEqual([self.spanish(i) for i in items[-2:]], [[("spa", None)]] * 2,
                         self.log)

    def test_sin_cuota_en_opensubtitles_stremio_sigue(self):  # T85
        self.osub.remaining = 0
        self.film("a.mkv", os=[Sub(1)], DateCreated=self.added(1))
        item = self.film("b.mkv", Sub(1001), DateCreated=self.added(2))
        self.run_once()
        self.assertEqual(self.osub.downloads(), [1], self.log)
        self.assertEqual(self.spanish(item), [("spa", None)], self.log)
        self.now += 600
        later = self.film("c.mkv", Sub(1002))
        self.run_once()
        self.assertEqual(self.spanish(later), [("spa", None)], self.log)


# --- S7: correcciones de la revisión, lo común a todas las fuentes ------------

# Fallos de una descarga que no dicen nada del archivo: pausan la fuente.
PASSING_FAILURES = (401, 403, 408, 429, 302, 502, 503, 504, "drop")


class EnBlanco(Base):
    def fresh(self):
        """Otro caso desde cero: sin vídeos, sin estado y con las fuentes sanas."""
        self.jf.items.clear()
        shutil.rmtree(self.state)
        self.state.mkdir()
        self.now += 60 * DAY
        for source in self.sources:
            source.repair()
            source.files.fault, source.files.faults = None, []
            source.files.bad = {}
            for server in source.servers:
                server.calls.clear()

    def with_account(self):
        """La de OpenSubtitles.com, por si un caso anterior la quitó."""
        self.write_secret("os.json", json.dumps(
            {"username": "usuario", "password": OS_PASSWORD, "api_key": API_KEY}))

    def later(self, seconds):
        self.now += seconds
        self.run_once()


class DescargasQueFallan(EnBlanco):
    def test_un_fallo_pasajero_no_descarta_el_candidato(self):  # T88
        for n, (source, fault) in enumerate(
                itertools.product(self.sources, PASSING_FAILURES), 1):
            with self.subTest(source.name, fallo=fault):
                self.fresh()
                item = self.film(f"v{n}.mkv")
                source.offer(item, Sub(n))
                source.files.fault = fault
                self.run_once()
                self.assertTrue(source.files.calls, self.log)
                self.assertEqual(self.uploaded(item), [])
                source.files.fault = None
                self.later(60 * DAY)
                self.assertEqual(self.spanish(item), [("spa", None)], self.log[-4:])

    def test_se_descarta_al_fallar_en_tres_pasadas_distintas(self):  # T88
        for n, (source, failures) in enumerate(
                itertools.product(self.sources, (2, 3)), 1):
            with self.subTest(source.name, pasadas=failures):
                self.fresh()
                item = self.film(f"v{n}.mkv")
                source.offer(item, Sub(n))
                source.files.fault = 403
                for _ in range(failures):
                    self.later(60 * DAY)
                source.files.fault = None
                requests = len(source.files.calls)
                self.later(60 * DAY)
                if failures == 2:
                    self.assertEqual(self.spanish(item), [("spa", None)], self.log[-4:])
                else:
                    self.assertEqual(len(source.files.calls), requests, self.log[-4:])
                    self.assertEqual(self.uploaded(item), [])

    def test_pausa_la_fuente_una_hora_o_lo_que_pida(self):  # T88
        cases = ((403, 30 * 60, 31 * 60), ((429, 3 * HOUR), 2 * HOUR, HOUR + 60))
        for n, (source, (fault, paused, rest)) in enumerate(
                itertools.product(self.sources, cases)):
            with self.subTest(source.name, fallo=fault):
                self.fresh()

                def film(letter, i):
                    item = self.film(f"{n}{letter}.mkv", DateCreated=self.added(i))
                    source.offer(item, Sub(10 * n + i + 1))
                    return item

                film("a", 1), film("b", 2)
                source.files.fault = fault
                self.run_once()
                self.assertEqual(len({c[1] for c in source.files.calls}), 1, self.log)
                source.files.fault = None
                requests = source.requests()
                self.now += paused
                film("c", 3)
                self.run_once()
                self.assertEqual(source.requests(), requests, self.log[-4:])
                self.now += rest
                item = film("d", 0)
                self.run_once()
                self.assertEqual(self.spanish(item), [("spa", None)], self.log[-4:])

    def test_404_410_y_otros_4xx_descartan_ya_el_candidato(self):  # T88
        for n, (source, status) in enumerate(
                itertools.product(self.sources, (400, 404, 410, 451))):
            with self.subTest(source.name, estado=status):
                self.fresh()
                item = self.film(f"v{n}.mkv")
                source.offer(item, Sub(10 * n + 1, confident=False), Sub(10 * n + 2))
                source.files.faults = [status]
                self.run_once()
                self.later(60 * DAY)
                self.assertEqual(self.spanish(item), [("spa", None)], self.log[-4:])
                self.assertEqual(len(source.files.calls), 2, self.log[-4:])

    def test_un_429_no_se_reintenta_en_la_misma_pasada(self):  # T90
        for n, source in enumerate(self.sources, 1):
            with self.subTest(source.name):
                self.fresh()
                source.offer(self.film(f"v{n}.mkv"), Sub(n))
                source.files.fault = 429
                self.run_once()
                self.assertEqual(len(source.files.calls), 1, self.log)


class TopeQueCambia(EnBlanco):
    def test_un_tope_distinto_cuenta_desde_el_momento_conservando_lo_gastado(self):  # T108
        state = self.state / "state.json"
        for n, (allowed, remaining, left) in enumerate((
                (60, 0, 90), (60, 20, 110), (300, 200, 50), (300, 20, 0))):
            with self.subTest(antes=allowed, quedaban=remaining):
                self.fresh()
                self.without_account()
                self.film(f"primero{n}.mkv", Sub(1000), DateCreated=self.added(0))
                self.run_once()
                saved = json.loads(state.read_text())
                saved["sources"]["stremio"]["quota"].update(
                    allowed=allowed, remaining=remaining)
                state.write_text(json.dumps(saved))
                self.sfiles.calls.clear()
                for i in range(115):
                    self.film(f"nuevo{n}-{i:03}.mkv", Sub(2000 + i), DateCreated=self.added(0))
                for _ in range(2):              # la segunda no vuelve a sumar la diferencia
                    self.now += 600
                    self.run_once()
                    self.assertEqual(len(self.sfiles.calls), left, self.log[-4:])


class VideoQueFallaSiempre(EnBlanco):
    def test_no_bloquea_a_los_demas_y_al_responder_se_olvida(self):  # T89
        for n, source in enumerate(self.sources):
            with self.subTest(source.name):
                self.fresh()
                self.with_account()
                bad, found, missing = (
                    source.only_video(self, f"{letter}{n}.mkv",
                                      DateCreated=self.added(i))
                    for i, letter in enumerate("ayz", 1))
                source.offer(found, Sub(n + 1))
                source.break_video(bad)
                self.run_once()
                self.assertTrue(source.searches_for(bad), self.log)
                # La fuente se pausa igual.
                requests = source.requests()
                self.later(600)
                self.assertEqual(source.requests(), requests, self.log)
                self.later(2 * HOUR)
                self.assertEqual(self.spanish(found), [("spa", None)], self.log[-6:])
                self.assertTrue(source.searches_for(missing), self.log[-6:])
                self.assertEqual(self.uploaded(bad), [])

                source.repair()
                self.later(25 * HOUR)
                source.calls.clear()
                self.later(60 * DAY)
                order = [k for k in source.looked_up()
                         if k in (source.key_of(bad), source.key_of(missing))]
                self.assertEqual(list(dict.fromkeys(order)),
                                 [source.key_of(bad), source.key_of(missing)], self.log[-6:])

    def test_no_deja_sin_turno_a_otro_que_fallo_una_vez(self):  # T106
        for n, source in enumerate(self.sources, 1):
            with self.subTest(source.name):
                self.fresh()
                self.with_account()
                bad = source.only_video(self, f"a-malo{n}.mkv", DateCreated=self.added(1))
                once = source.only_video(self, f"z-bueno{n}.mkv", DateCreated=self.added(2))
                source.offer(once, Sub(n))
                source.break_video(bad)
                source.files.faults = [503] * 4     # solo la primera pasada que lo descargue
                for _ in range(8):
                    self.later(25 * HOUR)
                self.assertEqual(self.spanish(once), [("spa", None)], self.log[-6:])


def requested(source):
    """Los archivos que se le han pedido, en orden."""
    return [int(call[1].rsplit("/", 1)[1]) for call in source.files.calls]


class DescargasDeUnVideoQueFallan(EnBlanco):
    def failing_video(self, source, n, fault):
        """El más reciente, con cuatro candidatos que fallan siempre."""
        item = source.only_video(self, f"malo{n}.mkv", DateCreated=self.added(1))
        ids = [100 * n + i for i in range(1, 5)]
        source.offer(item, *map(Sub, ids))
        source.files.bad = dict.fromkeys(ids, fault)
        return ids

    def other_video(self, source, n, date):
        item = source.only_video(self, f"bueno{n}.mkv", DateCreated=date)
        source.offer(item, Sub(100 * n + 9))
        return item

    def test_no_frena_a_los_demas_videos(self):  # T102
        cases = itertools.product(self.sources, (502, 503, 403, "drop"))
        for n, (source, fault) in enumerate(cases, 1):
            with self.subTest(source.name, fallo=fault):
                self.fresh()
                self.with_account()
                older = self.added(2)
                self.failing_video(source, n, fault)
                good = self.other_video(source, n, older)
                self.run_once()
                self.later(HOUR + 60)
                self.assertEqual(self.spanish(good), [("spa", None)], self.log[-6:])

    def test_tras_fallar_pasa_detras_de_los_que_no_han_fallado(self):  # T102
        cases = itertools.product(self.sources, (502, 503, 403, 500, "drop"))
        for n, (source, fault) in enumerate(cases, 1):
            with self.subTest(source.name, fallo=fault):
                self.fresh()
                self.with_account()
                ids = self.failing_video(source, n, fault)
                good = self.other_video(source, n, self.added(2))
                # En la primera pasada aún se está copiando: solo se prueba el otro.
                os.utime(good["Path"], (self.now - 10, self.now - 10))
                self.run_once()
                failed = requested(source)
                self.assertTrue(failed and set(failed) <= set(ids), self.log[-6:])
                source.files.calls.clear()
                # Los dos vuelven a tocar: el que ha fallado, aunque es más reciente, va después.
                self.later(25 * HOUR)
                self.assertEqual(requested(source)[:1], [100 * n + 9], self.log[-6:])
                self.assertEqual(self.spanish(good), [("spa", None)], self.log[-6:])
                again = [i for i in requested(source) if i in ids]
                self.assertNotIn((again or [None])[0], failed, self.log[-6:])

    def test_el_candidato_que_fallo_se_prueba_despues_de_los_que_no(self):  # T102
        for n, source in enumerate(self.sources, 1):
            with self.subTest(source.name):
                self.fresh()
                self.with_account()
                ids = self.failing_video(source, n, 403)
                self.run_once()
                self.later(25 * HOUR)
                self.later(25 * HOUR)
                tried = requested(source)       # una por pasada
                self.assertEqual((len(tried), len(set(tried))), (3, 3), self.log[-6:])
                self.assertLessEqual(set(tried), set(ids))


class DescartarTrasVariosDias(EnBlanco):
    def test_una_caida_larga_del_servicio_no_hace_perder_el_candidato(self):  # T103
        # Con Stremio, que vuelve a intentarlo al acabar cada pausa.
        for n, fault in enumerate((503, "drop", 403, 429), 1):
            with self.subTest(fallo=fault):
                self.fresh()
                self.without_account()
                item = self.film(f"v{n}.mkv", Sub(n))
                self.sfiles.bad = {n: fault}
                self.run_once()
                # Muchas pasadas fallidas, pero menos de tres días desde la primera.
                for gap in (HOUR + 60,) * 3 + (24 * HOUR, 22 * HOUR):
                    self.later(gap)
                self.sfiles.bad = {}
                self.later(20 * HOUR)
                self.assertEqual(self.spanish(item), [("spa", None)], self.log[-6:])

    def test_se_descarta_al_fallar_tres_pasadas_a_lo_largo_de_tres_dias(self):  # T103
        for n, source in enumerate(self.sources, 1):
            with self.subTest(source.name):
                self.fresh()
                self.with_account()
                item = source.only_video(self, f"v{n}.mkv")
                source.offer(item, Sub(n))
                source.files.bad = {n: 403}
                self.run_once()
                self.later(36 * HOUR)
                self.later(37 * HOUR)
                self.assertEqual(requested(source), [n] * 3, self.log[-6:])
                source.files.bad = {}
                self.later(37 * HOUR)
                self.later(60 * DAY)
                self.assertEqual(requested(source), [n] * 3, self.log[-6:])
                self.assertEqual(self.uploaded(item), [])

    def test_una_descarga_buena_olvida_los_fallos_del_candidato(self):  # T103
        for n, source in enumerate(self.sources, 1):
            with self.subTest(source.name):
                self.fresh()
                self.with_account()
                item = source.only_video(self, f"v{n}.mkv")
                source.offer(item, Sub(n))
                source.files.bad = {n: 403}
                self.run_once()
                self.later(2 * DAY)
                source.files.bad = {}
                self.jf.upload_mode = "fail"            # queda guardado, sin subir
                self.later(2 * DAY)
                self.assertEqual(requested(source), [n] * 3, self.log[-6:])
                # Se pierde lo guardado: habrá que volver a descargarlo.
                stored = [p for p in self.state.rglob("*")
                          if p.is_file() and p.parent != self.state]
                self.assertTrue(stored, "no hay nada guardado")
                for path in stored:
                    path.unlink()
                self.jf.upload_mode = None
                self.later(2 * DAY)
                source.files.faults = [403]
                self.later(2 * DAY)
                self.assertEqual(requested(source), [n] * 4, self.log[-6:])
                self.later(2 * DAY)
                self.assertEqual(self.spanish(item), [("spa", None)], self.log[-6:])


class FuentePendiente(EnBlanco):
    def healthy(self, broken):
        return [s for s in self.sources if s is not broken]

    def film_with_poor(self, name, broken, n):
        item = self.film(name)
        for i, source in enumerate(self.healthy(broken)):
            source.offer(item, Sub(100 * n + i + 1, confident=False))
        return item

    def test_con_una_caida_se_sube_ya_el_mejor_marcado(self):  # T92
        for n, broken in enumerate(self.sources, 1):
            with self.subTest(caida=broken.name):
                self.fresh()
                item = self.film_with_poor(f"v{n}.mkv", broken, n)
                broken.break_down()
                self.run_once()
                self.assertEqual(self.spanish(item), [("spa", MARK)], self.log)

    def test_con_una_en_pausa_se_sube_marcado_y_se_le_pregunta_antes_de_24_h(self):  # T92
        for n, broken in enumerate(self.sources, 1):
            with self.subTest(pausada=broken.name):
                self.fresh()
                self.film(f"{n}a.mkv")
                broken.break_down()
                self.run_once()
                broken.repair()
                self.now += 600
                item = self.film_with_poor(f"{n}b.mkv", broken, n)
                self.run_once()
                self.assertEqual(self.spanish(item), [("spa", MARK)], self.log)
                self.assertEqual(broken.searches_for(item), 0, self.log)
                broken.offer(item, Sub(100 * n + 50))
                self.later(DAY + 60)
                self.assertEqual(self.uploaded(item)[-1][0]["Language"], "spa",
                                 self.log[-6:])

    def test_la_pendiente_se_reintenta_cada_24_h_sin_repetir_la_terminada(self):  # T92
        for n, broken in enumerate(self.sources, 1):
            with self.subTest(caida=broken.name):
                self.fresh()
                item = self.film_with_poor(f"v{n}.mkv", broken, n)
                # Cuatro búsquedas sin nada fiable: la siguiente espera ya son 8 días.
                for days in (0, 1, 2, 4):
                    self.later(days * DAY + 60)
                broken.break_down()
                self.later(8 * DAY + 60)
                healthy = self.healthy(broken)
                done = [s.searches_for(item) for s in healthy]
                asked = broken.searches_for(item)
                self.later(DAY + 60)            # sigue caída
                self.assertGreater(broken.searches_for(item), asked, self.log[-6:])
                self.assertEqual([s.searches_for(item) for s in healthy], done)
                broken.repair()
                broken.offer(item, Sub(100 * n + 50))
                self.later(DAY + 60)
                self.assertEqual(self.uploaded(item)[-1][0]["Language"], "spa",
                                 self.log[-6:])
                self.assertEqual([s.searches_for(item) for s in healthy], done)


# --- S7: propio de cada fuente -----------------------------------------------


class ContrasenaYFuentesRetiradas(Base):
    def test_rechazada_la_contrasena_se_sube_marcado_y_se_reintenta_al_cambiarla(self):  # T92
        self.osub.password = "la-nueva"
        item = self.film("v.mkv", Sub(1001, confident=False), os=[Sub(1)])
        self.run_once()
        self.assertEqual(self.spanish(item), [("spa", MARK)], self.log)
        for _ in range(3):
            self.now += DAY + 60
            self.run_once()
        self.assertEqual(len(self.osub.paths("/api/v1/login")), 1, self.log[-6:])
        self.write_secret("os.json", json.dumps(
            {"username": "usuario", "password": "la-nueva", "api_key": API_KEY}))
        self.now += DAY + 60
        self.run_once()
        self.assertEqual(self.uploaded(item)[-1][0]["Language"], "spa", self.log[-6:])

    def test_una_fuente_retirada_no_da_por_terminada_la_busqueda(self):  # T92
        # Sin cuota en OpenSubtitles.com, Stremio termina y la búsqueda queda a medias.
        self.osub.remaining = 0
        item = self.film("v.mkv", Sub(1001, confident=False), os=[Sub(1)])
        self.run_once()
        self.assertEqual((self.stremio.downloads(), self.uploaded(item)), ([1001], []),
                         self.log)
        state = self.state / "state.json"
        saved = state.read_text()
        self.assertIn("stremio", saved)
        state.write_text(saved.replace("stremio", "fuente-retirada"))
        self.now += 13 * HOUR
        for source in self.sources:
            source.break_down()
        self.run_once()
        self.assertEqual(self.uploaded(item), [], self.log)
        for source in self.sources:
            source.repair()
        self.stremio.add("movie/" + item["ProviderIds"]["Imdb"], Sub(1002))
        self.now += 2 * HOUR
        self.run_once()
        self.assertEqual(self.spanish(item), [("spa", None)], self.log[-6:])


class DescargaDeOpenSubtitles(EnBlanco):
    def refuse(self, file_id, status):
        """/download contesta `status` para ese candidato; devuelve cómo dejar de hacerlo."""
        original = FakeOpenSubtitles.download.__get__(self.osub)

        def answer(handler, body):
            if body["file_id"] == file_id:
                return handler.reply(status, {"message": "fallo"})
            return original(handler, body)

        self.osub.download = answer
        return lambda: setattr(self.osub, "download", original)

    def test_un_rechazo_pasajero_de_la_api_pausa_y_no_descarta(self):  # T88
        for n, status in enumerate((401, 403, 408, 429, 302, 502), 1):
            with self.subTest(status):
                self.fresh()
                self.osub.remaining = 20
                item = self.video(f"a{n}.mkv", Sub(n))
                restore = self.refuse(n, status)
                self.run_once()
                requests = self.osub.requests()
                restore()
                self.now += 30 * 60
                self.video(f"b{n}.mkv", Sub(100 + n))
                self.run_once()
                self.assertEqual(self.osub.requests(), requests, self.log[-4:])
                self.later(60 * DAY)
                self.assertEqual(self.spanish(item), [("spa", None)], self.log[-4:])

    def test_un_404_de_la_api_descarta_ya_el_candidato(self):  # T88
        for n, status in enumerate((404, 410, 400)):
            with self.subTest(status):
                self.fresh()
                self.osub.remaining = 20
                item = self.video(f"v{n}.mkv", Sub(10 * n + 1, download_count=1000),
                                  Sub(10 * n + 2, confident=False))
                self.refuse(10 * n + 1, status)
                for _ in range(4):
                    self.later(60 * DAY)
                self.assertEqual(self.spanish(item), [("spa", MARK)], self.log[-4:])
                self.assertEqual(self.osub.downloads(),
                                 [10 * n + 1, 10 * n + 2], self.log)

    def test_una_descarga_que_gasta_cuota_no_se_repite_al_acabar_la_pausa(self):  # T90
        self.video("v.mkv", Sub(1))
        self.osub.download_faults = ["drop"]
        self.run_once()
        self.later(2 * HOUR)
        self.assertEqual(self.osub.downloads(), [1], self.log)


class DescargaSinCuota(EnBlanco):
    def test_se_reintenta_al_acabar_la_pausa_sin_esperar_dias(self):  # T90
        self.without_account()
        cases = ((503, 2 * HOUR), (403, 2 * HOUR), ("drop", 2 * HOUR), (429, 2 * HOUR),
                 ((429, 3 * HOUR), 4 * HOUR))
        for n, (fault, wait) in enumerate(cases, 1):
            with self.subTest(fallo=fault):
                self.fresh()
                item = self.film(f"v{n}.mkv", Sub(n))
                self.sfiles.fault = fault
                self.run_once()
                self.assertEqual(self.uploaded(item), [])
                self.sfiles.fault = None
                self.later(wait)
                self.assertEqual(self.spanish(item), [("spa", None)], self.log[-4:])


class CuentaMalEscrita(Base):
    def test_solo_espacios_es_como_no_tener_cuenta(self):  # T91
        for n, content in enumerate(("\n", "  \t \r\n\n"), 1):
            with self.subTest(repr(content)):
                self.write_secret("os.json", content)
                item = self.film(f"v{n}.mkv", Sub(n))
                self.log.clear()
                self.assertEqual(self.run_once(), 0, self.log)
                self.assertEqual(self.spanish(item), [("spa", None)], self.log)
                self.assertNotIn(str(self.secrets / "os.json"), "\n".join(self.log))
                self.assertEqual(self.osub.calls, [])

    def test_mal_formado_avisa_sin_mostrarlo_y_las_demas_siguen(self):  # T91
        cases = ('{"username": "u", "password": "SECRETA-A", ',
                 "usuario:SECRETA-B",
                 '{"username": "u", "password": "SECRETA-C"}',
                 '{"username": "u", "password": 918273645, "api_key": "SECRETA-D"}',
                 '"SECRETA-E"')
        for n, content in enumerate(cases, 1):
            with self.subTest(content):
                self.write_secret("os.json", content)
                item = self.film(f"v{n}.mkv", Sub(n))
                self.log.clear()
                self.run_once()
                output = "\n".join(self.log)
                self.assertEqual(self.spanish(item), [("spa", None)], output)
                self.assertIn(str(self.secrets / "os.json"), output)
                for secret in ("SECRETA", "918273645"):
                    self.assertNotIn(secret, output)
                self.assertEqual(self.osub.calls, [])
                self.now += HOUR


class RelojQueSaltaAtras(Base):
    def test_el_tope_propio_se_sigue_cumpliendo(self):  # T93
        self.without_account()
        self.now = START + 400 * DAY
        self.film("antes.mkv", Sub(1))
        self.run_once()
        self.now = START
        self.sfiles.calls.clear()
        items = [self.film(f"v{n:02}.mkv", Sub(100 + n), DateCreated=self.added(0))
                 for n in range(155)]
        self.run_once()
        self.assertIn(len(self.sfiles.calls), (149, 150), self.log[-4:])
        self.now += HOUR
        self.run_once()
        self.assertLessEqual(len(self.sfiles.calls), 150, self.log[-4:])
        self.now = START + 25 * HOUR
        self.run_once()
        self.assertEqual(sum(self.spanish(i) == [("spa", None)] for i in items), 155,
                         self.log[-4:])

    def test_una_cuota_agotada_del_servidor_no_bloquea_mas_de_un_dia(self):  # T93
        self.now = START + 400 * DAY
        self.osub.remaining, self.osub.reset = 0, self.now + 12 * HOUR
        item = self.video("v.mkv", Sub(1))
        self.run_once()
        self.assertEqual(self.uploaded(item), [])
        self.now = START
        self.osub.remaining, self.osub.reset = 20, START + 12 * HOUR
        self.run_once()
        self.now += 25 * HOUR
        self.run_once()
        self.assertEqual(self.spanish(item), [("spa", None)], self.log[-4:])


class RitmoConStremio(Base):
    def test_hay_al_menos_un_segundo_entre_peticiones_seguidas(self):  # T94
        self.without_account()
        for n in range(3):
            self.film(f"a{n}.mkv")                      # solo búsqueda
        for n in range(3):
            self.film(f"b{n}.mkv", Sub(n + 1))          # búsqueda y descarga
        self.run_once()
        times = sorted(c[5] for c in self.stremio.calls + self.sfiles.calls)
        self.assertEqual(len(times), 9, self.log)
        gaps = [round(b - a, 3) for a, b in zip(times, times[1:])]
        self.assertGreaterEqual(min(gaps), 0.999, gaps)


class Limpiar(Base):
    def item(self, *streams):
        return self.jf.add_item(self.media / f"{len(self.jf.items)}.mkv",
                                [dict(s) for s in streams])

    def clean(self):
        # `clean` no recibe ni necesita nada de `run`.
        for name in ("os.json", "cuenta.json"):
            (self.secrets / name).unlink(missing_ok=True)
        shutil.rmtree(self.state, ignore_errors=True)
        self.assertEqual(self.execute("clean"), 0, self.log)

    def deletes(self):
        return [c[1] for c in self.jf.calls if c[0] == "DELETE"]

    def test_borra_los_marcados_solo_si_hay_uno_completo(self):  # T49b
        english = stream(language="eng")
        cases = [
            self.item(marked(), stream()),
            self.item(marked(), english, stream(language="es-419"),
                      marked(title=f"{MARK}.0")),
            self.item(stream(language="es"), marked()),
        ]
        self.clean()
        self.assertEqual(self.spanish(cases[0]), [("spa", None)], self.log)
        self.assertEqual(self.spanish(cases[1]), [("eng", None), ("es-419", None)])
        self.assertEqual(self.spanish(cases[2]), [("es", None)])

    def test_no_borra_si_el_otro_no_es_externo_completo_en_espanol(self):  # T49b
        keep = [
            self.item(marked()),
            self.item(marked(), marked(title=f"{MARK}.0")),
            self.item(marked(), stream(forced=True)),
            self.item(marked(), stream(external=False)),
            self.item(marked(), stream(external=False, codec="PGSSUB")),
            self.item(marked(), stream(codec="PGSSUB")),
            self.item(marked(), stream(language="eng")),
            self.item(marked("eng"), stream()),
            self.item(stream(), stream(title="Latino")),
        ]
        self.item(stream())             # otro vídeo, con uno completo
        before = [self.spanish(i) for i in keep]
        self.clean()
        self.assertEqual(self.deletes(), [], self.log)
        self.assertEqual([self.spanish(i) for i in keep], before)
        self.assertTrue(self.jf.calls, "no consultó Jellyfin")

    def test_repetirlo_no_hace_nada_y_solo_habla_con_jellyfin(self):  # T49b
        items = [self.item(marked(), stream()) for _ in range(5)]
        self.clean()
        self.assertEqual(len(self.deletes()), 5, self.log)
        self.clean()
        self.assertEqual(len(self.deletes()), 5)
        self.assertEqual([self.spanish(i) for i in items], [[("spa", None)]] * 5)
        self.assertEqual(self.osub.calls + self.files.calls, [])
        self.assertEqual(self.jf.paths("/Users/AuthenticateByName"), [])


class Registrar(Base):
    def setUp(self):
        super().setUp()
        self.jf.users = {k: v for k, v in self.jf.users.items() if v["Name"] == "hector"}
        self.jf.keys.clear()
        (self.secrets / "cuenta.json").unlink()
        (self.secrets / "clave").unlink()

    def register(self, password=ADMIN_PASSWORD):
        return self.execute("register", stdin=password + "\n")

    def accounts(self):
        return [u for u in self.jf.users.values() if u["Name"] != "hector"]

    def test_crea_cuenta_sin_privilegios_y_clave_aparte_en_archivos_privados(self):
        self.assertEqual(self.register(), 0, self.log)
        [user] = self.accounts()
        self.assertIs(user["Policy"]["IsAdministrator"], False)
        self.assertIs(user["Policy"]["EnableSubtitleManagement"], True)
        self.assertIs(user["Policy"]["EnableAllFolders"], True)
        account = json.loads((self.secrets / "cuenta.json").read_text())
        self.assertEqual((account["username"], account["password"]),
                         (user["Name"], user["password"]))
        self.assertGreaterEqual(len(account["password"]), 20)
        [key] = self.jf.keys
        self.assertEqual((self.secrets / "clave").read_text().strip(), key["AccessToken"])
        for name in ("cuenta.json", "clave"):
            self.assertIn((self.secrets / name).stat().st_mode & 0o777, (0o400, 0o600))

    def test_no_guarda_ni_registra_la_contrasena_de_administrador(self):
        self.assertEqual(self.register(), 0, self.log)
        text = "\n".join(self.log)
        text += "".join(p.read_bytes().decode("latin-1")
                        for p in self.tmp.rglob("*") if p.is_file())
        self.assertNotIn(ADMIN_PASSWORD, text)
        self.assertTrue(self.jf.issued, "no inició sesión")
        for token in self.jf.issued:
            self.assertNotIn(token, text)

    def test_repetirlo_no_duplica_la_cuenta_ni_la_clave(self):
        for _ in range(2):
            self.assertEqual(self.register(), 0, self.log)
        self.assertEqual((len(self.accounts()), len(self.jf.keys)), (1, 1))
        account = json.loads((self.secrets / "cuenta.json").read_text())
        self.assertEqual(account["password"], self.accounts()[0]["password"])
        self.assertEqual((self.secrets / "clave").read_text().strip(),
                         self.jf.keys[0]["AccessToken"])

    def test_contrasena_equivocada_no_crea_nada(self):
        self.assertNotEqual(self.register("equivocada"), 0)
        self.assertEqual(len(self.jf.paths("/Users/AuthenticateByName")), 1, self.log)
        self.assertEqual((self.accounts(), self.jf.keys), ([], []))
        self.assertEqual(sorted(p.name for p in self.secrets.iterdir()), ["os.json"])

    def test_con_lo_registrado_run_y_clean_funcionan(self):
        self.assertEqual(self.register(), 0, self.log)
        item = self.video("v.mkv", Sub(1), streams=[marked()])
        self.assertEqual(self.run_once(), 0, self.log)
        self.assertEqual(self.execute("clean"), 0, self.log)
        self.assertEqual(self.spanish(item), [("spa", None)], self.log)


# --- binario de producción --------------------------------------------------
# No tiene ganchos, así que habla con "api.opensubtitles.com" y con
# "opensubtitles-v3.strem.io" por https: dentro de un
# espacio de nombres propio, ese nombre (y los de los enlaces) apuntan a 127.0.0.1 con una
# autoridad certificadora de usar y tirar.

NAMES = ["api.opensubtitles.com", "www.opensubtitles.com", "dl.opensubtitles.com",
         "evilopensubtitles.com", "opensubtitles.com.evil.invalid", "evil.invalid",
         "opensubtitles-v3.strem.io", "subs5.strem.io", "strem.io", "evilstrem.io",
         "strem.io.evil.com"]
GOOD_LINK = "https://dl.opensubtitles.com/file/{}"
BAD_LINKS = ["http://www.opensubtitles.com/file/{}",
             "http://127.0.0.1/file/{}",
             "https://127.0.0.1/file/{}",
             "https://evilopensubtitles.com/file/{}",
             "https://opensubtitles.com.evil.invalid/file/{}",
             "https://www.opensubtitles.com@evil.invalid/file/{}",
             "https://subs5.strem.io/file/{}"]         # los dominios no se mezclan
GOOD_STREMIO_LINKS = ["https://subs5.strem.io" + STREMIO_PATH,
                      "https://strem.io" + STREMIO_PATH]
BAD_STREMIO_LINKS = ["http://subs5.strem.io" + STREMIO_PATH,
                     "https://127.0.0.1" + STREMIO_PATH,
                     "https://evilstrem.io" + STREMIO_PATH,
                     "https://strem.io.evil.com" + STREMIO_PATH,
                     "https://subs5.strem.io@evil.invalid" + STREMIO_PATH,
                     "https://dl.opensubtitles.com/file/{}"]
# Se pide, pero la redirección a otro sitio no se sigue.
REDIRECTED_LINK = "https://subs5.strem.io/en/redirigir/file/{}"


class Release(Base):
    """Se ejecuta dentro del aislamiento: reutiliza los vídeos y servidores de Base."""

    def scenario(self, program):
        work = self.tmp
        hosts = work / "hosts"
        hosts.write_text("127.0.0.1 localhost " + " ".join(NAMES) + "\n")
        subprocess.run(["mount", "--bind", str(hosts), "/etc/hosts"], check=True)
        if Path("/var/run/nscd").is_dir():          # resolvería fuera del aislamiento
            subprocess.run(["mount", "-t", "tmpfs", "tmpfs", "/var/run/nscd"], check=True)

        def openssl(*arguments):
            subprocess.run(["openssl", *arguments], cwd=work, check=True,
                           capture_output=True)

        openssl("req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2",
                "-keyout", "ca.key", "-out", "ca.pem", "-subj", "/CN=pruebas",
                "-addext", "basicConstraints=critical,CA:TRUE",
                "-addext", "keyUsage=critical,keyCertSign")
        openssl("req", "-newkey", "rsa:2048", "-nodes", "-keyout", "srv.key",
                "-out", "srv.csr", "-subj", "/CN=api.opensubtitles.com")
        (work / "ext").write_text(
            "subjectAltName=" + ",".join(f"DNS:{n}" for n in NAMES) + ",IP:127.0.0.1\n"
            "basicConstraints=CA:FALSE\nextendedKeyUsage=serverAuth\n")
        openssl("x509", "-req", "-in", "srv.csr", "-CA", "ca.pem", "-CAkey", "ca.key",
                "-CAcreateserial", "-days", "2", "-extfile", "ext", "-out", "srv.pem")
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(work / "srv.pem", work / "srv.key")

        secure = FakeOpenSubtitles(port=443, tls=context)
        plain = Server(port=80)
        canary = Server()                   # adonde apuntan los ganchos
        secure.reset = time.time() + DAY
        (work / "certs").mkdir()
        canary_aligner = write_aligner(work / "alineador-senuelo")
        self.now = 1000.0                   # hora falsa: no debe usarse ni tocarse
        stremio = FakeStremio()
        secure.stremio = stremio
        environment = self.environment({"API_URL": canary.url + "/api/v1",
                                        "STREMIO_URL": canary.url,
                                        "ALIGNER": canary_aligner,
                                        "PASS_TIMEOUT_MS": 1})
        environment.update(SSL_CERT_FILE=str(work / "ca.pem"),
                           SSL_CERT_DIR=str(work / "certs"))
        results = []
        for n, link in enumerate([GOOD_LINK, *BAD_LINKS], 1):
            self.jf.items.clear()
            secure.calls.clear()
            plain.calls.clear()
            shutil.rmtree(self.state)
            self.state.mkdir()
            path = self.video_file(f"r{n}.mkv")
            secure.add(video_hash(path), Sub(n))
            self.jf.add_item(path)
            secure.link = lambda file_id, link=link: link.format(file_id)
            self.program = program
            done = subprocess.run(self.command("run"), env=environment, cwd=work,
                                  capture_output=True, timeout=20)
            results.append({
                "link": link, "output": (done.stdout + done.stderr).decode(errors="replace"),
                "downloads": secure.downloads(),
                "fetched": [c[1] for c in secure.calls + plain.calls
                            if not c[1].startswith("/api/")]})
        (self.secrets / "os.json").unlink()     # Stremio no necesita cuenta
        stremio_results = []
        links = [*GOOD_STREMIO_LINKS, *BAD_STREMIO_LINKS, REDIRECTED_LINK]
        for n, link in enumerate(links, 101):
            self.jf.items.clear()
            secure.calls.clear()
            plain.calls.clear()
            shutil.rmtree(self.state)
            self.state.mkdir()
            path = self.video_file(f"s{n}.mkv")
            # Como la respuesta real: unas 250 entradas de todos los idiomas.
            others = [{"id": str(9000 + i), "lang": "eng", "url": link.format(9000 + i),
                       "movieReleaseName": "x" * 200} for i in range(250)]
            stremio.add(f"movie/tt{n:07}", *others, Sub(n))
            self.jf.add_item(path, providers={"Imdb": f"tt{n:07}"})
            stremio.link = lambda file_id, link=link: link.format(file_id)
            done = subprocess.run(self.command("run"), env=environment, cwd=work,
                                  capture_output=True, timeout=20)
            searches = [c for c in secure.calls if c[1].startswith("/subtitles/")]
            stremio_results.append({
                "link": link,
                "output": (done.stdout + done.stderr).decode(errors="replace"),
                "searches": [(c[3].get("host"), unquote(c[1])) for c in searches],
                "fetched": [c[1] for c in secure.calls + plain.calls
                            if not c[1].startswith(("/api/", "/subtitles/"))]})
        return {"results": results, "stremio": stremio_results, "canary": len(canary.calls),
                "files": len(self.files.calls), "clock": self.clock.read_text(),
                "canary_aligner": Path(f"{canary_aligner}.log").exists()}


def sandbox(program):
    isolate(0, 0, os.CLONE_NEWNS)
    case = Release("scenario")
    case.setUp()
    try:
        print(json.dumps(case.scenario(program)))
    finally:
        case.doCleanups()


class Produccion(unittest.TestCase):
    def test_binario_de_produccion_ignora_los_ganchos_y_es_estricto(self):  # T38
        program = binary("SUBTITLES_RELEASE_BIN")
        for tool in ("openssl", "mount"):
            self.assertTrue(shutil.which(tool), f"falta {tool} en PATH")
        done = subprocess.run(
            [sys.executable, str(Path(__file__).resolve()), "--sandbox", program],
            env={**os.environ, "SUBTITLES_BIN": program}, capture_output=True, text=True,
            timeout=90)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        report = json.loads(done.stdout.splitlines()[-1])
        good, *bad = report["results"]
        # Control: llega a la API de verdad por https y baja de un subdominio legítimo.
        self.assertEqual((good["downloads"], good["fetched"]), ([1], ["/file/1"]),
                         good["output"])
        for n, case in enumerate(bad, 2):
            with self.subTest(case["link"]):
                self.assertEqual(case["downloads"], [n], case["output"])
                self.assertEqual(case["fetched"], [], case["output"])
        self.assertEqual(
            (report["canary"], report["files"], report["canary_aligner"],
             report["clock"]), (0, 0, False, "1000.0\n"), "hizo caso de un gancho")
        # Stremio, sin cuenta de OpenSubtitles.com (T81).
        for n, case in enumerate(report["stremio"], 101):
            with self.subTest(case["link"]):
                self.assertEqual(
                    case["searches"],
                    [["opensubtitles-v3.strem.io", f"/subtitles/movie/tt{n:07}.json"]],
                    case["output"])
                good = n - 101 < len(GOOD_STREMIO_LINKS)
                asked = good or case["link"] == REDIRECTED_LINK
                wanted = urlsplit(case["link"].format(n)).path
                self.assertEqual(case["fetched"], [wanted] if asked else [],
                                 case["output"])


if __name__ == "__main__":
    if sys.argv[1:2] == ["--sandbox"]:
        sandbox(sys.argv[2])
    else:
        unittest.main()
