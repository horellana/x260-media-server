import importlib.util
import json
import os
import pathlib
import tempfile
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


if __name__ == "__main__":
    unittest.main()
