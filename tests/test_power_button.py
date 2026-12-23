import contextlib
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import power_button as power
from gui_helper import execute
from loq_spectrum import Spectrum, main
from test_spectrum import FakeTransport


class AcpiFake:
    def __init__(self, state=1, level=4):
        self.state, self.level = state, level
        self.calls = []
        self.reject_once = False
        self.change_state = False

    def __call__(self, method, data):
        self.calls.append((method, data))
        if method == 1:
            assert data == b"\x04"
            return f"{{0x{self.state:02x}, 0x{self.level:02x}}}"
        assert method == 2 and data[0] == 4
        self.state, self.level = data[1:]
        if self.reject_once:
            self.reject_once = False
            self.level = 3
        if self.change_state:
            self.state = 2
        return "0x0"


class PowerButtonTests(unittest.TestCase):
    def setUp(self):
        self.fake = AcpiFake()
        self.addCleanup(patch.stopall)
        patch("power_button.locked", side_effect=contextlib.nullcontext).start()
        patch("power_button._call", side_effect=self.fake).start()
        patch("power_button.time.sleep").start()

    def test_four_levels_preserve_state(self):
        for n in (1, 2, 3, 4):
            self.assertEqual(power.set_level(n), (1, n))
        self.assertEqual([data for method, data in self.fake.calls if method == 2],
                         [bytes([4, 1, n]) for n in range(1, 5)])

    def test_noop_and_invalid_values(self):
        self.assertEqual(power.set_level(4), (1, 4))
        for n in (0, 5, True, "2", None):
            with self.assertRaises(power.PowerButtonError):
                power.set_level(n)
        self.assertEqual(self.fake.calls, [(1, b"\x04")])

    def test_preserve_all_known_states_without_exposing_state_control(self):
        for state in range(4):
            self.fake.state = state
            self.fake.level = 4
            self.assertEqual(power.set_level(2), (state, 2))

    def test_bad_readback_rolls_back(self):
        self.fake.reject_once = True
        with self.assertRaisesRegex(power.PowerButtonError, "Brillo original verificado"):
            power.set_level(1)
        self.assertEqual((self.fake.state, self.fake.level), (1, 4))

    def test_external_state_change_no_rollback_write(self):
        self.fake.change_state = True
        with self.assertRaisesRegex(power.PowerButtonError, "estado cambio externamente"):
            power.set_level(1)
        self.assertEqual([(m, d) for m, d in self.fake.calls if m == 2], [(2, b"\x04\x01\x01")])

    def test_unsupported_read_disables_optional_control(self):
        self.fake.state = 4
        self.assertFalse(power.optional_status()["available"])
        with self.assertRaises(power.PowerButtonError):
            power.set_level(2)
        self.assertTrue(all(m == 1 for m, _ in self.fake.calls))

    def test_cli_independent_of_hid(self):
        with patch("loq_spectrum.HIDTransport") as hid, contextlib.redirect_stdout(io.StringIO()) as log:
            self.assertEqual(main(["power-button", "3"]), 0)
            self.assertIn("3/4", log.getvalue())
            hid.assert_not_called()

    def test_gui_independent_of_rgb(self):
        f = FakeTransport()
        old = f.profiles.copy()
        reply = execute(Spectrum(f), {"action": "power-button", "value": 2})
        self.assertEqual(reply["snapshot"]["power_button"], {"available": True, "state": 1, "level": 2})
        self.assertEqual(f.writes, [])
        self.assertEqual(f.profiles, old)
        self.assertEqual(f.level, 9)

    def test_gui_error_does_not_prevent_rgb_snapshot(self):
        f = FakeTransport()
        self.fake.state = 4
        result = execute(Spectrum(f), {"action": "power-button", "value": 2})
        self.assertFalse(result["snapshot"]["power_button"]["available"])
        self.assertEqual(result["snapshot"]["brightness"], 9)


class HardwareCheckTests(unittest.TestCase):
    def test_checks_exact_model_wmi_object_and_acpi_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            product = root / "product_name"
            product.write_text("83TN\n")
            wmi = root / "PNP0C14:02" / "wmi_bus" / "guid"
            wmi.mkdir(parents=True)
            (wmi / "object_id").write_text("AF\n")
            (wmi / "instance_count").write_text("1\n")
            acpi = root / "acpi"
            (acpi / "PNP0C14:02").mkdir(parents=True)
            (acpi / "PNP0C14:02" / "path").write_text(r"\_SB_.GZFD" + "\n")
            call = root / "call"
            call.touch()
            with patch.multiple(power, DMI_PRODUCT=product, WMI_DEVICE=wmi, ACPI_DEVICES=acpi, CALL_PATH=call):
                power.check_hardware()
                (wmi / "object_id").write_text("AB")
                with self.assertRaises(power.PowerButtonError):
                    power.check_hardware()
                (wmi / "object_id").write_text("AF")
                call.unlink()
                with self.assertRaisesRegex(power.PowerButtonError, "acpi_call"):
                    power.check_hardware()
                call.touch()
                product.write_text("OTHER")
                with self.assertRaisesRegex(power.PowerButtonError, "83TN"):
                    power.check_hardware()

    def test_exact_wire_format_and_disallowed_calls(self):
        with tempfile.TemporaryDirectory() as tmp:
            call = Path(tmp) / "call"
            with patch.object(power, "CALL_PATH", call):
                power._call(1, b"\x04")
                self.assertEqual(call.read_text(), r"\_SB_.GZFD.WMAF 0 1 b04" + "\n")
                power._call(2, b"\x04\x01\x02")
                self.assertEqual(call.read_text(), r"\_SB_.GZFD.WMAF 0 2 b040102" + "\n")
                for method, data in ((3, b"\x04"), (1, b"\x03"), (2, b"\x04\x01\x00"), (2, b"\x04\x04\x01")):
                    with self.assertRaises(power.PowerButtonError):
                        power._call(method, data)


if __name__ == "__main__":
    unittest.main()
