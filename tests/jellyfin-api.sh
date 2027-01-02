#!/usr/bin/env bash
# Prueba `register`, `run` y `clean` contra el Jellyfin de verdad (jellyfin-package.scm), con
# vídeos generados con ffmpeg en una carpeta de solo lectura.  Stremio, OpenSubtitles y el
# alineador son los simulados de test_jellyfin_subtitles.py.  Todo corre sin privilegios, en un espacio
# de nombres sin más red que su loopback: ni Jellyfin ni el programa pueden salir a Internet.
#
#   SUBTITLES_BIN=.../jellyfin-subtitles tests/jellyfin-api.sh    (con --features test-hooks)
#
# Hacen falta guix, Python 3.12 y espacios de nombres sin privilegios.
set -euo pipefail
: "${SUBTITLES_BIN:?falta la ruta del ejecutable, compilado con --features test-hooks}"
SUBTITLES_BIN=$(realpath -e "$SUBTITLES_BIN")
export SUBTITLES_BIN
cd "$(dirname "${BASH_SOURCE[0]}")/.."

jellyfin=$(guix build -e '(load (string-append (getcwd) "/jellyfin-package.scm"))')
# ffmpeg tiene varias salidas: interesa la que trae los ejecutables.
ffmpeg=
for output in $(guix build ffmpeg); do
  if [[ -x $output/bin/ffmpeg ]]; then ffmpeg=$output/bin/ffmpeg; fi
done
[[ -n $ffmpeg ]] || { echo "no se encuentra ffmpeg" >&2; exit 1; }

exec python3 -I -B - "$jellyfin/bin/jellyfin" "$ffmpeg" <<'PY'
import atexit
import base64
import json
import os
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, os.getcwd())
from test_jellyfin_subtitles import (ADMIN_PASSWORD, API_KEY, MARK, OS_PASSWORD,
                                     FakeFiles, FakeOpenSubtitles, FakeStremio, Sub,
                                     isolate,
                                     video_hash, write_aligner)

JELLYFIN, FFMPEG = sys.argv[1:]
PROGRAM = os.environ["SUBTITLES_BIN"]
ACCOUNT, KEY_NAME = "x260-subtitulos", "x260-subtitles-clean"
IDENTITY = 'MediaBrowser Client="prueba", Device="prueba", DeviceId="prueba", Version="1"'
LIBRARY = "Películas"
NAMES = ("Fiable (2001)", "Dudoso (2002)", "Pendiente (2003)", "Lado (2004)")
IMDB = "tt0000001"                  # solo "Fiable" lo tiene: es el que sale de Stremio


def srt(text):
    return f"1\n00:00:00,500 --> 00:00:01,500\n{text}\n\n".encode()


def wait_for(what, check, limit=60):
    """Repite `check` hasta que devuelva algo; un servidor que arranca puede fallar."""
    end, last = time.monotonic() + limit, None
    while time.monotonic() < end:
        try:
            result = check()
            if result:
                return result
        except (OSError, ValueError) as error:
            last = error
        time.sleep(0.2)
    raise AssertionError(f"no ocurre en {limit} s: {what} ({last})")


class RealJellyfin(unittest.TestCase):
    """Un solo Jellyfin para todas las pruebas, que van en orden y se apoyan en las previas."""

    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.tmp = Path(tmp.name).resolve()
        cls.media, cls.server = cls.tmp / "media", cls.tmp / "jellyfin"
        cls.state, cls.secrets = cls.tmp / "estado", cls.tmp / "secretos"
        for d in (cls.media, cls.state, cls.secrets):
            d.mkdir()
        cls.make_videos()
        cls.make_fakes()
        cls.start_jellyfin()
        cls.first_run_wizard()
        cls.scan()

    @classmethod
    def make_videos(cls):
        cls.videos = {}
        for seconds, name in enumerate(NAMES, 3):       # duraciones distintas: otro hash
            folder = f"{name} [imdbid-{IMDB}]" if name == NAMES[0] else name
            path = cls.media / folder / f"{name}.mkv"
            path.parent.mkdir()
            subprocess.run(
                [FFMPEG, "-nostdin", "-v", "error",
                 "-f", "lavfi", "-i", f"testsrc2=size=320x240:rate=10:duration={seconds}",
                 "-f", "lavfi", "-i", f"sine=duration={seconds}",
                 "-c:v", "mpeg4", "-q:v", "2", "-c:a", "aac",
                 "-metadata:s:a:0", "language=eng", str(path)], check=True, timeout=30)
            assert path.stat().st_size >= 131072, "vídeo demasiado pequeño para el hash"
            # El programa deja para después los archivos recién modificados.
            os.utime(path, (time.time() - 600,) * 2)
            cls.videos[name] = path
        lado = cls.videos["Lado (2004)"]
        lado.with_suffix(".spa.srt").write_bytes(srt("Junto al vídeo"))
        # Solo lectura para Jellyfin, como el montaje del X260.
        for path in [*cls.media.rglob("*"), cls.media]:
            path.chmod(0o555 if path.is_dir() else 0o444)
        # Para que la carpeta temporal se pueda borrar al final.
        cls.addClassCleanup(lambda: [p.chmod(0o755) for p in
                                     [cls.media, *cls.media.rglob("*")] if p.is_dir()])

    @classmethod
    def make_fakes(cls):
        cls.files = FakeFiles()
        cls.osub = FakeOpenSubtitles(cls.files)
        cls.sfiles = FakeFiles()
        cls.stremio = FakeStremio(cls.sfiles)
        for fake in (cls.files, cls.osub, cls.sfiles, cls.stremio):
            cls.addClassCleanup(fake.stop)
        cls.stremio.add(f"movie/{IMDB}", Sub(1))
        for file_id, name in enumerate(("Dudoso (2002)", "Pendiente (2003)"), 2):
            cls.osub.add(video_hash(cls.videos[name]), Sub(file_id, confident=False))
        cls.aligner = write_aligner(cls.tmp / "alineador")

    @classmethod
    def start_jellyfin(cls):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        cls.url = f"http://127.0.0.1:{port}"
        config = cls.server / "config"
        config.mkdir(parents=True)
        (config / "network.xml").write_text(
            '<?xml version="1.0" encoding="utf-8"?>\n<NetworkConfiguration>'
            f"<InternalHttpPort>{port}</InternalHttpPort>"
            f"<PublicHttpPort>{port}</PublicHttpPort>"
            "<AutoDiscovery>false</AutoDiscovery></NetworkConfiguration>\n")
        # La biblioteca, como la crea jellyfin-setup, y sin buscar metadatos fuera.
        library = cls.server / "data" / "root" / "default" / LIBRARY
        library.mkdir(parents=True)
        (library / "movies.collection").touch()
        (library / "media-0.mblink").write_text(str(cls.media))
        (library / "options.xml").write_text(
            '<?xml version="1.0" encoding="utf-8"?>\n<LibraryOptions>'
            "<EnableRealtimeMonitor>false</EnableRealtimeMonitor>"
            "<SaveSubtitlesWithMedia>false</SaveSubtitlesWithMedia>"
            f"<PathInfos><MediaPathInfo><Path>{cls.media}</Path></MediaPathInfo></PathInfos>"
            "<TypeOptions><TypeOptions><Type>Movie</Type><MetadataFetchers />"
            "<ImageFetchers /></TypeOptions></TypeOptions></LibraryOptions>\n")
        cls.console = cls.tmp / "jellyfin.salida"
        with open(cls.console, "wb") as console:
            cls.process = subprocess.Popen(
                [JELLYFIN, "--datadir", str(cls.server / "data"),
                 "--configdir", str(config), "--cachedir", str(cls.server / "cache"),
                 "--logdir", str(cls.server / "log"), "--ffmpeg", FFMPEG],
                env={"HOME": str(cls.tmp), "PATH": os.environ["PATH"], "LANG": "C.UTF-8",
                     "DOTNET_CLI_TELEMETRY_OPTOUT": "1"},
                cwd=cls.server, stdin=subprocess.DEVNULL, stdout=console,
                stderr=subprocess.STDOUT)
        cls.addClassCleanup(cls.stop_jellyfin)
        atexit.register(cls.stop_jellyfin)      # una interrupción se salta lo anterior

        def up():
            if cls.process.poll() is not None:
                raise AssertionError("Jellyfin ha terminado:\n" + cls.tail())
            return cls.api("GET", "/System/Info/Public")[0] == 200

        try:
            wait_for("Jellyfin responde", up)
        except AssertionError as error:
            raise AssertionError(f"{error}\n{cls.tail()}") from None

    @classmethod
    def tail(cls):
        return "\n".join(cls.console.read_text(errors="replace").splitlines()[-40:])

    @classmethod
    def stop_jellyfin(cls):
        """Solo el proceso que arrancó esta prueba."""
        cls.process.terminate()
        try:
            cls.process.wait(20)
        except subprocess.TimeoutExpired:
            cls.process.kill()
            cls.process.wait()

    # --- la API ------------------------------------------------------------

    @classmethod
    def api(cls, method, path, body=None, token=None):
        """(estado, respuesta)."""
        authorization = IDENTITY + (f', Token="{token}"' if token else "")
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(
            cls.url + path, data, method=method,
            headers={"Authorization": authorization, "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                status, raw = response.status, response.read()
        except urllib.error.HTTPError as error:
            status, raw = error.code, error.read()
        try:
            return status, json.loads(raw) if raw else None
        except ValueError:
            return status, raw

    @classmethod
    def expect(cls, method, path, body=None, token=None):
        status, answer = cls.api(method, path, body, token)
        if status not in (200, 204):
            raise AssertionError(f"{method} {path}: {status} {answer}")
        return answer

    @classmethod
    def login(cls, name, password):
        return cls.expect("POST", "/Users/AuthenticateByName",
                          {"Username": name, "Pw": password})["AccessToken"]

    @classmethod
    def first_run_wizard(cls):
        # Justo al arrancar, algunas rutas aún contestan 503.
        wait_for("empieza el asistente",
                 lambda: cls.api("GET", "/Startup/Configuration")[0] == 200)
        cls.expect("POST", "/Startup/Configuration",
                   {"UICulture": "es", "MetadataCountryCode": "ES",
                    "PreferredMetadataLanguage": "es"})
        cls.expect("GET", "/Startup/User")
        cls.expect("POST", "/Startup/User", {"Name": "hector", "Password": ADMIN_PASSWORD})
        cls.expect("POST", "/Startup/Complete")
        cls.admin = cls.login("hector", ADMIN_PASSWORD)

    @classmethod
    def items(cls, token=None):
        answer = cls.expect("GET", "/Items?Recursive=true&IncludeItemTypes=Movie"
                            "&Fields=Path%2CMediaStreams%2CProviderIds",
                            token=token or cls.admin)
        return {Path(i["Path"]).stem: i for i in answer["Items"]}

    @classmethod
    def scan(cls, names=NAMES):
        """Actualiza la biblioteca y espera a que tenga exactamente esos vídeos."""
        cls.expect("POST", "/Library/Refresh", token=cls.admin)

        def scanned():
            items = cls.items()
            return set(items) == set(names) and all(
                {"Video", "Audio"} <= {s["Type"] for s in i.get("MediaStreams", [])}
                for i in items.values())

        wait_for("los vídeos aparecen analizados", scanned)
        idle = lambda: all(t["State"] == "Idle" for t in cls.expect(
            "GET", "/ScheduledTasks", token=cls.admin) if t["Key"] == "RefreshLibrary")
        wait_for("termina el escaneo", idle)

    # --- ayudas ------------------------------------------------------------

    def subtitles(self, name):
        return [s for s in self.items()[name]["MediaStreams"] if s["Type"] == "Subtitle"]

    def snapshot(self):
        """Los subtítulos de cada vídeo, sin índices: se desplazan al borrar."""
        return {name: sorted(
            (s.get("Language") or "", s.get("Title") or "", s["IsForced"], s["IsExternal"],
             s.get("Path") or "") for s in self.subtitles(name)) for name in NAMES}

    def subtitle_files(self):
        return sorted(str(p.relative_to(self.tmp)) for p in self.tmp.rglob("*.srt")
                      if p.is_relative_to(self.server) or p.is_relative_to(self.media))

    def media_tree(self):
        return sorted(str(p.relative_to(self.media)) for p in self.media.rglob("*"))

    def upload(self, name, language, text, forced=False, token=None):
        """Sube a mano y espera a que Jellyfin lo muestre."""
        before = len(self.subtitles(name))
        self.expect("POST", f"/Videos/{self.items()[name]['Id']}/Subtitles",
                    {"Language": language, "Format": "srt", "IsForced": forced,
                     "IsHearingImpaired": False,
                     "Data": base64.b64encode(srt(text)).decode()}, token or self.admin)
        wait_for(f"aparece lo subido a {name}",
                 lambda: len(self.subtitles(name)) > before, 30)

    def program(self, order, stdin="", expect=0, media=None):
        jellyfin = ["--jellyfin-url", self.url]
        account = ["--account-file", str(self.secrets / "cuenta.json")]
        key = ["--admin-key-file", str(self.secrets / "clave")]
        options = {
            "register": jellyfin + account + key + ["--admin-user", "hector"],
            "run": jellyfin + account + [
                "--state-dir", str(self.state),
                "--opensubtitles-file", str(self.secrets / "os.json"),
                "--media-root", str(media or self.media), "--ffmpeg", FFMPEG],
            "clean": jellyfin + key}
        # Sin el reloj simulado: las esperas a que Jellyfin muestre lo subido son reales.
        env = {"PATH": os.environ["PATH"], "HOME": str(self.tmp), "LANG": "C.UTF-8",
               "SUBTITLES_TEST_API_URL": self.osub.url + "/api/v1",
               "SUBTITLES_TEST_STREMIO_URL": self.stremio.url,
               "SUBTITLES_TEST_ALLOWED_HOSTS": "127.0.0.1",
               "SUBTITLES_TEST_ALLOW_HTTP": "1",
               "SUBTITLES_TEST_ALIGNER": str(self.aligner)}
        done = subprocess.run([PROGRAM, order, *options[order]], env=env, cwd=self.tmp,
                              input=stdin.encode(), capture_output=True, timeout=60)
        output = (done.stdout + done.stderr).decode(errors="replace")
        print(f"  {order}: código {done.returncode}", *output.splitlines(),
              sep="\n    ", file=sys.stderr)
        self.assertNotIn("panicked", output)
        self.assertEqual(done.returncode, expect, output)
        return output

    def account(self):
        return json.loads((self.secrets / "cuenta.json").read_text())

    # --- las pruebas -------------------------------------------------------

    def test_1_register_crea_cuenta_sin_privilegios_y_clave_sin_duplicar(self):  # T51
        secrets = {}
        for attempt in (1, 2):
            self.program("register", stdin=ADMIN_PASSWORD + "\n")
            users = self.expect("GET", "/Users", token=self.admin)
            self.assertEqual(sorted(u["Name"] for u in users), ["hector", ACCOUNT])
            keys = [k for k in self.expect("GET", "/Auth/Keys", token=self.admin)["Items"]
                    if k.get("AppName") == KEY_NAME]
            self.assertEqual(len(keys), 1, f"intento {attempt}")
            current = (self.account(), (self.secrets / "clave").read_text())
            self.assertEqual(secrets.setdefault("primero", current), current)
        [user] = [u for u in users if u["Name"] == ACCOUNT]
        self.assertFalse(user["Policy"]["IsAdministrator"])
        self.assertTrue(user["Policy"]["EnableSubtitleManagement"])
        self.assertEqual((self.secrets / "clave").read_text().strip(),
                         keys[0]["AccessToken"])
        for name in ("cuenta.json", "clave"):
            self.assertIn((self.secrets / name).stat().st_mode & 0o777, (0o400, 0o600))

        # Lo que la cuenta puede de verdad: listar y subir, pero no borrar.
        token = self.login(ACCOUNT, self.account()["password"])
        self.assertEqual(set(self.items(token)), set(NAMES))
        self.upload("Lado (2004)", "eng", "Uploaded by the account", token=token)
        [added] = [s for s in self.subtitles("Lado (2004)") if s.get("Language") == "eng"]
        status, _ = self.api("DELETE", f"/Videos/{self.items()['Lado (2004)']['Id']}"
                             f"/Subtitles/{added['Index']}", token=token)
        self.assertIn(status, (401, 403), "la cuenta sin privilegios ha podido borrar")
        self.assertIn("eng", [s.get("Language") for s in self.subtitles("Lado (2004)")])

    def test_2_run_sube_en_espanol_y_marcado_fuera_de_la_carpeta_del_video(self):  # T50
        tree = self.media_tree()
        self.assertEqual(self.items()["Fiable (2001)"]["ProviderIds"].get("Imdb"), IMDB)
        # Primero sin cuenta de OpenSubtitles.com: solo "Fiable" está listo (a los otros
        # se les pone la fecha de un archivo que aún se está copiando).
        others = [self.videos[name] for name in ("Dudoso (2002)", "Pendiente (2003)")]
        for path in others:
            os.utime(path)
        self.program("run")
        self.assertEqual((self.stremio.downloads(), self.osub.calls), ([1], []))
        for path in others:
            os.utime(path, (time.time() - 600,) * 2)
        credentials = self.secrets / "os.json"
        credentials.write_text(json.dumps(
            {"username": "usuario", "password": OS_PASSWORD, "api_key": API_KEY}))
        credentials.chmod(0o600)
        self.program("run")
        self.assertEqual(sorted(self.osub.downloads()), [2, 3])
        self.assertEqual(self.stremio.downloads(), [1])
        for name, marked in (("Fiable (2001)", False), ("Dudoso (2002)", True),
                             ("Pendiente (2003)", True)):
            with self.subTest(name):
                found = wait_for(f"subtítulo en {name}",
                                 lambda: self.subtitles(name), 15)
                [sub] = found
                print(f"  {name}: {json.dumps(sub, ensure_ascii=False)}", file=sys.stderr)
                self.assertEqual((sub["Language"], sub["IsExternal"], sub["IsForced"]),
                                 ("spa", True, False))
                title = sub.get("Title") or ""
                self.assertEqual(title.startswith(MARK), marked, title)
                path = Path(sub["Path"])
                self.assertTrue(path.is_file(), path)
                self.assertTrue(path.is_relative_to(self.server), path)
                self.assertIn("metadata", path.relative_to(self.server).parts)
        self.assertEqual(self.media_tree(), tree, "ha cambiado la carpeta de los vídeos")

    def test_3_una_segunda_pasada_no_descarga_ni_sube_nada(self):
        downloads, files = self.osub.downloads(), self.subtitle_files()
        before = self.snapshot()
        self.assertTrue(downloads, "la primera pasada no descargó nada")
        self.program("run")
        self.assertEqual(self.osub.downloads(), downloads)
        self.assertEqual(self.stremio.downloads(), [1])
        self.assertEqual(self.subtitle_files(), files)
        self.assertEqual(self.snapshot(), before)

    def test_4_clean_borra_solo_los_marcados_que_sobran(self):  # T49b
        # "Dudoso": otro marcado (mismo nombre en Jellyfin) y, después, uno bueno.
        self.upload("Dudoso (2002)", f"spa.{MARK}", "Otro marcado")
        self.upload("Dudoso (2002)", "spa", "El bueno")
        # "Pendiente": lo que acompaña al marcado no basta para borrarlo.
        self.upload("Pendiente (2003)", "spa", "Solo carteles", forced=True)
        self.upload("Pendiente (2003)", "eng", "Only English")
        # "Lado": el bueno es el que está junto al vídeo.
        self.upload("Lado (2004)", f"spa.{MARK}", "Marcado sobrante")

        before = self.snapshot()
        print("  antes de clean:", json.dumps(before, ensure_ascii=False), file=sys.stderr)
        expected = {name: [s for s in subs if not s[1].startswith(MARK)]
                    if name in ("Dudoso (2002)", "Lado (2004)") else subs
                    for name, subs in before.items()}
        removed = [s[4] for name in NAMES for s in before[name] if s not in expected[name]]
        self.assertEqual(len(removed), 3, before)
        self.assertTrue(any(s[1].startswith(MARK) for s in before["Pendiente (2003)"]))
        files, tree = self.subtitle_files(), self.media_tree()

        self.program("clean")
        wait_for("clean se refleja", lambda: self.snapshot() == expected, 15)
        left = [f for f in files if str(self.tmp / f) not in removed]
        self.assertEqual(self.subtitle_files(), left)
        self.assertEqual(self.media_tree(), tree)

        self.program("clean")
        self.assertEqual(self.snapshot(), expected)
        self.assertEqual(self.subtitle_files(), left)

    def test_5_tras_limpiar_run_tampoco_descarga_ni_sube(self):
        downloads, files = self.osub.downloads(), self.subtitle_files()
        self.assertTrue(downloads, "no se llegó a descargar nada")
        self.program("run")
        self.assertEqual(self.osub.downloads(), downloads)
        self.assertEqual(self.subtitle_files(), files)

    def test_6_lo_que_jellyfin_pierde_al_faltar_el_video_se_vuelve_a_subir(self):  # T71
        # Uno subido como bueno y otro marcado.
        uploaded = {"Fiable (2001)": False, "Pendiente (2003)": True}

        def ours(name, marked):
            return [s for s in self.subtitles(name)
                    if s.get("Language") == "spa" and not s["IsForced"]
                    and (s.get("Title") or "").startswith(MARK) == marked]

        ids = {name: self.items()[name]["Id"] for name in uploaded}
        for name, marked in uploaded.items():
            self.assertEqual(len(ours(name, marked)), 1, self.snapshot())
        downloads, searches = self.osub.downloads(), len(self.osub.searches())
        stremio = self.stremio.requests()

        # Como quitar un disco: las carpetas salen de la biblioteca y vuelven.
        away = self.tmp / "fuera"
        away.mkdir()
        folders = [self.videos[name].parent for name in uploaded]
        self.media.chmod(0o755)
        try:
            for folder in folders:
                folder.chmod(0o755)             # para poder moverla a otra carpeta
                folder.rename(away / folder.name)
            self.scan([name for name in NAMES if name not in uploaded])
            self.program("run")
        finally:
            for folder in folders:
                if (away / folder.name).is_dir():
                    (away / folder.name).rename(folder)
                folder.chmod(0o555)
            self.media.chmod(0o555)
        self.scan()
        # Lo que hace Jellyfin 12.4: mismo identificador y sin el subtítulo.
        for name in uploaded:
            self.assertEqual(self.items()[name]["Id"], ids[name])
            self.assertEqual([s for s in self.subtitles(name) if s.get("Language") == "spa"],
                             [], "Jellyfin ha conservado lo subido")

        self.program("run")
        for name, marked in uploaded.items():
            with self.subTest(name):
                wait_for(f"vuelve el subtítulo de {name}",
                         lambda: len(ours(name, marked)) == 1, 15)
        self.assertEqual(self.osub.downloads(), downloads)
        self.assertEqual(len(self.osub.searches()), searches)
        self.assertEqual(self.stremio.requests(), stremio)

    def test_7_un_episodio_se_registra_con_su_serie_temporada_y_numero(self):  # T107
        tv = self.tmp / "series"
        path = tv / "Mi serie (2010)" / "Season 01" / "Mi serie S01E12.mkv"
        path.parent.mkdir(parents=True)
        path.write_bytes(self.videos["Dudoso (2002)"].read_bytes() + bytes(8))
        os.utime(path, (time.time() - 600,) * 2)
        self.expect("POST", "/Library/VirtualFolders?name=Series&collectionType=tvshows"
                    "&refreshLibrary=true",
                    {"LibraryOptions": {
                        "PathInfos": [{"Path": str(tv)}], "SaveSubtitlesWithMedia": False,
                        "TypeOptions": [{"Type": kind, "MetadataFetchers": [],
                                         "ImageFetchers": []}
                                        for kind in ("Series", "Season", "Episode")]}},
                    token=self.admin)

        def indexed():
            [item] = self.expect("GET", "/Items?Recursive=true&IncludeItemTypes=Episode"
                                 "&Fields=MediaStreams", token=self.admin)["Items"]
            return item if item.get("MediaStreams") and item.get("SeriesName") else None

        item = wait_for("el episodio aparece con su serie", indexed)
        output = self.program("run", media=tv)
        names = {r["video"] for r in map(json.loads, output.splitlines()) if "video" in r}
        self.assertEqual(names, {f"{item['SeriesName']} T01E12"}, output)


# Antes de crear ningún hilo.
isolate(os.getuid(), os.getgid())
for number in (signal.SIGTERM, signal.SIGHUP):
    signal.signal(number, signal.default_int_handler)      # como Ctrl-C: para Jellyfin
unittest.main(argv=["jellyfin-api"], verbosity=2)
PY
