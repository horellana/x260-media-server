import contextlib
import importlib.util
import io
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest

spec = importlib.util.spec_from_file_location(
    "metrics", pathlib.Path(__file__).with_name("x260-metrics.py"))
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


class StallTest(unittest.TestCase):
    def feed(self, samples):
        s = m.Stalls()
        for done, pending in samples:
            s.sample({"sda": (done, pending)}, 1.0)
        return s.count["sda"], s.seconds["sda"]

    def test_a_long_pause_counts_once_with_its_whole_duration(self):
        self.assertEqual(self.feed([(5, 1)] * 15 + [(9, 1)]), (1, 14.0))

    def test_an_idle_disk_is_not_paused(self):
        self.assertEqual(self.feed([(5, 0)] * 15), (0, 0.0))

    def test_a_busy_disk_is_not_paused(self):
        self.assertEqual(self.feed([(i, 4) for i in range(15)]), (0, 0.0))

    def test_two_pauses(self):
        self.assertEqual(self.feed([(5, 1)] * 5 + [(6, 1)] * 5), (2, 8.0))

    def test_a_disk_can_disappear_and_return(self):
        s = m.Stalls()
        for disks in ({"sdb": (5, 1)}, {}, {"sdb": (1, 1)}, {"sdb": (2, 1)}):
            s.sample(disks, 1.0)
        self.assertEqual(s.count["sdb"], 0)


class ParseTest(unittest.TestCase):
    def test_diskstats_only_whole_disks(self):
        text = ("8 0 sda 10 0 0 0 20 0 0 0 3 0 0 5 0 0 0 7 0\n"
                "8 1 sda1 1 0 0 0 1 0 0 0 0 0 0 0 0 0 0 0 0\n"
                "251 0 zram0 1 0 0 0 1 0 0 0 0 0 0 0 0 0 0 0 0\n")
        self.assertEqual(m.parse_diskstats(text), {"sda": (42, 3)})

    def test_energy_counter_wraps(self):
        e = m.Energy()
        for value in (90, 95, 5):
            e.sample("psys", value, 100)
        self.assertEqual(e.total["psys"], 15)

    def test_idle_time_adds_all_the_processors_in_seconds(self):
        with tempfile.TemporaryDirectory() as root:
            for cpu, state, name, time in (("cpu0", "state0", "POLL", 9),
                                           ("cpu0", "state8", "C10", 1500000),
                                           ("cpu1", "state8", "C10", 500000)):
                d = pathlib.Path(root, cpu, "cpuidle", state)
                d.mkdir(parents=True)
                (d / "name").write_text(name + "\n")
                (d / "time").write_text(f"{time}\n")
            self.assertEqual(m.idle_seconds(root), {"POLL": 9e-06, "C10": 2.0})

    def test_idle_time_without_cpuidle(self):
        self.assertEqual(m.idle_seconds("/no-existe"), {})

    def test_gpu_engines(self):
        with tempfile.TemporaryDirectory() as root:
            for name, config in (("vcs0-busy", 0x2000), ("rcs0-busy", 0), ("vcs0-wait", 1)):
                pathlib.Path(root, name).write_text(f"config=0x{config:x}\n")
            self.assertEqual(m.gpu_engines(root), {"video": 0x2000, "3d": 0})

    def gpu_with(self, value, device="0x1916"):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        pathlib.Path(root.name, "device").write_text(device + "\n")
        with open(os.path.join(root.name, "resource0"), "wb") as f:
            f.seek(m.GPU_TEMPERATURE)
            f.write(value.to_bytes(4, "little"))
            f.truncate(m.GPU_TEMPERATURE + 4096)
        return root.name

    def test_gpu_temperature(self):
        self.assertEqual(m.gpu_temperature(self.gpu_with(0x2d)), 45)

    def test_gpu_temperature_only_uses_the_documented_bits(self):
        self.assertEqual(m.gpu_temperature(self.gpu_with(0xabcd002d)), 45)

    def test_a_sleeping_gpu_has_no_temperature(self):
        self.assertIsNone(m.gpu_temperature(self.gpu_with(0xffffffff)))
        self.assertIsNone(m.gpu_temperature(self.gpu_with(0)))

    def test_another_gpu_is_not_read(self):
        self.assertIsNone(m.gpu_temperature(self.gpu_with(0x2d, "0x9a49")))
        self.assertIsNone(m.gpu_temperature("/no-existe"))

    def test_a_machine_without_gpu_counters(self):
        self.assertEqual(m.gpu_engines("/no-existe"), {})
        self.assertEqual(m.Gpu("/no-existe").sample(), {})

    def test_services(self):
        text = ("Started:\n + jellyfin\n + pool\nStopped:\n - flood\n"
                "One-shot:\n * sysctl\n")
        self.assertEqual(m.parse_services(text), {"jellyfin", "pool"})

    def test_smart(self):
        text = json.dumps({
            "smart_status": {"passed": True}, "temperature": {"current": 43},
            "ata_smart_attributes": {"table": [
                {"id": 197, "name": "Pending", "raw": {"value": 476}},
                {"id": 1, "name": "Otro", "raw": {"value": 9}}]}})
        out = m.render(m.parse_smart(text))
        self.assertIn('x260_smart_attribute{id="197",name="Pending"} 476', out)
        self.assertIn("x260_smart_passed{} 1", out)
        self.assertNotIn("Otro", out)

    def test_smart_without_data(self):
        self.assertEqual(m.parse_smart("{}"), [])


class SmartTest(unittest.TestCase):
    GOOD = json.dumps({"smart_status": {"passed": True}})

    def setUp(self):
        self.now, self.asked, self.answers = 0, [], {}
        self.smart = m.Smart(self.ask, lambda: self.now)

    def ask(self, disk, *options):
        self.asked.append((disk, *options))
        seconds, text = self.answers[(disk, *options)]
        self.now += seconds
        return text

    def test_a_disk_that_hangs_without_sat_is_asked_with_sat(self):
        self.answers = {("sdb",): (60, ""), ("sdb", "-d", "sat"): (0.1, self.GOOD)}
        self.assertEqual(self.smart.poll("sdb", "1"), [("x260_smart_passed", {}, 1)])

    def test_a_disk_that_does_not_know_sat(self):
        self.answers = {("sdb", "-d", "sat"): (0.1, "{}"), ("sdb",): (0.1, self.GOOD)}
        self.assertEqual(self.smart.poll("sdb", "1"), [("x260_smart_passed", {}, 1)])

    def test_a_disk_that_hangs_is_left_alone_for_a_day(self):
        self.answers = {("sdb", "-d", "sat"): (60, "")}
        for _ in range(3):
            self.assertEqual(self.smart.poll("sdb", "1"), [])
        self.assertEqual(self.asked, [("sdb", "-d", "sat")])
        self.now += m.SMART_RETRY
        self.smart.poll("sdb", "1")
        self.assertEqual(len(self.asked), 2)

    def test_a_disk_that_hangs_does_not_silence_the_others(self):
        self.answers = {("sdb", "-d", "sat"): (60, ""), ("sda", "-d", "sat"): (0.1, self.GOOD)}
        self.smart.poll("sdb", "1")
        self.assertTrue(self.smart.poll("sda", "0"))

    def test_a_reconnected_disk_is_asked_again(self):
        self.answers = {("sdb", "-d", "sat"): (60, "")}
        self.smart.poll("sdb", "1")
        self.answers = {("sdb", "-d", "sat"): (0.1, self.GOOD)}
        self.assertTrue(self.smart.poll("sdb", "2"))

    def test_a_command_that_never_ends_gives_no_text(self):
        self.assertEqual(m.run("sleep", "5", timeout=0.1), "")


class NetworkTest(unittest.TestCase):
    HEAD = "  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid\n"
    REST = " 00000000:00000000 00:00000000 00000000 "

    def rows(self, *rows):
        return self.HEAD + "".join(
            f"   {i}: {local} {remote} {state}{self.REST} {uid} 0 1\n"
            for i, (local, remote, state, uid) in enumerate(rows))

    def test_connections_by_service_and_client(self):
        text = self.rows(
            ("AF64A8C0:1FA0", "0A64A8C0:C000", "01", 983),   # tele -> 8096
            ("AF64A8C0:1FA0", "0A64A8C0:C001", "01", 983),
            ("AF64A8C0:0016", "0B64A8C0:C002", "01", 0),
            ("AF64A8C0:1FA0", "0A64A8C0:C003", "06", 0),     # ya cerrada
            ("0100007F:1FA0", "0100007F:C004", "01", 983))   # nginx -> Jellyfin
        self.assertEqual(m.parse_connections(text, 982), {
            ("jellyfin", "192.168.100.10"): 2, ("ssh", "192.168.100.11"): 1})

    def test_torrent_peers_are_counted_without_their_address(self):
        text = self.rows(
            ("AF64A8C0:CBC5", "08080808:C000", "01", 982),
            ("AF64A8C0:D000", "04040404:1F90", "01", 982))
        self.assertEqual(m.parse_connections(text, 982), {("rtorrent", ""): 2})

    def test_ipv6_and_mapped_ipv4(self):
        text = self.rows(
            ("000080FE000000000000000001000000:01BB",
             "000080FE000000000000000002000000:C000", "01", 975),
            ("0000000000000000FFFF0000AF64A8C0:01BB",
             "0000000000000000FFFF00000A64A8C0:C000", "01", 975))
        self.assertEqual(m.parse_connections(text, None), {
            ("web", "fe80::2"): 1, ("web", "192.168.100.10"): 1})

    def test_firewall_counters(self):
        def counter(name, packets, size):
            return {"counter": {"family": "inet", "table": "t", "name": name,
                                "handle": 1, "packets": packets, "bytes": size}}
        text = json.dumps({"nftables": [
            {"metainfo": {"version": "1.0.8"}}, counter("ssh_in", 3, 200),
            counter("ssh_out", 2, 100), counter("blocked_lan", 7, 900)]})
        out = m.render(m.parse_counters(text))
        self.assertIn('x260_net_bytes_total{service="ssh",direction="in"} 200', out)
        self.assertIn('x260_net_bytes_total{service="ssh",direction="out"} 100', out)
        self.assertIn('x260_blocked_packets_total{origin="lan"} 7', out)

    def test_incoming_torrent_connections_are_not_a_service(self):
        text = json.dumps({"nftables": [{"counter": {
            "name": "newpeers_ipv4", "packets": 5, "bytes": 300}}]})
        self.assertEqual(m.parse_counters(text), [
            ("x260_torrent_incoming_total", {"ip": "ipv4"}, 5)])

    def test_firewall_down_gives_no_counters(self):
        self.assertEqual(m.parse_counters(""), [])


RUN_METRICS = """\
# HELP subtitles_videos Videos por estado.
# TYPE subtitles_videos gauge
subtitles_videos{state="missing"} 3
subtitles_videos{state="synchronized"} 40
# HELP subtitles_downloads_total Descargas.
# TYPE subtitles_downloads_total counter
subtitles_downloads_total{source="stremio",result="ok"} 12
# TYPE subtitles_library_videos gauge
subtitles_library_videos 43
subtitles_cpu_seconds_total{process="children"} 12.5
subtitles_errors_total{kind="source"} 2
subtitles_last_pass_timestamp_seconds 1798794000.25
"""
RUN_SERIES = {
    ("subtitles_videos", (("state", "missing"),)): 3,
    ("subtitles_videos", (("state", "synchronized"),)): 40,
    ("subtitles_downloads_total", (("result", "ok"), ("source", "stremio"))): 12,
    ("subtitles_library_videos", ()): 43,
    ("subtitles_cpu_seconds_total", (("process", "children"),)): 12.5,
    ("subtitles_errors_total", (("kind", "source"),)): 2,
    ("subtitles_last_pass_timestamp_seconds", ()): 1798794000.25,
}
CLEAN_METRICS = "# TYPE subtitles_clean_last_removed gauge\nsubtitles_clean_last_removed 4\n"
CLEAN_SERIES = {("subtitles_clean_last_removed", ()): 4}
NUMBER = r"-?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?"


class ImportTest(unittest.TestCase):
    """Copia a la carpeta de node-exporter las métricas de programas sin privilegios.

    Interfaz: `m.Imports(["PREFIJO=RUTA", ...], destino).collect()`.
    """

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = pathlib.Path(tmp.name).resolve()
        for name in ("run", "clean", "out"):
            (self.tmp / name).mkdir()
        self.run = self.tmp / "run" / "subtitles.prom"
        self.clean = self.tmp / "clean" / "subtitles.prom"
        self.out = self.tmp / "out" / "subtitles.prom"
        self.specs = [f"subtitles_={self.run}", f"subtitles_clean_={self.clean}"]
        self.printed = io.StringIO()
        self.imports = None

    def collect(self):
        """Una recogida, que no puede tardar ni fallar."""
        if self.imports is None:
            self.imports = m.Imports(self.specs, str(self.out))
        errors = []

        def work():
            try:
                self.imports.collect()
            except BaseException as error:
                errors.append(error)

        thread = threading.Thread(target=work, daemon=True)
        with contextlib.redirect_stdout(self.printed), \
             contextlib.redirect_stderr(self.printed):
            thread.start()
            thread.join(2)
        if thread.is_alive():
            # Suelta la lectura de una FIFO antes de fallar.
            with contextlib.suppress(OSError):
                os.close(os.open(self.run, os.O_WRONLY | os.O_NONBLOCK))
            self.fail("la recogida se queda esperando")
        self.assertEqual(errors, [])

    def series(self):
        """Lo publicado, comprobando que node-exporter podrá leerlo: si una línea no le
        vale, descarta el archivo entero."""
        try:
            text = self.out.read_text("ascii")
        except FileNotFoundError:
            return {}
        self.assertTrue(text == "" or text.endswith("\n"), text[-100:])
        found, typed = {}, set()
        label = r'[a-z]+="[a-z0-9_.-]{1,64}"'
        for line in text.splitlines():
            if not line:
                continue
            kind = re.fullmatch(r"# TYPE (subtitles_\w+) (counter|gauge)", line)
            if kind:
                self.assertNotIn(kind[1], typed, "TYPE repetido")
                self.assertNotIn(kind[1], {name for name, _ in found}, "TYPE tardío")
                typed.add(kind[1])
                continue
            sample = re.fullmatch(
                rf"(subtitles_\w+)(?:\{{((?:{label}(?:,{label})*)?)\}})? ({NUMBER})", line)
            self.assertTrue(sample, f"línea no válida: {line!r}")
            pairs = re.findall(r'([a-z]+)="([^"]*)"', sample[2] or "")
            self.assertEqual(len(dict(pairs)), len(pairs), line)
            key = (sample[1], tuple(sorted(pairs)))
            self.assertNotIn(key, found, "serie repetida")
            found[key] = float(sample[3])
        return found

    def test_publishes_the_metrics_of_both_programs_without_their_help(self):
        self.run.write_text(RUN_METRICS)
        self.clean.write_text(CLEAN_METRICS)
        self.collect()
        self.assertEqual(self.series(), {**RUN_SERIES, **CLEAN_SERIES})
        text = self.out.read_text()
        self.assertIn("# TYPE subtitles_downloads_total counter\n", text)
        self.assertNotIn("HELP", text)
        self.assertEqual(self.printed.getvalue(), "")

    def test_each_program_can_only_publish_its_own_prefix(self):
        self.run.write_text("subtitles_library_videos 1\n"
                            "subtitles_clean_last_errors 99\n"
                            "# TYPE x260_service_up counter\n"
                            'x260_service_up{state="a"} 0\n'
                            "up 0\n")
        self.clean.write_text("subtitles_clean_last_removed 4\n"
                              "subtitles_library_videos 99\n"
                              "x260_smart_passed 0\n")
        self.collect()
        self.assertEqual(self.series(), {("subtitles_library_videos", ()): 1, **CLEAN_SERIES})

    def test_invalid_lines_are_dropped_one_by_one(self):
        long = "a" * 64
        bad = ['subtitles_a{video="peli"} 1', 'subtitles_a{state="Con Mayusculas"} 1',
               f'subtitles_a{{state="{long}a"}} 1', 'subtitles_a{state=""} 1',
               'subtitles_a{state="a\\"b"} 1', 'subtitles_a{state="a",state="b"} 1',
               'subtitles_a{state="a"', "subtitles_a{state=a} 1", "subtitles_a NaN",
               "subtitles_a +Inf", "subtitles_a -Inf", "subtitles_a 1e999",
               "subtitles_a SECRETO", "subtitles_a", "subtitles_a 1 1798794000",
               "subtitles_a-b 1", "subtitles_é 1", "# TYPE subtitles_h histogram",
               "# TYPE subtitles_s summary", "SECRETO de otro archivo"]
        good = ["subtitles_ok 1", f'subtitles_ok{{state="{long}"}} 2',
                'subtitles_ok{source="a.b-c_0"} -1.5e3']
        self.run.write_text("\n".join(bad[:10] + good + bad[10:]) + "\n", "utf-8")
        for _ in range(3):
            self.collect()
        self.assertEqual(self.series(), {
            ("subtitles_ok", ()): 1,
            ("subtitles_ok", (("state", long),)): 2,
            ("subtitles_ok", (("source", "a.b-c_0"),)): -1500,
        })
        self.assertNotRegex(self.out.read_text(), "histogram|summary|SECRETO")
        self.assertNotIn("SECRETO", self.printed.getvalue())
        self.assertLessEqual(len(self.printed.getvalue().splitlines()), 1)

    def test_repeated_series_and_types_do_not_spoil_the_file(self):
        self.run.write_text('subtitles_a{source="x",result="ok"} 1\n'
                            'subtitles_a{result="ok",source="x"} 2\n'
                            "# TYPE subtitles_a gauge\n"
                            "# TYPE subtitles_b gauge\n"
                            "# TYPE subtitles_b counter\n"
                            "subtitles_b 3\nsubtitles_b 4\n")
        self.collect()
        found = self.series()       # comprueba que no hay repetidos
        self.assertEqual(len(found), 2, found)

    def test_publishes_at_most_500_series(self):
        def series(count):
            return "".join(f'subtitles_a{{state="s{i}"}} {i}\n' for i in range(count))

        self.run.write_text(series(500))
        self.collect()
        self.assertEqual(len(self.series()), 500)
        self.run.write_text(series(600))
        self.collect()
        self.assertLessEqual(len(self.series()), 500)

    def test_a_missing_file_is_not_an_error(self):
        self.clean.write_text(CLEAN_METRICS)
        self.collect()
        self.assertEqual(self.series(), CLEAN_SERIES)
        self.run.write_text(RUN_METRICS)
        self.collect()
        self.run.unlink()
        shutil.rmtree(self.run.parent)
        self.collect()
        self.assertEqual(self.series(), CLEAN_SERIES)
        self.assertEqual(self.printed.getvalue(), "")

    def rejected(self, spoil):
        """Un archivo que dejó de valer: sus series desaparecen, las otras siguen y se avisa
        una sola vez, sin copiar nada de su contenido."""
        self.run.write_text(RUN_METRICS)
        self.clean.write_text(CLEAN_METRICS)
        self.collect()
        self.assertEqual(self.series(), {**RUN_SERIES, **CLEAN_SERIES})
        self.run.unlink()
        spoil()
        for _ in range(3):
            self.collect()
            self.assertEqual(self.series(), CLEAN_SERIES)
        printed = self.printed.getvalue()
        self.assertEqual(len(printed.splitlines()), 1, printed)
        self.assertNotIn("SECRETO", printed)
        self.assertNotIn("subtitles_library_videos", printed)

    def test_a_link_to_another_file_is_not_followed(self):
        private = self.tmp / "private"
        private.write_text("subtitles_library_videos 1\nSECRETO\n")
        self.rejected(lambda: self.run.symlink_to(private))

    def test_a_folder_that_is_a_link_is_not_followed(self):
        def spoil():
            elsewhere = self.tmp / "elsewhere"
            elsewhere.mkdir()
            (elsewhere / "subtitles.prom").write_text("subtitles_library_videos 1\n")
            self.run.parent.rmdir()
            self.run.parent.symlink_to(elsewhere)

        self.rejected(spoil)

    def test_a_fifo_is_rejected_without_waiting_for_a_writer(self):
        self.rejected(lambda: os.mkfifo(self.run))

    def test_a_directory_is_rejected(self):
        self.rejected(self.run.mkdir)

    def test_a_file_over_64_kib_is_rejected(self):
        def of_size(size):
            line = "subtitles_library_videos 7\n"
            return line + "#" * (size - len(line) - 1) + "\n"

        self.run.write_text(of_size(64 * 1024))
        self.collect()
        self.assertEqual(self.series(), {("subtitles_library_videos", ()): 7})
        self.printed.seek(0)
        self.printed.truncate()
        self.imports = None
        self.rejected(lambda: self.run.write_text(of_size(64 * 1024 + 1)))

    @unittest.skipIf(os.geteuid() == 0, "root lee cualquier archivo")
    def test_an_unreadable_file_is_rejected(self):
        def spoil():
            self.run.write_text("subtitles_library_videos 1\n")
            self.run.chmod(0)

        self.rejected(spoil)

    def test_bytes_that_are_not_text_do_not_stop_the_collection(self):
        self.run.write_bytes(b"subtitles_a\xff\xfe 1\n\x00SECRETO\n")
        self.clean.write_text(CLEAN_METRICS)
        self.collect()
        self.assertEqual(self.series(), CLEAN_SERIES)
        self.assertNotIn("SECRETO", self.printed.getvalue())

    def test_the_published_file_is_replaced_whole_and_readable_by_node_exporter(self):
        self.addCleanup(os.umask, os.umask(0o077))
        self.run.write_text("subtitles_library_videos 1\n")
        self.collect()
        self.assertEqual(self.out.stat().st_mode & 0o777, 0o644)
        with open(self.out) as old:
            self.run.write_text("subtitles_library_videos 2\n")
            self.collect()
            # Quien lo estaba leyendo sigue viendo el anterior completo.
            self.assertIn("subtitles_library_videos 1", old.read())
        self.assertEqual(self.series(), {("subtitles_library_videos", ()): 2})
        self.assertEqual(os.listdir(self.out.parent), ["subtitles.prom"])

    def test_the_program_keeps_publishing_its_own_metrics_with_a_bad_import(self):
        os.mkfifo(self.run)
        self.clean.write_text(CLEAN_METRICS)
        main = self.tmp / "out" / "x260.prom"
        nothing = shutil.which("true")
        command = [sys.executable, str(pathlib.Path(__file__).with_name("x260-metrics.py")),
                   str(main), "--smartctl", nothing, "--herd", nothing, "--nft", nothing,
                   "--services", "uno", "--pool", str(self.tmp),
                   "--pool-disks", str(self.tmp / "disco")]
        for spec in self.specs:
            command += ["--import", spec]
        log = open(self.tmp / "log", "w+")
        self.addCleanup(log.close)
        process = subprocess.Popen(command, stdout=log, stderr=log)
        self.addCleanup(process.wait)
        self.addCleanup(process.kill)
        deadline = time.monotonic() + 5
        while not (main.exists() and self.out.exists()):
            if process.poll() is not None or time.monotonic() > deadline:
                log.seek(0)
                self.fail(f"no publica las métricas: {log.read()[-400:]}")
            time.sleep(0.05)
        self.assertIn("x260_pool_disk_present", main.read_text())
        self.assertEqual(self.series(), CLEAN_SERIES)


if __name__ == "__main__":
    unittest.main()
