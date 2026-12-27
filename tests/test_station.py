import importlib.machinery
import importlib.util
import json
import re
import tempfile
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STATION = ROOT / "station"


def load(name):
    loader = importlib.machinery.SourceFileLoader(name.replace("-", "_"), str(STATION / "sbin" / name))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(module)
    return module


c, hat, hosts = load("dixiedmr-configure"), load("dixiedmr-hat"), load("dixiedmr-update-hosts")

FULL = """[station]
callsign = W1AW
dmr_id = 1234567
[radio]
rx_base_hz = 438450000
tx_base_hz = 433450000
sample_rate = 250000
[channel 1]
mode = M17
reflector = M17-M17
module = C
[channel 2]
mode = M17
[channel 3]
mode = DMR
server = a.example
network_name = Net A
password = p#ss word
id_suffix = 01
[channel 4]
mode = DMR
server = a.example
password = other
id_suffix = 02
color_code = 3
[channel 5]
mode = P25
talkgroup = 10200
[channel 6]
mode = YSF
reflector = US-Example
[channel 7]
mode = FM
ctcss = 107.2
usrp = yes
"""


def ini(text):
    values, section = {}, ""
    for line in text.splitlines():
        if line.startswith("["):
            section = line[1:line.index("]")]
        elif "=" in line and not line.startswith("#"):
            key, value = line.split("=", 1)
            values[section, key] = value.split("  ")[0]
    return values


class TestConfigure(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "station.ini"

    def make(self, text):
        self.path.write_text(text)
        return c.load(self.path)

    def files(self, text=FULL):
        return c.build(*self.make(text), STATION / "templates")

    def test_example_is_refused(self):
        with self.assertRaisesRegex(c.ConfigError, "callsign"):
            self.make((STATION / "station.example.ini").read_text())

    def test_example_works_once_filled_in(self):
        text = (STATION / "station.example.ini").read_text()
        text = text.replace("N0CALL", "W1AW").replace("dmr_id = 0", "dmr_id = 1234567")
        text = text.replace("rx_base_hz = 0", "rx_base_hz = 438450000").replace("tx_base_hz = 0", "tx_base_hz = 433450000")
        files = self.files(text)
        self.assertFalse([name for name in files if "Gateway" in name])

    def test_links_and_ports(self):
        files = self.files()
        bound = []
        for n, mode in enumerate(["M17", "M17", "DMR", "DMR", "P25", "YSF", "FM"], 1):
            host, iq = ini(files[f"etc/mmdvm/MMDVM-Host-{n}.ini"]), ini(files[f"etc/mmdvm/MMDVM-IQ-{n}.ini"])
            self.assertEqual(host["Modem", "ModemPort"], iq["Host", "LocalPort"])
            self.assertEqual(host["Modem", "LocalPort"], iq["Host", "HostPort"])
            section = c.HOST_SECTION[mode]
            enabled = [k[0] for k, v in host.items() if k[1] == "Enable" and v == "1" and k[0] in c.HOST_SECTION.values()]
            self.assertEqual(enabled, [section])
            bound += [host["Modem", "LocalPort"], iq["Host", "LocalPort"], iq["Multi", "LocalPort"], iq["Multi", "ModemPort"]]
            self.assertEqual(host[f"{section} Network", "Enable"], "0" if n == 2 else "1")
            if n == 2:
                continue
            gateway = ini(files[f"etc/mmdvm/{c.GATEWAY[mode]}-{n}.ini"])
            rpt = "Network" if mode == "FM" else "General"
            self.assertEqual(gateway[rpt, "RptPort"], host[f"{section} Network", "LocalPort"])
            self.assertEqual(gateway[rpt, "LocalPort"], host[f"{section} Network", "GatewayPort"])
            bound += [gateway[rpt, "LocalPort"], gateway[rpt, "RptPort"]]
            if mode in ("M17", "P25"):
                bound.append(gateway["Network", "Port"])
            if mode == "YSF":
                bound.append(gateway["YSF Network", "Port"])
            if mode == "FM":
                bound.append(gateway["USRP Network", "LocalPort"])
        self.assertEqual(len(bound), len(set(bound)))

    def test_dmr_login(self):
        gateway = ini(self.files()["etc/mmdvm/DMRGateway-3.ini"])
        self.assertEqual(gateway["DMR Network 1", "Id"], "123456701")
        self.assertEqual(gateway["DMR Network 1", "Password"], '"p#ss word"')
        self.assertEqual(gateway["DMR Network 1", "Name"], "Net_A")

    def test_monitor_and_target(self):
        files = self.files()
        monitor = tomllib.loads(files["etc/mmdvm-monitor/channels.toml"])
        self.assertEqual(monitor["monitor"]["listen"], "127.0.0.1")
        self.assertNotIn("gateway_unit", monitor["channels"][1])
        target = files["etc/systemd/system/mmdvm.target.d/channels.conf"]
        self.assertIn("Wants=ysfgateway@6.service", target)
        self.assertNotIn("m17gateway@2", target)
        for unit in re.findall(r"Wants=([a-z0-9-]+@?)\d?\.service", target):
            self.assertTrue((STATION / "systemd" / f"{unit}.service").is_file(), unit)

    def test_bad_settings(self):
        for old, new in (("id_suffix = 02", "id_suffix = 01"), ("[channel 7]", "[channel 8]"), ("module = C", "module = CC"),
                         ("tx_base_hz = 433450000", "tx_base_hz = 438450000"), ("rx_base_hz = 438450000", "rx_base_hz = 146000000"),
                         ("ctcss = 107.2", "ctcs = 107.2"), ("dmr_id = 1234567", "dmr_id = 0"), ("password = other", "password =")):
            with self.subTest(new), self.assertRaises(c.ConfigError):
                self.make(FULL.replace(old, new))

    def test_fewer_channels_removes_old_files(self):
        root = Path(self.tmp.name) / "root"
        c.write(root, self.files(), system=False)
        c.write(root, self.files(FULL[:FULL.index("[channel 3]")]), system=False)
        names = {path.name for path in (root / "etc/mmdvm").iterdir()}
        self.assertEqual(names, {"MMDVM-Multi.ini", "MMDVM-IQ-1.ini", "MMDVM-IQ-2.ini", "MMDVM-Host-1.ini",
                                 "MMDVM-Host-2.ini", "M17Gateway-1.ini"})
        self.assertEqual((root / "etc/mmdvm/M17Gateway-1.ini").stat().st_mode & 0o777, 0o640)


class TestHat(unittest.TestCase):
    def test_edit(self):
        env = "verbosity=1\nuser_overlays=mine sx1255_cubie_a7z\nrootfstype=ext4\n"
        self.assertEqual(hat.edit(env, "sx1255_m17_cubie_a7z"),
                         "verbosity=1\nuser_overlays=mine sx1255_m17_cubie_a7z\nrootfstype=ext4\n")
        self.assertEqual(hat.edit("a=1\nuser_overlays=sx1255_cubie_a7z\n", None), "a=1\n")
        self.assertEqual(hat.edit("a=1\n", "sx1255_m17_cubie_a7z"), "a=1\nuser_overlays=sx1255_m17_cubie_a7z\n")


class TestHosts(unittest.TestCase):
    def test_convert(self):
        text, count = hosts.p25("# x\n13\thost.example\t41000\nbad\n")
        self.assertEqual((count, json.loads(text)["reflectors"][0]["designator"]), (1, 13))
        text, count = hosts.ysf("#\n00008;XX-WORLDLINK;World link;192.0.2.1;42000;000;\n28456;US-Name;D;192.0.2.2;42000;000;\n")
        first, second = json.loads(text)["reflectors"]
        self.assertEqual((first["name"], first["use_xx_prefix"]), ("WORLDLINK", True))
        self.assertEqual((second["country"], second["name"], second["use_xx_prefix"]), ("US", "Name", False))


class TestShippedFiles(unittest.TestCase):
    def test_templates_hold_no_station(self):
        for path in (STATION / "templates").glob("*.ini"):
            for (section, key), value in ini(path.read_text()).items():
                if key == "Callsign":
                    self.assertEqual(value, "N0CALL", path.name)
                elif key == "Id":
                    self.assertEqual(value, "0", path.name)
                elif key in ("Password", "Passphrase"):
                    self.assertIn(value, ("", "mmdvm"), path.name)

    def test_pins(self):
        lines = [l for l in (STATION / "stack.lock").read_text().splitlines() if not l.startswith("#")]
        self.assertEqual(len(lines), 6)
        for line in lines:
            self.assertRegex(line, r"^[A-Za-z0-9-]+=[0-9a-f]{40}$")


if __name__ == "__main__":
    unittest.main()
