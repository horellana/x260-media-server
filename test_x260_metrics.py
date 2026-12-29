import importlib.util
import json
import pathlib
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


if __name__ == "__main__":
    unittest.main()
