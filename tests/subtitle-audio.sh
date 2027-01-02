#!/usr/bin/env bash
# Prueba "jellyfin-subtitles align" con ffmpeg de verdad: MKV con 5.1 y varias pistas, sin audio,
# truncado y un ffmpeg colgado. El audio sintético sale de test_subtitle_align.py.
# Uso: SUBTITLES_BIN=/ruta/jellyfin-subtitles tests/subtitle-audio.sh
# El ejecutable debe estar compilado con la feature test-hooks (espera corta a ffmpeg).
set -euo pipefail
if [[ -z "${SUBTITLES_BIN:-}" ]]; then
  echo "falta la variable SUBTITLES_BIN con la ruta de jellyfin-subtitles" >&2
  exit 1
fi
SUBTITLES_BIN=$(realpath -- "$SUBTITLES_BIN")
export SUBTITLES_BIN
cd "$(dirname "${BASH_SOURCE[0]}")/.."

ffmpeg=$(guix build ffmpeg | grep -v -- '-debug$' | head -n 1)/bin/ffmpeg
guix shell python python-numpy -- python3 -I -B - "$ffmpeg" <<'PY'
import os
import pathlib
import shutil
import subprocess
import sys
import time
import unittest

sys.path.insert(0, os.getcwd())
import test_subtitle_align as t

FFMPEG = sys.argv[1]
DURATION = 15 * 60
VIDEO = ["-f", "lavfi", "-i", f"color=s=64x48:r=1:d={DURATION}"]


def ffmpeg(*args):
    subprocess.run([FFMPEG, "-nostdin", "-v", "error", "-y", *map(str, args)], check=True)


def path(name):
    return pathlib.Path(t.TMP.name, name)


def raw(name, pcm):
    pcm.tofile(path(name))
    return ["-f", "s16le", "-ar", "8000", "-ac", "1", "-i", path(name)]


def setUpModule():
    global IDEAL, MAIN, DECOY
    t.setUpModule()
    lines = t.timeline(31, DURATION)
    IDEAL = t.cues_for(lines, 31)
    MAIN = raw("principal.pcm", t.render(lines, DURATION, 31))
    # La pista señuelo habla 40 s más tarde: quien la use corregirá mal.
    late = [(a + 40, b + 40) for a, b in lines if b + 40 < DURATION]
    DECOY = raw("senuelo.pcm", t.render(late, DURATION, 32))


def tearDownModule():
    t.tearDownModule()


def two_tracks(name, first, second):
    """MKV con dos pistas (origen, disposición "5.1" o "estéreo"); la segunda es la predeterminada."""
    surround = "pan=5.1|FL=0.05*c0|FR=0.05*c0|FC=c0|LFE=0*c0|BL=0.05*c0|BR=0.05*c0"
    mkv = path(name)
    args = [*VIDEO, *first[0], *second[0], "-map", "0:v", "-map", "1:a", "-map", "2:a",
            "-c:v", "mpeg4"]
    for i, (_, layout) in enumerate((first, second)):
        args += ([f"-filter:a:{i}", surround, f"-c:a:{i}", "ac3"] if layout == "5.1"
                 else [f"-ac:a:{i}", "2", f"-c:a:{i}", "ac3"])
        args += [f"-ar:a:{i}", "48000"]
    ffmpeg(*args, "-disposition:a:0", "0", "-disposition:a:1", "default", mkv)
    return mkv


class FfmpegDeVerdad(t.Base):
    def synced(self, mkv):
        verdict, out = t.result(*t.run(mkv, t.srt(t.moved(IDEAL, 9)), ffmpeg=FFMPEG, timeout=120))
        self.assertEqual([c[2] for c in out], [c[2] for c in IDEAL])
        good = [abs(a - x) < 0.5 for (a, _, _), (x, _, _) in zip(out, IDEAL)]
        self.assertGreaterEqual(sum(good) / len(good), 0.97, verdict)
        self.assertTrue(verdict["confident"], verdict)

    def test_usa_la_pista_5_1_predeterminada_y_no_la_primera(self):  # T15
        self.synced(two_tracks("a.mkv", (DECOY, "estéreo"), (MAIN, "5.1")))

    def test_usa_la_pista_predeterminada_aunque_otra_tenga_mas_canales(self):  # T15
        self.synced(two_tracks("b.mkv", (DECOY, "5.1"), (MAIN, "estéreo")))

    def test_un_video_sin_audio_no_es_fiable_y_conserva_los_tiempos(self):  # T16
        mkv = path("mudo.mkv")
        ffmpeg(*VIDEO, "-c:v", "mpeg4", mkv)
        given = t.srt(t.moved(IDEAL, 9))
        verdict, out = t.result(*t.run(mkv, given, ffmpeg=FFMPEG))
        self.assertFalse(verdict["confident"], verdict)
        self.assertOriginalTimes(out, t.parse_srt(given))

    def test_un_video_truncado_es_un_fallo_tecnico(self):  # T16
        whole, cut = path("entero.mkv"), path("truncado.mkv")
        ffmpeg(*VIDEO, *MAIN, "-c:v", "mpeg4", "-c:a", "ac3", whole)
        data = whole.read_bytes()
        cut.write_bytes(data[:len(data) // 2])
        given = t.srt(t.moved(IDEAL, 9))
        t.result(*t.run(whole, given, ffmpeg=FFMPEG))  # control: entero sale con 0
        process, _ = t.run(cut, given, ffmpeg=FFMPEG)
        self.assertEqual(process.returncode, 3, process.stderr[-2000:])

    def test_un_ffmpeg_colgado_es_un_fallo_tecnico_dentro_del_limite(self):  # T16
        sleep, head = shutil.which("sleep"), shutil.which("head")
        mkv = path("colgado.mkv")
        mkv.write_bytes(b"x")
        for name, before in (("sin escribir nada", ""),
                             ("a mitad del audio", f"{head} -c 160000 /dev/zero\n")):
            with self.subTest(name):
                hung = path("ffmpeg-colgado")
                hung.write_text(f"#!/bin/sh\n{before}exec {sleep} 120\n")
                hung.chmod(0o755)
                started = time.monotonic()
                process, _ = t.run(mkv, t.srt(IDEAL), ffmpeg=hung, timeout=30,
                                   env={"SUBTITLES_FFMPEG_TIMEOUT": "2"})
                self.assertEqual(process.returncode, 3, process.stderr[-2000:])
                self.assertLess(time.monotonic() - started, 15)


unittest.main(argv=["subtitle-audio"], verbosity=2)
PY
