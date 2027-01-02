"""Pruebas de caja negra de "jellyfin-subtitles align", con un ffmpeg simulado.

    SUBTITLES_BIN=/ruta/jellyfin-subtitles python3 -m unittest -v test_subtitle_align

Las pruebas necesitan python-numpy para sintetizar el audio; el programa, no. Conviene un
ejecutable optimizado (release con la feature test-hooks): los plazos cuentan con ello.

Contrato:  $SUBTITLES_BIN align --ffmpeg RUTA VIDEO ENTRADA.srt SALIDA.srt
    0: JSON {"confident", "score", "agree", "coverage"} en stdout y SALIDA.srt en UTF-8.
    2: el SRT no vale.  3: fallo técnico.
Gancho de prueba (solo con la feature de cargo test-hooks): SUBTITLES_FFMPEG_TIMEOUT, en
segundos, acorta la espera máxima a ffmpeg; lo usa tests/subtitle-audio.sh.

Lo que el ffmpeg simulado entiende, y por tanto lo que hay que pedirle:

    RUTA [opciones] -i VIDEO [opciones] -ac 1 -ar 8000 -f s16le -

- La salida es el último argumento: "-" o "pipe:1". Escribe PCM de 16 bits con signo,
  little-endian, mono, 8000 Hz. Sin "-ac 1", "-ar 8000" y "-f s16le" termina con error.
- VIDEO puede llevar el prefijo "file:".
- Admite -ss y -t en segundos. Las demás opciones (-v, -nostdin, -map, -vn, -af...) se
  aceptan y no hacen nada: el audio sale sin filtrar.
- Sin salida (solo "-i VIDEO") describe una pista de audio por stderr y sale con 1,
  como el de verdad.

El audio es sintético y con semilla: voz con sílabas, ruido de fondo, música y golpes
más fuertes que la voz, frases sin subtítulo y subtítulos sin voz. Cada subtítulo empieza
un poco antes que su frase y acaba un poco después, como los de verdad.
"""
import functools
import io
import json
import math
import os
import pathlib
import re
import subprocess
import sys
import tempfile
import unittest
import zipfile

import numpy as np

# Memoria residente máxima de T17. El PCM de 3,5 h ocupa 200 MB (el doble en coma flotante),
# así que quien lo cargue entero no cabe. Por bloques, un programa nativo guarda unos pocos
# valores por ventana de audio y las FFT de la correlación: decenas de MB.
MEMORY_LIMIT = 150 * 1024 * 1024
# Lanza el programa desde un proceso pequeño para medirlo: en Linux, el pico de un hijo
# arranca en la memoria de quien lo crea, y el de estas pruebas es grande.
MEASURE = """
import os, sys
pid = os.posix_spawn(sys.argv[2], sys.argv[2:], os.environ)
_, status, usage = os.wait4(pid, 0)
with open(sys.argv[1], "w") as f:
    f.write(str(usage.ru_maxrss * 1024))
code = os.waitstatus_to_exitcode(status)
sys.exit(code if code >= 0 else 128 - code)
"""
RATE = 8000
LONG = 22 * 60  # un episodio
PAL, FILM, NTSC = 25.0, 24.0, 24000 / 1001

FAKE_FFMPEG = r'''
import sys
args = sys.argv[1:]

def die(text):
    sys.stderr.write(text + "\n")
    sys.exit(1)

def value(name):
    return args[args.index(name) + 1] if name in args else None

video = value("-i")
if video is None:
    die("ffmpeg simulado: falta -i")
video = video[5:] if video.startswith("file:") else video
with open(video) as f:
    pcm = f.read()
if args.index("-i") + 2 == len(args):
    die("Input #0, matroska,webm, from '%s':\n  Stream #0:0: Audio: flac, 8000 Hz, mono, s16 (default)\n"
        "At least one output file must be specified" % video)
if args[-1] not in ("-", "pipe:1"):
    die("ffmpeg simulado: la salida debe ser '-' o 'pipe:1', al final")
for name, wanted in (("-ac", "1"), ("-ar", "8000"), ("-f", "s16le")):
    if value(name) != wanted:
        die("ffmpeg simulado: falta %s %s" % (name, wanted))
left = int(float(value("-t")) * 8000) * 2 if "-t" in args else None
with open(pcm, "rb") as f:
    if "-ss" in args:
        f.seek(int(float(value("-ss")) * 8000) * 2)
    while left is None or left > 0:
        block = f.read(65536 if left is None else min(65536, left))
        if not block:
            break
        sys.stdout.buffer.write(block)
        if left is not None:
            left -= len(block)
'''


# --- Audio y subtítulos sintéticos ---------------------------------------------------

def timeline(seed, duration, start=60.0):
    """Frases (inicio, fin) agrupadas en escenas, con pausas largas entre ellas."""
    rng = np.random.default_rng(seed)
    lines, t = [], start
    while True:
        for _ in range(int(rng.integers(3, 16))):
            length = rng.uniform(0.8, 4.0)
            if t + length > duration - 2:
                return lines
            lines.append((t, t + length))
            t += length + min(rng.exponential(0.9) + 0.15, 5.0)
        t += rng.uniform(4, 30) if duration > 200 else rng.uniform(1, 4)


def cues_for(lines, seed):
    """El subtítulo ideal de esas frases: es la referencia de todas las pruebas."""
    rng = np.random.default_rng(seed + 1)
    cues = []
    for i, (a, b) in enumerate(lines):
        start, end = a - rng.uniform(0, 0.2), b + rng.uniform(0.1, 0.45)
        if i + 1 < len(lines):
            end = min(end, lines[i + 1][0] - 0.15)
        cues.append((start, end, f"Frase {seed}-{i}: ¿qué pasó allí?"))
    return cues


@functools.lru_cache(maxsize=None)
def syllables():
    rng = np.random.default_rng(99)
    pool = []
    for _ in range(60):
        n = int(rng.uniform(0.12, 0.28) * RATE)
        t = np.arange(n) / RATE
        f0 = rng.uniform(100, 230) * (1 + rng.uniform(-0.15, 0.15) * t)
        phase = 2 * np.pi * np.cumsum(f0) / RATE
        first, second = rng.uniform(350, 800), rng.uniform(1000, 2400)
        wave = np.zeros(n)
        for h in range(1, int(3200 / f0.max()) + 1):
            f = h * f0[0]
            gain = math.exp(-((f - first) / 200) ** 2) + 0.6 * math.exp(-((f - second) / 300) ** 2)
            wave += (gain + 0.03) * np.sin(h * phase)
        wave += 0.15 * rng.standard_normal(n)
        wave *= np.sin(np.pi * np.arange(n) / n) ** 0.6
        pool.append((wave / np.sqrt(np.mean(wave ** 2))).astype(np.float32))
    return pool


def speak(audio, a, b, level, rng):
    pool = syllables()
    i, end = int(a * RATE), min(int(b * RATE), len(audio))
    while i < end:
        s = pool[rng.integers(len(pool))][:end - i]
        audio[i:i + len(s)] += level * s
        i += len(s) + int(rng.uniform(0, 0.07) * RATE)


def render(lines, duration, seed):
    """PCM int16 mono a 8 kHz con esas frases y todo lo que no es voz."""
    rng = np.random.default_rng(seed + 2)
    n = int(duration * RATE)
    noise = rng.standard_normal(60 * RATE).astype(np.float32)
    audio = np.tile(noise, n // len(noise) + 1)[:n]
    block = 5 * RATE
    for i in range(0, n, block):  # el ruido de fondo sube y baja
        audio[i:i + block] *= rng.uniform(40, 250)
    # Música: acordes largos, a menudo más fuertes que la voz y a veces bajo el diálogo.
    t = np.arange(4 * RATE) / RATE
    chords = [sum(np.sin(2 * np.pi * f * k * t) / k for f in (root, root * 1.26, root * 1.5)
                  for k in (1, 2, 3)).astype(np.float32) for root in (196.0, 262.0, 330.0)]
    when = 0.0
    while when < duration:
        length, level = rng.uniform(8, 35), rng.uniform(400, 2500)
        for i in range(int(when * RATE), min(int((when + length) * RATE), n), 4 * RATE):
            chunk = chords[rng.integers(3)][:n - i]
            audio[i:i + len(chunk)] += level * chunk
        when += length + rng.uniform(20, 90)
    for when in rng.uniform(0, max(duration - 2, 1), int(duration / 25)):  # golpes
        i = int(when * RATE)
        bang = noise[:int(rng.uniform(0.1, 1.2) * RATE)][:n - i]
        audio[i:i + len(bang)] += bang * np.linspace(rng.uniform(2000, 6000), 0, len(bang),
                                                     dtype=np.float32)
    for a, b in lines:
        if rng.random() > 0.04:  # algún subtítulo no es voz
            speak(audio, a, b, rng.uniform(900, 2800), rng)
    for when in rng.uniform(0, max(duration - 3, 1), int(len(lines) * 0.08)):  # voz sin subtítulo
        speak(audio, when, when + rng.uniform(0.5, 2), rng.uniform(500, 1500), rng)
    return np.clip(audio, -32000, 32000).astype("<i2")


# --- SRT -------------------------------------------------------------------------------

def stamp(t):
    ms = int(round(t * 1000))
    return f"{ms // 3600000:02}:{ms // 60000 % 60:02}:{ms // 1000 % 60:02},{ms % 1000:03}"


def srt(cues):
    return "".join(f"{i}\n{stamp(a)} --> {stamp(b)}\n{text}\n\n"
                   for i, (a, b, text) in enumerate(cues, 1))


def parse_srt(text):
    cues = []
    for block in re.split(r"\n\s*\n", text.replace("\r\n", "\n").strip()):
        rows = block.split("\n")
        at = next((i for i, row in enumerate(rows) if "-->" in row), None)
        if at is None:
            raise AssertionError(f"bloque de SRT sin tiempos: {block!r}")
        m = re.fullmatch(r"\s*(\d+):(\d\d):(\d\d),(\d{3}) --> (\d+):(\d\d):(\d\d),(\d{3})\s*",
                         rows[at])
        if not m:
            raise AssertionError(f"tiempos mal escritos: {rows[at]!r}")
        h, mi, s, ms, h2, mi2, s2, ms2 = map(int, m.groups())
        cues.append((h * 3600 + mi * 60 + s + ms / 1000, h2 * 3600 + mi2 * 60 + s2 + ms2 / 1000,
                     "\n".join(rows[at + 1:])))
    return cues


def moved(cues, shift=0.0, ratio=1.0):
    return [(a * ratio + shift, b * ratio + shift, text) for a, b, text in cues]


# --- Vídeos de prueba ------------------------------------------------------------------

TMP = None


def setUpModule():
    global TMP
    TMP = tempfile.TemporaryDirectory()
    ffmpeg = pathlib.Path(TMP.name, "ffmpeg")
    ffmpeg.write_text(f"#!{sys.executable} -IS\n{FAKE_FFMPEG}")
    ffmpeg.chmod(0o755)


def tearDownModule():
    TMP.cleanup()
    for f in (video, long_video, aligned):
        f.cache_clear()


def make_video(name, pcm):
    path = pathlib.Path(TMP.name, f"{name}.pcm")
    pcm.tofile(path)
    mkv = pathlib.Path(TMP.name, f"{name}.mkv")
    mkv.write_text(str(path))
    return mkv


@functools.lru_cache(maxsize=None)
def video(seed=1, duration=LONG):
    """(ruta del vídeo, su subtítulo ideal)."""
    lines = timeline(seed, duration, start=60.0 if duration > 300 else 3.0)
    return make_video(f"v{seed}-{duration}", render(lines, duration, seed)), cues_for(lines, seed)


@functools.lru_cache(maxsize=None)
def long_video():
    duration = int(3.5 * 3600)
    lines = timeline(7, duration)
    return make_video("larga", render(lines, duration, 7)), cues_for(lines, 7)


def binary():
    name = os.environ.get("SUBTITLES_BIN")
    if not name:
        raise AssertionError("falta la variable SUBTITLES_BIN con la ruta de jellyfin-subtitles")
    path = pathlib.Path(name).resolve()
    if not (path.is_file() and os.access(path, os.X_OK)):
        raise AssertionError(f"SUBTITLES_BIN no es un ejecutable: {path}")
    return str(path)


def run(mkv, data, env=None, timeout=60, ffmpeg=None, peak=None):
    """Ejecuta el alineador; devuelve (proceso, ruta de salida).

    Con peak (una ruta), anota ahí la memoria residente máxima en bytes.
    """
    program = binary()
    work = pathlib.Path(tempfile.mkdtemp(dir=TMP.name))
    source, output = work / "entrada.srt", work / "salida.srt"
    source.write_bytes(data if isinstance(data, bytes) else data.encode())
    command = [program, "align", "--ffmpeg", str(ffmpeg or pathlib.Path(TMP.name, "ffmpeg")),
               str(mkv), str(source), str(output)]
    if peak:
        command = [sys.executable, "-IS", "-c", MEASURE, str(peak), *command]
    process = subprocess.run(command, capture_output=True, timeout=timeout,
                             env=dict(os.environ, **(env or {})))
    return process, output


def reject_constant(name):
    raise AssertionError(f"el JSON lleva {name}")


def result(process, output):
    """Comprueba que terminó bien y devuelve (veredicto, líneas de salida)."""
    stderr = process.stderr.decode(errors="replace")
    if process.returncode != 0:
        raise AssertionError(f"salió con {process.returncode}:\n{stderr[-2000:]}")
    verdict = json.loads(process.stdout, parse_constant=reject_constant)
    if not isinstance(verdict.get("confident"), bool):
        raise AssertionError(f"confident no es un booleano: {verdict}")
    for key in ("score", "agree", "coverage"):
        value = verdict.get(key)
        if not isinstance(value, (int, float)) or not math.isfinite(value):
            raise AssertionError(f"{key} no es un número: {verdict}")
    text = output.read_bytes().decode("utf-8-sig")
    return verdict, parse_srt(text) if text.strip() else []


@functools.lru_cache(maxsize=None)
def aligned(mkv, text):
    return result(*run(mkv, text))


class Base(unittest.TestCase):
    def assertSynced(self, mkv, ideal, damaged):
        verdict, out = aligned(mkv, srt(damaged))
        self.assertEqual([c[2] for c in out], [c[2] for c in ideal], "se ha perdido texto")
        good = [abs(a - x) < 0.5 and abs(b - y) < 0.5 for (a, b, _), (x, y, _) in zip(out, ideal)]
        self.assertGreaterEqual(sum(good) / len(good), 0.97,
                                f"líneas a menos de 0,5 s; {verdict}")
        self.assertTrue(verdict["confident"], verdict)

    def assertOriginalTimes(self, out, given):
        self.assertEqual(len(out), len(given))
        for (a, b, text), (x, y, wanted) in zip(out, given):
            self.assertEqual(text, wanted)
            self.assertAlmostEqual(a, x, delta=0.002, msg=f"se ha movido: {text}")
            self.assertAlmostEqual(b, y, delta=0.002, msg=f"se ha movido: {text}")

    def assertNotConfident(self, mkv, cues):
        verdict, out = aligned(mkv, srt(cues))
        self.assertFalse(verdict["confident"], verdict)
        self.assertOriginalTimes(out, parse_srt(srt(cues)) if cues else [])


class Sincronizacion(Base):
    def test_corrige_un_subtitulo_retrasado_7_3_segundos(self):  # T1
        mkv, ideal = video()
        self.assertSynced(mkv, ideal, moved(ideal, 7.3))

    def test_corrige_un_subtitulo_adelantado_45_segundos(self):  # T1
        mkv, ideal = video()
        self.assertSynced(mkv, ideal, moved(ideal, -45))

    def test_corrige_las_diferencias_de_velocidad_entre_23_976_24_y_25(self):  # T2
        mkv, ideal = video()
        for source, target in ((PAL, NTSC), (NTSC, PAL), (PAL, FILM), (FILM, PAL),
                               (FILM, NTSC), (NTSC, FILM)):
            with self.subTest(de=round(source, 3), a=round(target, 3)):
                self.assertSynced(mkv, ideal, moved(ideal, ratio=source / target))

    def test_corrige_un_corte_de_12_segundos_a_mitad(self):  # T3
        mkv, ideal = video()
        damaged = [(a + d, b + d, t) for a, b, t in ideal for d in [12 if a > LONG / 2 else 0]]
        self.assertSynced(mkv, ideal, damaged)

    def test_corrige_dos_cortes(self):  # T3
        mkv, ideal = video()
        damaged = [(a + d, b + d, t) for a, b, t in ideal
                   for d in [0 if a < LONG / 3 else 12 if a < 2 * LONG / 3 else 21]]
        self.assertSynced(mkv, ideal, damaged)

    def test_no_mueve_un_subtitulo_ya_sincronizado(self):  # T4
        mkv, ideal = video()
        verdict, out = aligned(mkv, srt(ideal))
        self.assertTrue(verdict["confident"], verdict)
        given = parse_srt(srt(ideal))
        self.assertEqual([c[2] for c in out], [c[2] for c in given])
        worst = max(max(abs(a - x), abs(b - y)) for (a, b, _), (x, y, _) in zip(out, given))
        self.assertLessEqual(worst, 0.2)

    def test_corrige_un_desfase_de_290_segundos(self):  # T9
        mkv, ideal = video()
        self.assertSynced(mkv, ideal, moved(ideal, 290))


class SinConfianza(Base):
    def test_no_se_fia_del_subtitulo_de_otro_video(self):  # T5
        mkv, _ = video()
        for seed in (21, 22):
            with self.subTest(seed=seed):
                self.assertNotConfident(mkv, cues_for(timeline(seed, LONG), seed))

    def test_no_se_fia_con_un_video_de_dos_minutos(self):  # T6
        mkv, ideal = video(3, 120)
        self.assertNotConfident(mkv, moved(ideal, 3))

    def test_no_se_fia_si_al_video_le_faltan_60_segundos(self):  # T7
        mkv, ideal = video()
        # El subtítulo es de una versión con una escena de 60 s que este vídeo no tiene.
        extra = [(LONG / 2 + 3 * i, LONG / 2 + 3 * i + 2, f"Escena cortada {i}") for i in range(20)]
        damaged = ([c for c in ideal if c[0] < LONG / 2] + extra
                   + moved([c for c in ideal if c[0] >= LONG / 2], 60))
        self.assertNotConfident(mkv, damaged)

    def test_no_se_fia_si_al_subtitulo_le_faltan_60_segundos(self):  # T7
        mkv, ideal = video()
        damaged = ([c for c in ideal if c[0] < LONG / 2]
                   + moved([c for c in ideal if c[0] >= LONG / 2 + 60], -60))
        self.assertNotConfident(mkv, damaged)

    def test_no_se_fia_de_una_mezcla_de_dos_episodios(self):  # T7
        mkv, ideal = video()
        other = cues_for(timeline(23, LONG), 23)
        self.assertNotConfident(mkv, [c for c in ideal if c[0] < LONG / 2]
                                + [c for c in other if c[0] >= LONG / 2 + 5])

    def test_no_se_fia_de_un_subtitulo_que_solo_cubre_la_mitad(self):  # T8
        mkv, ideal = video()
        self.assertNotConfident(mkv, moved([c for c in ideal if c[1] < LONG / 2], 4))

    def test_no_se_fia_de_un_desfase_de_320_segundos(self):  # T9
        mkv, ideal = video()
        self.assertNotConfident(mkv, moved(ideal, 320))

    def test_aguanta_un_subtitulo_sin_lineas_o_con_muy_pocas(self):  # T10
        mkv, ideal = video()
        for name, cues in (("0", []), ("1", ideal[:1]), ("3", ideal[:3]),
                           ("muy espaciadas", ideal[::len(ideal) // 5])):
            with self.subTest(lineas=name):
                self.assertNotConfident(mkv, moved(cues, 5))

    def test_aguanta_un_video_en_silencio(self):  # T10
        _, ideal = video()
        mkv = make_video("silencio", np.zeros(LONG * RATE, "<i2"))
        self.assertNotConfident(mkv, moved(ideal, 5))

    def test_conserva_los_tiempos_originales_cuando_no_se_fia(self):  # T12
        mkv, _ = video()
        cues = cues_for(timeline(21, LONG), 21)
        _, out = aligned(mkv, srt(cues))
        self.assertOriginalTimes(out, parse_srt(srt(cues)))


class Formato(Base):
    def test_los_tiempos_corregidos_son_validos_y_no_se_pierde_texto(self):  # T11
        mkv, ideal = video()
        ideal = list(ideal)
        ideal[1] = (ideal[1][0], ideal[1][1], "<i>Primera línea.</i>\n- Segunda línea.")
        # Rótulos iniciales que, al deshacer el retraso de 45 s, caerían antes de cero.
        credits = [(2.0, 4.0, "Subtítulos de prueba"), (10.0, 12.0, "Capítulo uno")]
        given = credits + moved(ideal, 45)
        verdict, out = aligned(mkv, srt(given))
        self.assertTrue(verdict["confident"], verdict)

        def plain(text):
            return re.sub(r"<[^>]*>", "", text)

        self.assertEqual([plain(c[2]) for c in out], [plain(c[2]) for c in given])
        for a, b, text in out:
            self.assertGreaterEqual(a, 0, text)
            self.assertLess(a, b, text)
        starts = [c[0] for c in out]
        self.assertEqual(starts, sorted(starts))

    def test_lee_utf8_con_y_sin_bom_cp1252_y_crlf_y_escribe_utf8(self):  # T13
        mkv, ideal = video(3, 120)
        words = "¿Qué pasó, señor Núñez? – “Nada”… ¡Ñandú, pingüino!"
        cues = [(a, b, f"{i}: {words}") for i, (a, b, _) in enumerate(ideal)]
        text = srt(cues)
        crlf = text.replace("\n", "\r\n")
        for name, data in (("utf-8", text.encode()), ("utf-8 con BOM", text.encode("utf-8-sig")),
                           ("cp1252", text.encode("cp1252")),
                           ("utf-8 CRLF", crlf.encode()),
                           ("cp1252 CRLF", crlf.encode("cp1252"))):
            with self.subTest(name):
                process, output = run(mkv, data)
                result(process, output)
                written = output.read_bytes().decode("utf-8-sig")  # falla si no es UTF-8
                self.assertEqual([c[2] for c in parse_srt(written)], [c[2] for c in cues])
                self.assertNotIn("\r\r", written)

    def test_rechaza_con_salida_2_lo_que_no_es_un_subtitulo_valido(self):  # T14
        mkv, ideal = video(3, 120)
        good = srt(ideal)
        result(*run(mkv, good))  # control: el mismo vídeo con un SRT bueno sale con 0

        def zipped(method):
            buffer = io.BytesIO()
            with zipfile.ZipFile(buffer, "w", method) as z:
                z.writestr("subtitulo.srt", good)
            return buffer.getvalue()

        def blocks(start, end):
            return "".join(f"{i}\n{start} --> {end}\nHola\n\n" for i in range(1, 30)).encode()

        cases = {
            "página HTML": b"<!DOCTYPE html>\n<html><head><title>429</title></head>"
                           b"<body>Too Many Requests</body></html>\n",
            "ZIP comprimido": zipped(zipfile.ZIP_DEFLATED),
            "ZIP sin comprimir": zipped(zipfile.ZIP_STORED),
            "binario": np.random.default_rng(5).bytes(100_000),
            "texto sin tiempos": b"Esto no es un subtitulo.\n" * 20,
            "minutos y segundos imposibles": blocks("00:99:99,000", "00:99:99,500"),
            "fin antes del inicio": blocks("00:00:50,000", "00:00:10,000"),
            "horas gigantes": blocks("999999999:00:00,000", "999999999:00:02,000"),
            "20 MB": (good * (20_000_000 // len(good.encode()) + 1)).encode(),
        }
        for name, data in cases.items():
            with self.subTest(name):
                process, _ = run(mkv, data, timeout=20)
                self.assertEqual(process.returncode, 2, process.stderr[-2000:])


class Recursos(Base):
    def test_alinea_tres_horas_y_media_con_poca_memoria(self):  # T17
        mkv, ideal = long_video()
        peak = pathlib.Path(TMP.name, "pico")
        process, output = run(mkv, srt(moved(ideal, 11)), timeout=90, peak=peak)
        verdict, out = result(process, output)
        used = int(peak.read_text())
        self.assertLessEqual(used, MEMORY_LIMIT, f"pico de {used >> 20} MiB: hay que ir por bloques")
        good = [abs(a - x) < 0.5 for (a, _, _), (x, _, _) in zip(out, ideal)]
        self.assertEqual(len(out), len(ideal))
        self.assertGreaterEqual(sum(good) / len(good), 0.97, verdict)
        self.assertTrue(verdict["confident"], verdict)


if __name__ == "__main__":
    unittest.main()
