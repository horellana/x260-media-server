"""Registros estructurados y métricas de `jellyfin-subtitles` (S8, T95-T101), en caja negra y
con los simulados de test_jellyfin_subtitles.py.

    SUBTITLES_BIN=.../jellyfin-subtitles (--features test-hooks)
    python3 -m unittest -v test_subtitle_observability

Registros: cada línea de stdout y de stderr de `run` y `clean` es un objeto JSON
{"time", "level", "event", "message", "command", "pass", "seq", ...}.  Los datos de cada
evento y el resumen de pass_finished van como campos de ese mismo objeto.  Métricas:
`--metrics-file RUTA`, en formato de texto de Prometheus.
"""
import base64
import contextlib
import fcntl
import json
import os
import re
import shutil
import socket
import subprocess
import threading
import time
import unittest
from pathlib import Path

import test_jellyfin_subtitles as common
from test_jellyfin_subtitles import (ADMIN_KEY, API_KEY, HOUR, DAY, MARK, OS_PASSWORD,
                                     START, Base, Sub, marked, stream)

TIME = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z")
STATES = ("missing", "waiting", "marked", "synchronized")
KINDS = ("source", "jellyfin", "aligner", "file", "state", "other")
LABELS = {"state", "source", "result", "kind", "process"}     # cardinalidad acotada


def setUpModule():
    # En el mismo proceso que la otra suite ya estaría aislado: solo con loopback.
    if [name for _, name in socket.if_nameindex()] != ["lo"]:
        common.setUpModule()


def unique_keys(pairs):
    keys = [k for k, _ in pairs]
    if len(keys) != len(set(keys)):
        raise ValueError(f"campos repetidos: {keys}")
    return dict(pairs)


def parse_records(data, order):
    """(registros, problemas) de lo que escribió una invocación en un flujo."""
    records, problems = [], []
    if not data:
        return records, problems
    if not data.endswith(b"\n"):
        problems.append(("sin salto de línea final", data[-200:]))
    # Solo "\n" separa líneas: U+2028 y compañía pueden ir dentro de un texto.
    for line in data.split(b"\n")[:-1] if data.endswith(b"\n") else data.split(b"\n"):
        try:
            record = json.loads(line.decode("utf-8"), object_pairs_hook=unique_keys)
            assert isinstance(record, dict), "no es un objeto"
            assert TIME.fullmatch(record["time"]), "time"
            assert record["level"] in ("info", "warn", "error"), "level"
            assert re.fullmatch(r"[a-z][a-z0-9_]*", record["event"]), "event"
            assert isinstance(record["message"], str) and record["message"], "message"
            assert record["command"] == order, "command"
            assert record["pass"] not in (None, ""), "pass"
            assert type(record["seq"]) is int, "seq"
            if "error" in record:
                assert isinstance(record["error"], str), "error"
                assert len(record["error"]) <= 500, "error de más de 500 caracteres"
            records.append(record)
        except (ValueError, KeyError, TypeError, AssertionError) as e:
            problems.append((repr(e), line[:300]))
    return records, problems


def parse_metrics(text):
    """{(nombre, etiquetas ordenadas): valor}.  Estricto: lanza AssertionError."""
    assert text.endswith("\n"), "sin salto de línea final"
    helps, types, samples = set(), {}, {}
    label = r'([a-zA-Z_]\w*)="((?:[^"\\\n]|\\[\\"n])*)"'
    sample = re.compile(
        rf"([a-zA-Z_:][\w:]*)(?:\{{({label}(?:,{label})*),?\}})? (\S+)")
    for line in text[:-1].split("\n"):
        if not line:
            continue
        if line.startswith("# HELP "):
            name, _, what = line[7:].partition(" ")
            assert what and name not in helps, f"HELP: {line}"
            helps.add(name)
        elif line.startswith("# TYPE "):
            name, _, kind = line[7:].partition(" ")
            assert kind in ("counter", "gauge") and name not in types, f"TYPE: {line}"
            types[name] = kind
        else:
            found = sample.fullmatch(line)
            assert found, f"línea no válida: {line!r}"
            name, body, value = found[1], found[2] or "", found[found.lastindex]
            assert name in helps and name in types, f"sin HELP o TYPE antes: {name}"
            assert (types[name] == "counter") == name.endswith("_total"), f"tipo: {name}"
            pairs = re.findall(label, body)
            labels = tuple(sorted(pairs))
            assert len(dict(pairs)) == len(pairs), f"etiqueta repetida: {line}"
            assert set(dict(pairs)) <= LABELS, f"etiqueta no prevista: {line}"
            assert (name, labels) not in samples, f"muestra repetida: {line}"
            samples[name, labels] = float(value)
            assert abs(samples[name, labels]) < float("inf"), f"valor: {line}"
    return samples


class Metrics:
    def __init__(self, text):
        self.text = text
        self.samples = parse_metrics(text)

    def get(self, name, **labels):
        return self.samples.get((f"subtitles_{name}", tuple(sorted(labels.items()))))

    def __call__(self, name, **labels):
        """Un contador sin muestra vale 0; lo demás tiene que estar."""
        value = self.get(name, **labels)
        if value is None:
            assert name.endswith("_total"), f"falta subtitles_{name} {labels}\n{self.text}"
            return 0
        return value

    def total(self, name):
        return sum(v for (n, _), v in self.samples.items() if n == f"subtitles_{name}")


# Gasta algo de CPU y de memoria, para que se note en las métricas de los hijos.
BUSY = """
import time
_blob = bytearray(b"x") * 60_000_000
while time.process_time() < 0.1:
    pass
"""
NOISE = """
import sys
sys.stderr.buffer.write(b"ruido-del-alineador \\"{no es json}\\n\\xff\\xfe\\x1b[31m\\n"
                        + b"E" * 5000 + b"\\nfin del ruido-del-alineador\\n")
sys.stderr.flush()
"""


class Observed(Base):
    def setUp(self):
        super().setUp()
        self.output = self.tmp / "metricas"
        self.output.mkdir()
        self.prom = self.output / "subtitles.prom"
        self.with_metrics = False
        self.ffmpeg = None
        self.bad, self.everything = [], b""
        # Al final de cada prueba: toda línea de toda invocación era un registro válido.
        self.addCleanup(lambda: self.assertEqual(self.bad[:3], [], "salida sin estructurar"))

    def command(self, order):
        command = super().command(order)
        if self.ffmpeg and order == "run":
            command[command.index("--ffmpeg") + 1] = str(self.ffmpeg)
        if self.with_metrics and order != "register":
            command += ["--metrics-file", str(self.prom)]
        return command

    def records_of(self, order, out, err):
        """Comprueba y devuelve los registros de una invocación, por orden de `seq`."""
        self.everything += out + err
        records = []
        for data in (out, err):
            found, problems = parse_records(data, order)
            records += found
            self.bad += problems
        records.sort(key=lambda r: r["seq"])
        if records:
            if [r["seq"] for r in records] != list(range(1, len(records) + 1)):
                self.bad.append(("seq no correlativo", [r["seq"] for r in records]))
            if len({r["pass"] for r in records}) != 1:
                self.bad.append(("pass cambia dentro de una invocación", records[:2]))
        return records

    def execute(self, order, stdin="", arguments=None, expect=None, **hooks):
        command = self.command(order)
        if arguments is not None:
            command = [self.program, order, *arguments]
        done = subprocess.run(command, env=self.environment(hooks), input=stdin.encode(),
                              capture_output=True, timeout=15, cwd=self.tmp)
        self.log.extend((done.stdout + done.stderr).decode("utf-8", "replace").splitlines())
        self.assertNotIn(b"panicked", done.stdout + done.stderr)
        self.records = self.records_of(order, done.stdout, done.stderr)
        if expect is not None:
            self.assertEqual(done.returncode, expect, self.log[-8:])
        return done.returncode

    def events(self, name):
        return [r for r in self.records if r["event"] == name]

    def metrics(self):
        self.assertTrue(self.prom.is_file(), ("no hay archivo de métricas", self.log[-5:]))
        return Metrics(self.prom.read_text(encoding="utf-8"))

    def aligner_with(self, preamble):
        self.aligner.write_text(
            f"#!{common.sys.executable} -I\n{preamble}{common.ALIGNER}")

    def fresh(self):
        self.jf.items.clear()
        shutil.rmtree(self.state)
        self.state.mkdir()
        self.prom.unlink(missing_ok=True)
        self.now += 60 * DAY
        for source in self.sources:
            source.repair()
            source.files.fault = None

    def library(self):
        """Seis vídeos con un desenlace cada uno."""
        a = self.film("a-fiable.mkv", Sub(1001))
        b = self.film("b-dudoso.mkv", Sub(1002, confident=False))
        c = self.film("c-nada.mkv")
        d = self.film("d-invalido.mkv", Sub(1003, exit=2))
        self.film("e-ya-tiene.mkv", Sub(1004), streams=[stream()])
        self.copying = self.film("f-copiando.mkv", Sub(1005))
        os.utime(self.copying["Path"], (self.now - 10, self.now - 10))
        return a, b, c, d


# --- registros ---------------------------------------------------------------


class Registros(Observed):
    def test_campos_comunes_en_run_y_clean(self):  # T95
        self.film("v.mkv", Sub(1001))
        passes = []
        for order in ("run", "run", "clean"):
            self.execute(order, expect=0)
            self.assertTrue(self.records, (order, self.log))
            passes.append(self.records[0]["pass"])
            for record in self.records:             # la hora es la del reloj inyectado
                self.assertRegex(record["time"], r"^2027-01-01T12:", record)
            self.now += 60
        self.assertEqual(len(set(passes)), 3, "el id de pasada se repite")

    def test_un_episodio_se_nombra_con_su_serie_temporada_y_numero(self):  # T107
        series_id = self.jf.new_id()
        self.jf.series[series_id] = {"Id": series_id, "Name": "Serie", "Type": "Series",
                                     "ProviderIds": {"Imdb": "tt0903747"}}
        cases = [   # datos del episodio y cómo se registra
            ({"SeriesName": "Serie", "ParentIndexNumber": 1, "IndexNumber": 12}, "Serie T01E12"),
            ({"SeriesName": "Serie", "ParentIndexNumber": 0, "IndexNumber": 3}, "Serie T00E03"),
            ({"SeriesName": "Serie", "ParentIndexNumber": 2, "IndexNumber": 105}, "Serie T02E105"),
            ({"SeriesName": "Serie", "ParentIndexNumber": 1}, "Serie: Episodio x"),
            ({"ParentIndexNumber": 1, "IndexNumber": 4}, "Episodio x"),
            ({"SeriesName": " ", "ParentIndexNumber": 1, "IndexNumber": 5}, "Episodio x"),
        ]
        for n, (data, expected) in enumerate(cases):
            with self.subTest(expected, n=n):
                item = self.video(f"serie/{n}.mkv", kind="Episode", SeriesId=series_id,
                                  Name="Episodio x", providers={}, **data)
                self.execute("run", expect=0)
                records = [r for r in self.records if "video" in r]
                self.assertTrue(records, self.log)
                self.assertEqual({r["video"] for r in records}, {expected}, records)
                self.assertTrue(all(f"«{expected}»" in r["message"] for r in records), records)
                self.jf.items.remove(item)

    def test_la_limpieza_nombra_el_episodio_igual(self):  # T107
        self.jf.add_item(self.media / "e.mkv", [marked(), stream()], Name="Episodio 12",
                         SeriesName="Serie", ParentIndexNumber=1, IndexNumber=12)
        self.execute("clean", expect=0)
        self.assertEqual([r["video"] for r in self.events("subtitle_removed")],
                         ["Serie T01E12"], self.log)

    def test_una_pasada_registra_lo_que_hace_con_cada_video(self):  # T96
        a, b, c, d = (item["Name"] for item in self.library())
        self.execute("run", expect=0)
        self.assertEqual([self.records[i]["event"] for i in (0, -1)] if self.records else [],
                         ["pass_started", "pass_finished"], self.log)
        searches = sorted((r["source"], r["video"], r["candidates"])
                          for r in self.events("search_finished"))
        self.assertEqual(searches, sorted(
            [("stremio", a, 1), ("stremio", b, 1), ("stremio", c, 0), ("stremio", d, 1),
             ("opensubtitles", b, 0), ("opensubtitles", c, 0), ("opensubtitles", d, 0)]))
        self.assertEqual(
            sorted((r["source"], r["video"]) for r in self.events("subtitle_downloaded")),
            [("stremio", a), ("stremio", b), ("stremio", d)])
        aligned = {r["video"]: r for r in self.events("subtitle_aligned")}
        for video, number, synchronized in ((a, "1001", True), (b, "1002", False)):
            record = aligned[video]
            self.assertIn(number, str(record["candidate"]))
            self.assertIs(record["synchronized"], synchronized)
            self.assertAlmostEqual(record["score"], 0.9)
            self.assertGreaterEqual(record["duration_ms"], 0)
        self.assertEqual(
            sorted((r["video"], r["marked"]) for r in self.events("subtitle_uploaded")),
            [(a, False), (b, True)])
        without = [r["video"] for r in self.events("video_without_candidates")]
        self.assertIn(c, without)
        self.assertFalse({a, b} & set(without), without)
        [summary] = self.events("pass_finished")
        self.assertEqual(
            {k: summary.get(k) for k in ("uploaded", "downloads", "searches", "errors")},
            {"uploaded": 2, "downloads": 3, "searches": 7, "errors": 0}, summary)
        for key in ("videos", "missing", "duration_ms"):
            self.assertGreaterEqual(summary[key], 0, summary)
        self.assertEqual([r for r in self.records if r["level"] == "error"], [])

    def test_una_pasada_sin_trabajo_escribe_como_mucho_dos_lineas(self):  # T96
        self.film("v.mkv", Sub(1001))
        self.execute("run", expect=0)
        for order in ("run", "run", "clean"):
            with self.subTest(order):
                self.now += 600
                self.log.clear()
                self.execute(order, expect=0)
                self.assertLessEqual(len(self.log), 2, self.log)

    def test_los_problemas_de_una_fuente_tienen_su_evento(self):  # T96
        with self.subTest("pausa"):
            self.stremio.fault = 500
            self.film("a.mkv")
            self.execute("run")
            [paused] = self.events("source_paused") or [None]
            self.assertIsNotNone(paused, self.log)
            self.assertEqual(paused["source"], "stremio")
            self.assertTrue(paused["until"])
            self.assertIn(paused["level"], ("warn", "error"))
        with self.subTest("contraseña"):
            self.fresh()
            self.osub.password = "otra"
            self.video("b.mkv", Sub(1))
            self.execute("run")
            self.assertEqual(
                [r["source"] for r in self.events("source_credentials_rejected")],
                ["opensubtitles"], self.log)
        with self.subTest("cuota"):
            self.fresh()
            self.osub.password, self.osub.remaining = OS_PASSWORD, 0
            self.osub.reset = self.now + HOUR
            self.write_secret("os.json", json.dumps(
                {"username": "usuario", "password": OS_PASSWORD, "api_key": API_KEY}))
            self.video("c.mkv", Sub(2))
            self.execute("run")
            self.assertEqual(
                [r["source"] for r in self.events("source_quota_exhausted")],
                ["opensubtitles"], self.log)

    def test_clean_registra_cada_subtitulo_borrado(self):  # T96
        for n in (1, 2):
            self.jf.add_item(self.media / f"{n}.mkv", [marked(), stream()])
        self.execute("clean", expect=0)
        self.assertEqual(len(self.events("subtitle_removed")), 2, self.log)

    def test_los_errores_fatales_y_las_opciones_erroneas_tambien_son_json(self):  # T95
        jellyfin = ["--jellyfin-url", self.jf.url]

        def check(order, text=None, level="error", **options):
            self.now += 60
            self.execute(order, **options)
            self.assertTrue([r for r in self.records if level in (None, r["level"])],
                            (self.log[-4:], self.records))
            if text:
                self.assertIn(text, " ".join(r["message"] for r in self.records))

        for name, arguments, text in (
                ("opción desconocida", ["--nada", "x"], "--nada"),
                ("opción sin valor", ["--jellyfin-url"], "--jellyfin-url"),
                ("falta una opción", jellyfin, "falta la opción"),
                ("URL que no vale", ["--jellyfin-url", "ftp://x/\"\n"], None),
                ("no es UTF-8", [os.fsdecode(b"--\xff\xfe\n"), "x"], None)):
            for order in ("run", "clean"):
                with self.subTest(name, orden=order):
                    check(order, text, arguments=arguments, expect=1)
        account = (self.secrets / "cuenta.json").read_text()
        with self.subTest("sin cuenta de Jellyfin"):
            (self.secrets / "cuenta.json").unlink()
            check("run", "cuenta.json", expect=1)
        for name, content in (("cuenta mal escrita", "SECRETA-cuenta"),
                              ("contraseña equivocada",
                               '{"username": "subtitulos", "password": "SECRETA-no"}')):
            with self.subTest(name):
                self.write_secret("cuenta.json", content)
                check("run", expect=1)
        self.write_secret("cuenta.json", account)
        with self.subTest("lista de vídeos que falla"):
            self.jf.list_fails = True
            check("run", expect=1)
            check("clean", expect=1)
            self.jf.list_fails = False
        with self.subTest("estado ilegible"):
            (self.state / "state.json").write_text('{"roto"\n')
            check("run", "state.json", level=None)
            self.assertTrue([r for r in self.records if r["level"] != "info"], self.log[-3:])
        with self.subTest("otra pasada en marcha"):
            with open(self.state / "lock", "w") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                check("run", level=None, expect=0)
        with self.subTest("clave que no vale"):
            self.write_secret("clave", "SECRETA clave\n")
            check("clean", expect=1)
        with self.subTest("sin clave"):
            (self.secrets / "clave").unlink()
            check("clean", "clave", expect=1)
        with self.subTest("límite de la pasada"):
            self.film("v.mkv", Sub(1001))
            Path(f"{self.record}.hang").touch()
            check("run", PASS_TIMEOUT_MS=700, expect=1)
        self.assertNotIn(b"SECRET", self.everything)

    def test_ni_secretos_ni_enlaces_de_descarga_en_los_registros(self):  # T97
        self.film("a.mkv", Sub(1001))
        self.video("b.mkv", Sub(1))
        self.osub.login_fault = "echo"
        self.execute("run")
        self.osub.login_fault = None
        self.osub.download_faults = ["echo"]
        self.jf.upload_mode = "echo"
        for fault in (500, None):
            self.now += 60 * DAY
            self.sfiles.fault = fault
            self.execute("run")
        self.now += 60 * DAY
        self.sfiles.fault, self.jf.upload_mode = None, None
        self.sfiles.location = "http://127.0.0.1:1/privado"
        self.film("c.mkv", Sub(1002))
        self.execute("run")
        self.sfiles.location = None
        self.stremio.link = lambda n: f"http://evil.invalid/enlace-PRIVADO/{n}"
        self.film("d.mkv", Sub(1003))
        self.now += 60 * DAY
        self.execute("run")
        self.execute("clean")
        self.assertTrue(self.everything, "no hubo salida que revisar")
        text = self.everything.decode("utf-8", "replace")
        for secret in ("SECRET", ADMIN_KEY[-8:], "token-os", "/en/download/",
                       self.sfiles.netloc, self.files.netloc, "enlace-PRIVADO",
                       "/privado", *self.jf.issued):
            self.assertNotIn(secret, text)

    def test_un_nombre_hostil_no_rompe_el_json_ni_falsea_campos(self):  # T97
        name = 'Peli "x",\n"level":"error"}\r\n{"seq":1\x1b[31m\t\u2028\x00\\'
        item = self.film("v.mkv", Sub(1001))
        item["Name"] = name
        self.execute("run", expect=0)
        uploaded = self.events("subtitle_uploaded")
        self.assertEqual(len(uploaded), 1, self.log)
        self.assertTrue(uploaded[0]["video"].startswith('Peli "x",'), uploaded)
        self.assertEqual({r["level"] for r in self.records}, {"info"}, self.records)

    def test_el_stderr_del_alineador_va_recortado_en_un_campo(self):  # T98
        self.aligner_with(NOISE)
        self.film("a.mkv", Sub(1001))
        self.execute("run")                                 # alinea bien, pero hace ruido
        self.now += 600
        self.film("b.mkv", Sub(1002))
        Path(f"{self.record}.exit3").touch()
        self.execute("run")
        errors = [r["error"] for r in self.records if "error" in r]
        self.assertTrue(any("ruido-del-alineador" in e for e in errors),
                        (errors, self.log[-4:]))

    def test_el_stderr_de_ffmpeg_va_recortado_en_un_campo(self):  # T98
        self.ffmpeg = self.tmp / "ffmpeg-simulado"
        self.ffmpeg.write_text(
            "#!/bin/sh\necho 'ruido-de-ffmpeg \"{' >&2\n"
            "printf '\\377\\376 roto\\n' >&2\nexit 1\n")
        self.ffmpeg.chmod(0o755)
        self.film("a.mkv", Sub(1001))
        self.execute("run", ALIGNER=None)                   # el alineador de verdad
        errors = [r["error"] for r in self.records if "error" in r]
        self.assertTrue(any("ruido-de-ffmpeg" in e for e in errors),
                        (errors, self.log[-4:]))


# --- métricas ----------------------------------------------------------------


class Medidas(Observed):
    def setUp(self):
        super().setUp()
        self.with_metrics = True

    def assert_errors(self, m, **expected):
        self.assertEqual({k: m.get("errors_total", kind=k) for k in KINDS},
                         {**dict.fromkeys(KINDS, 0), **expected}, m.text)

    def states(self, m):
        return {s: m.get("videos", state=s) for s in STATES}

    def test_cuentan_exactamente_lo_que_pasa_y_continuan_al_reiniciar(self):  # T99, T101
        self.library()
        self.execute("run", expect=0)
        m = self.metrics()

        def counters(m):
            return {(n, labels): v for (n, labels), v in m.samples.items()
                    if v and re.fullmatch(
                        r"subtitles_(searches|downloads|candidates|uploads)_total", n)}

        def expected(**values):
            return {(f"subtitles_{name}_total",
                     (("result", result), ("source", source))): value
                    for key, value in values.items()
                    for name, source, result in [key.split("_")]}

        first = expected(
            searches_stremio_found=3, searches_stremio_empty=1,
            searches_opensubtitles_empty=3, downloads_stremio_ok=3,
            candidates_stremio_synchronized=1, candidates_stremio_unsynchronized=1,
            candidates_stremio_invalid=1, uploads_stremio_synchronized=1,
            uploads_stremio_marked=1)
        self.assertEqual(counters(m), first, m.text)
        self.assertEqual(self.states(m),
                         {"missing": 1, "waiting": 2, "marked": 1, "synchronized": 1})
        self.assertEqual(m("library_videos"), 6)
        self.assert_errors(m)
        self.assertEqual((m("source_paused", source="stremio"),
                          m("source_paused", source="opensubtitles")), (0, 0))
        self.assertEqual(m("source_quota_remaining", source="stremio"), 147)
        self.assertIsNone(m.get("source_quota_remaining", source="opensubtitles"))
        self.assertEqual((m("passes_total", result="ok"),
                          m("passes_total", result="error")), (1, 0))
        self.assertEqual(m("pass_running"), 0)
        self.assertGreaterEqual(m("pass_duration_seconds"), 0)
        self.assertGreater(m("align_seconds_total"), 0)
        for name in ("last_pass_timestamp_seconds", "last_success_timestamp_seconds"):
            self.assertTrue(START <= m(name) < START + HOUR, (name, m(name)))

        self.now += 600                             # otro proceso, sin trabajo nuevo
        self.jf.items.remove(self.copying)
        self.execute("run", expect=0)
        m = self.metrics()
        self.assertEqual(counters(m), first, m.text)
        self.assertEqual(m("passes_total", result="ok"), 2)
        self.assertIn(m("library_videos_with_spanish"), (2, 3))  # con o sin el marcado
        self.assertGreaterEqual(m("last_success_timestamp_seconds"), START + 600)

        self.now += 600
        self.film("g-otro.mkv", Sub(1006))
        self.execute("run", expect=0)
        m = self.metrics()
        self.assertEqual(
            (m("searches_total", source="stremio", result="found"),
             m("downloads_total", source="stremio", result="ok"),
             m("uploads_total", source="stremio", result="synchronized")), (4, 4, 2),
            m.text)

    def test_los_errores_se_cuentan_por_su_causa(self):  # T99
        def search():
            self.stremio.fault = 500

        def download():
            self.sfiles.fault = 503

        def upload():
            self.jf.failing_uploads.add(self.jf.items[-1]["Id"])

        def aligner():
            Path(f"{self.record}.exit3").touch()

        def unreadable():
            os.chmod(self.jf.items[-1]["Path"], 0)

        for n, (case, kind, result) in enumerate((
                (search, "source", ("searches_total", "error")),
                (download, "source", ("downloads_total", "error")),
                (upload, "jellyfin", ("uploads_total", "error")),
                (aligner, "aligner", None),
                (unreadable, "file", None)), 1):
            with self.subTest(case.__name__):
                self.fresh()
                Path(f"{self.record}.exit3").unlink(missing_ok=True)
                self.film(f"v{n}.mkv", Sub(1000 + n))
                case()
                self.execute("run")
                m = self.metrics()
                self.assert_errors(m, **{kind: 1})
                if result:
                    self.assertEqual(m(result[0], source="stremio", result=result[1]), 1)
                self.assertEqual(m("source_paused", source="stremio"),
                                 int(kind == "source"), m.text)

    def test_cuota_y_pausa_de_cada_fuente(self):  # T99
        self.osub.remaining = 7
        self.video("a.mkv", Sub(1))
        self.execute("run", expect=0)
        self.assertEqual(self.metrics()("source_quota_remaining", source="opensubtitles"),
                         6)
        self.now += 13 * HOUR
        self.osub.remaining, self.osub.reset = 0, self.now + HOUR
        self.video("b.mkv", Sub(2))
        self.stremio.fault = 500
        self.film("c.mkv")
        self.execute("run")
        m = self.metrics()
        self.assertEqual(m("source_quota_remaining", source="opensubtitles"), 0, m.text)
        self.assertEqual((m("source_paused", source="stremio"),
                          m("source_paused", source="opensubtitles")), (1, 0), m.text)
        self.stremio.repair()
        self.now += 2 * HOUR
        self.execute("run")
        self.assertEqual(self.metrics()("source_paused", source="stremio"), 0)

    def test_un_error_fatal_queda_como_pasada_fallida(self):  # T99, T101
        self.film("v.mkv", Sub(1001))
        self.execute("run", expect=0)
        success = self.metrics()("last_success_timestamp_seconds")

        def login():
            self.write_secret("cuenta.json", json.dumps(
                {"username": "subtitulos", "password": "mala"}))

        def listing():
            self.jf.list_fails = True

        for n, fail in enumerate((listing, login), 1):
            with self.subTest(fail.__name__):
                self.jf.list_fails = False
                self.now += 600
                fail()
                self.execute("run", expect=1)
                m = self.metrics()
                self.assertEqual((m("passes_total", result="ok"),
                                  m("passes_total", result="error")), (1, n), m.text)
                self.assertEqual(m("errors_total", kind="jellyfin"), n, m.text)
                self.assertGreaterEqual(m("last_pass_timestamp_seconds"), self.now - 120)
                self.assertEqual(m("last_success_timestamp_seconds"), success)
                self.assertEqual(m("pass_running"), 0)
                # Lo contado antes no se pierde.
                self.assertEqual(
                    m("uploads_total", source="stremio", result="synchronized"), 1)

    def test_con_el_estado_apartado_los_contadores_vuelven_a_cero(self):  # T101
        self.film("v.mkv", Sub(1001))
        self.execute("run", expect=0)
        self.assertEqual(self.metrics().total("uploads_total"), 1)
        (self.state / "state.json").write_text("{roto")
        self.now += 600
        self.execute("run")
        m = self.metrics()
        for name in ("searches_total", "downloads_total", "candidates_total",
                     "uploads_total"):
            self.assertEqual(m.total(name), 0, (name, m.text))
        self.assert_errors(m, state=1)
        self.assertLessEqual(m.total("passes_total"), 1)

    def test_un_estado_sin_contadores_se_lee(self):  # T101
        (self.state / "state.json").write_text('{"version":1,"serial":0,"videos":{}}')
        self.film("v.mkv", Sub(1001))
        self.execute("run", expect=0)
        m = self.metrics()
        self.assertEqual(m("uploads_total", source="stremio", result="synchronized"), 1)
        self.assert_errors(m)

    def test_cpu_y_memoria_del_programa_y_de_sus_hijos(self):  # T99
        self.aligner_with(BUSY)
        seen = []
        for n in (1, 2, None):
            if n:
                self.film(f"v{n}.mkv", Sub(1000 + n))
            self.execute("run", expect=0)
            m = self.metrics()
            seen.append({p: (m("cpu_seconds_total", process=p),
                             m("memory_peak_bytes", process=p))
                         for p in ("self", "children")})
            self.now += 600
        first, second, idle = seen
        self.assertTrue(0 < first["self"][0] < 10, seen)
        self.assertTrue(0.08 <= first["children"][0] < 10, seen)
        self.assertGreater(second["children"][0], first["children"][0] + 0.08, seen)
        self.assertGreater(second["self"][0], first["self"][0], seen)
        for process in ("self", "children"):        # acumulados: nunca bajan
            self.assertGreaterEqual(idle[process][0], second[process][0], seen)
        # En bytes (getrusage da KiB): el alineador simulado ocupa 60 MB.
        self.assertTrue(1e6 < first["self"][1] < 1e9, seen)
        self.assertTrue(50e6 < first["children"][1] < 2e9, seen)

    def test_se_escribe_de_una_vez_durante_la_pasada_y_la_leen_otros(self):  # T99
        self.film("a.mkv", Sub(1001))
        self.film("b.mkv")                          # su búsqueda en la otra fuente espera
        self.osub.search_gate = gate = threading.Event()
        self.addCleanup(gate.set)
        texts, done = set(), threading.Event()

        def read():
            while not done.is_set():
                with contextlib.suppress(FileNotFoundError):
                    texts.add(self.prom.read_bytes())
                time.sleep(0.001)

        reader = threading.Thread(target=read)
        reader.start()
        self.addCleanup(reader.join)
        self.addCleanup(done.set)
        previous = os.umask(0o077)
        try:
            process = self.start(TIMEOUT_MS=8000, DEADLINE_MS=9000)
        finally:
            os.umask(previous)
        limit = time.monotonic() + 5
        while not self.osub.searches() and time.monotonic() < limit:
            self.assertIsNone(process.poll(), "la pasada terminó sin llegar a buscar")
            time.sleep(0.01)
        m = self.metrics()                          # al empezar y tras cada vídeo
        self.assertEqual(m("pass_running"), 1, m.text)
        self.assertEqual(m("uploads_total", source="stremio", result="synchronized"), 1)
        self.assertEqual(m("passes_total", result="ok"), 0)
        kept = self.tmp / "foto"
        os.link(self.prom, kept)                    # escrito en el sitio, cambiaría
        gate.set()
        out = process.communicate(timeout=10)[0]
        done.set()
        reader.join()
        self.records_of("run", b"", out)
        self.assertEqual(process.returncode, 0, out)
        self.assertEqual(kept.read_text(), m.text, "se reescribe el archivo en el sitio")
        for text in texts:
            parse_metrics(text.decode())            # nunca a medias
        self.assertEqual(self.metrics()("pass_running"), 0)
        self.assertEqual(self.prom.stat().st_mode & 0o777, 0o644)
        self.assertEqual([p.name for p in self.output.iterdir()], [self.prom.name])

    def test_sin_poder_escribirlas_avisa_una_vez_y_la_pasada_sigue(self):  # T99
        self.prom = self.tmp / "no-existe" / "subtitles.prom"
        items = [self.film(f"v{n}.mkv", Sub(1000 + n)) for n in (1, 2)]
        self.execute("run", expect=0)
        self.assertEqual([self.spanish(i) for i in items], [[("spa", None)]] * 2, self.log)
        self.assertEqual([r["level"] for r in self.records if r["level"] != "info"],
                         ["warn"], self.log)


class MedidasDeClean(Observed):
    def test_cuenta_lo_borrado_y_recuerda_la_ultima_vez_que_fue_bien(self):  # T100
        self.with_metrics = True
        for n in (1, 2):
            self.jf.add_item(self.media / f"{n}.mkv", [marked(), stream()])

        def clean(expect):
            self.execute("clean", expect=expect)
            m = self.metrics()
            return {k: m.get(f"clean_{k}") for k in (
                "last_pass_timestamp_seconds", "last_success_timestamp_seconds",
                "last_removed", "last_errors")}

        first = clean(0)
        self.assertTrue(START <= first["last_pass_timestamp_seconds"] < START + HOUR, first)
        self.assertEqual(first["last_success_timestamp_seconds"],
                         first["last_pass_timestamp_seconds"])
        self.assertEqual((first["last_removed"], first["last_errors"]), (2, 0))
        self.assertEqual(self.prom.stat().st_mode & 0o777, 0o644)
        self.now += HOUR
        second = clean(0)
        self.assertEqual((second["last_removed"], second["last_errors"]), (0, 0))
        success = second["last_success_timestamp_seconds"]
        self.assertGreaterEqual(success, START + HOUR)

        broken = self.jf.add_item(self.media / "3.mkv", [marked(), stream()])
        self.jf.failing_items.add(broken["Id"])
        for fail_listing in (False, True):
            with self.subTest(falla_la_lista=fail_listing):
                self.jf.list_fails = fail_listing
                self.now += HOUR
                failed = clean(1)
                self.assertGreaterEqual(failed["last_pass_timestamp_seconds"],
                                        self.now - 60, failed)
                self.assertEqual(failed["last_success_timestamp_seconds"], success)
                self.assertGreaterEqual(failed["last_errors"], 1)
                self.assertEqual(failed["last_removed"], 0)


class Repeticiones(Observed):
    def setUp(self):
        super().setUp()
        self.with_metrics = True

    def account(self, password):
        self.write_secret("os.json", json.dumps(
            {"username": "usuario", "password": password, "api_key": API_KEY}))

    def later(self, seconds=600):
        self.now += seconds
        self.log.clear()
        self.execute("run")

    def rejections(self):
        return [r["source"] for r in self.events("source_credentials_rejected")]

    def without_candidates(self):
        return [r["video"] for r in self.events("video_without_candidates")]

    def test_un_video_sin_subtitulos_se_avisa_una_vez_y_no_en_cada_busqueda(self):  # T104
        name = self.film("nada.mkv")["Name"]
        self.execute("run", expect=0)
        self.assertEqual(self.without_candidates(), [name], self.log)
        searches = 0
        for gap in (600, 25 * HOUR, 3 * DAY, 10 * DAY, 40 * DAY):
            with self.subTest(espera=gap):
                self.later(gap)
                searches += len(self.events("search_finished"))
                self.assertEqual(self.without_candidates(), [], self.log)
        self.assertTrue(searches, "no se volvió a buscar")

    def test_la_contrasena_rechazada_se_avisa_solo_cuando_cambia_algo(self):  # T104
        self.osub.password = "otra"
        self.video("a.mkv", Sub(1))
        self.film("b.mkv")
        self.film("c.mkv")
        self.execute("run")
        self.assertEqual(self.rejections(), ["opensubtitles"], self.log)
        errors = self.metrics()("errors_total", kind="source")
        for gap in (600, 600, 25 * HOUR, 600):
            with self.subTest("sin cambios", espera=gap):
                self.later(gap)
                self.assertEqual(self.rejections(), [], self.log)
                if gap == 600:
                    self.assertLessEqual(len(self.log), 2, self.log)
                # Las métricas lo siguen diciendo en cada pasada.
                before, errors = errors, self.metrics()("errors_total", kind="source")
                self.assertGreater(errors, before)
        with self.subTest("otras credenciales, también rechazadas"):
            self.account("tampoco-esta")
            self.later()
            self.assertEqual(self.rejections(), ["opensubtitles"], self.log)
            self.later()
            self.assertEqual(self.rejections(), [], self.log)
        with self.subTest("aceptadas y más tarde rechazadas"):
            self.osub.password = OS_PASSWORD
            self.account(OS_PASSWORD)
            self.later()
            self.assertEqual(self.rejections(), [], self.log)
            self.assertEqual(len(self.events("subtitle_uploaded")), 1, self.log)
            self.account("otra-vez-mal")
            self.video("d.mkv", Sub(2))
            self.later()
            self.assertEqual(self.rejections(), ["opensubtitles"], self.log)

    def test_con_una_fuente_pendiente_una_pasada_sin_trabajo_escribe_dos_lineas(self):  # T104
        for source in self.sources:
            with self.subTest(source.name):
                self.fresh()
                self.film("b.mkv")
                self.film("c.mkv")
                source.break_down()
                self.execute("run")
                warned = self.without_candidates()
                for gap in (600, 600, 600, 2 * HOUR, 600):
                    self.later(gap)
                    warned += self.without_candidates()
                    if gap == 600:
                        self.assertLessEqual(len(self.log), 2, self.log)
                        self.assertEqual(
                            self.metrics()("source_paused", source=source.name), 1)
                self.assertEqual(len(warned), len(set(warned)), (warned, "repetidos"))

    def test_el_archivo_de_credenciales_mal_escrito_se_avisa_en_cada_pasada(self):  # T104
        self.write_secret("os.json", "SECRETA-sin-formato")
        self.film("v.mkv", Sub(1001))
        for _ in range(3):
            self.later()
            self.assertEqual(len(self.events("credentials_file_invalid")), 1, self.log)
        self.assertNotIn(b"SECRETA", self.everything)


if __name__ == "__main__":
    unittest.main()
