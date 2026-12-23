import contextlib
import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from loq_spectrum import (
    HID_ID, SIGNATURE, REPORT_SIZE, SET_FEATURE, GET_FEATURE, OP_GET_BRIGHTNESS,
    OP_SET_BRIGHTNESS, OP_GET_EFFECT, OP_SET_EFFECT, OP_COMPAT, OP_GET_PROFILE,
    OP_SET_PROFILE, OP_RESET_PROFILE, OP_GEOMETRY, HIDTransport, Profile, Spectrum, SpectrumError,
    find_device, make_request, save_backup, main, pad_report, zone_list,
    composition_value, payload_end,
)

# Real 83TN profile captured during the Linux read test (padded to one HID report).
CAPTURE = bytes.fromhex(
    "07 cc 59 00 01 01 01 01 06 01 0b 02 00 03 00 04 "
    "04 05 02 06 00 01 00 15 ff 13 01 00 02 00 03 00 "
    "04 00 05 00 06 00 07 00 08 00 09 00 0a 00 0b 00 "
    "0c 00 0d 00 0e 00 0f 00 10 00 11 00 12 00 13 00 "
    "02 06 01 04 02 02 03 00 04 04 05 02 06 00 01 08 "
    "ff 00 05 14 00 15 00 16 00 17 00 18 00"
).ljust(REPORT_SIZE, b"\x00")


# Windows Tema personalizado10, active slot 6 after booting Linux.
WINDOWS_CAPTURE = pad_report(bytes.fromhex(
    "07 cc 4a 00 06 01 01 01 06 01 06 02 03 03 00 04 04 05 02 06 00 "
    "04 15 8d dd ff e1 4c f0 1d 1d 18 e8 09 06 01 00 02 00 03 00 04 00 "
    "05 00 06 00 02 06 01 04 02 01 03 00 04 04 05 02 06 00 01 15 8d dd "
    "06 13 00 14 00 15 00 16 00 17 00 18 00"
))


# Captures of all six factory profiles following C9, 2026-12-23.
# Literal wire bytes avoid deriving expected results from reset implementation.
DEFAULT_PREFIXES = (
    "07 cc c0 03 01 01 01 01 06 01 02 02 02 03 00 04 04 05 00 06 00 00",
    "07 cc c0 03 02 01 01 01 06 01 04 02 02 03 00 04 00 05 01 06 00 00",
    "07 cc c0 03 03 01 01 01 06 01 09 02 00 03 00 04 00 05 00 06 00 00",
    "07 cc c0 03 04 01 01 01 06 01 06 02 02 03 00 04 00 05 01 06 00 00",
    "07 cc c0 03 05 01 01 01 06 01 0b 02 00 03 00 04 00 05 02 06 00 01 58 05 ff",
    "07 cc c0 03 06 01 01 01 06 01 ff 02 00 03 00 04 00 05 00 06 00 00",
)
DEFAULT_ZONES = (" 1a 01 00 02 00 03 00 04 00 05 00 06 00 07 00 08 00 09 00 "
                 "0a 00 0b 00 0c 00 0d 00 0e 00 0f 00 10 00 11 00 12 00 "
                 "13 00 14 00 15 00 16 00 17 00 18 00 19 00 1a 00")
DEFAULT_CAPTURES = {i: bytes.fromhex(prefix + DEFAULT_ZONES).ljust(REPORT_SIZE, b"\x00")
                    for i, prefix in enumerate(DEFAULT_PREFIXES, 1)}


class FakeTransport:
    def __init__(self):
        self.path = "/dev/simulated"
        self.profile = 1
        self.visible_profile = 1
        self.level = 9
        self.profiles = {1: CAPTURE, 2: CAPTURE[:4] + b"\x02" + CAPTURE[5:]}
        self.writes = []
        self.queries = []
        self.corrupt_once = False

    def query(self, op, payload=b""):
        self.queries.append((op, payload, self.profile, self.visible_profile))
        if op == OP_GET_EFFECT:
            # Reproduce the observed 83TN quirk: direct CC of an inactive
            # profile updates CA but the response still contains the loaded one.
            self.profile = payload[0]
            return self.profiles[self.visible_profile]
        vals = {
            OP_COMPAT: b"\x00", OP_GET_BRIGHTNESS: bytes([self.level]),
            OP_GET_PROFILE: bytes([self.profile]), OP_GEOMETRY: b"\x07\x09\x16",
        }
        p = vals[op]
        return pad_report(bytes([7, op, len(p), 0]) + p)

    def send(self, data):
        op = data[1]
        self.writes.append(data)
        if op == OP_SET_EFFECT:
            result = bytearray(data)
            result[1] = OP_GET_EFFECT
            if self.corrupt_once:
                self.corrupt_once = False
                result[22] ^= 1
            self.profiles[result[4]] = bytes(result)
        elif op == OP_RESET_PROFILE:
            number = data[4]
            assert number == self.visible_profile == self.profile
            result = bytearray(DEFAULT_CAPTURES[number])
            if self.corrupt_once:
                self.corrupt_once = False
                result[22] ^= 1
            self.profiles[number] = bytes(result)
        elif op == OP_SET_BRIGHTNESS:
            self.level = data[4]
        elif op == OP_SET_PROFILE:
            self.profile = data[4]
            if self.profile in self.profiles:
                self.visible_profile = self.profile
        else:
            raise AssertionError("unexpected write")


class ProfileTests(unittest.TestCase):
    def test_real_profile_structure(self):
        p = Profile.parse(CAPTURE)
        self.assertEqual(p.number, 1)
        self.assertEqual(len(p.effects), 2)
        one, two = p.effects
        self.assertEqual((one.kind, one.colors, one.zones, one.color_offset),
                         (11, ((0, 21, 255),), tuple(range(1, 20)), 22))
        self.assertEqual((two.kind, two.speed, two.colors, two.zones),
                         (4, 2, ((8, 255, 0),), tuple(range(20, 25))))

    def test_modify_exact_bytes_only(self):
        p = Profile.parse(CAPTURE)
        changed = p.with_color(1, 1, (255, 0, 0))
        self.assertEqual(changed.raw, CAPTURE[:22] + b"\xff\x00\x00" + CAPTURE[25:])
        self.assertEqual(changed.effects[1], p.effects[1])
        packet = changed.write_report()
        self.assertEqual(packet[1], 0xCB)
        self.assertEqual(packet[2:4], b"\x59\x00")
        self.assertEqual(len(packet), REPORT_SIZE)

    def test_bad_effect_or_palette(self):
        p = Profile.parse(CAPTURE)
        for args in [(99, 1, (0, 0, 0)), (1, 2, (0, 0, 0)), (1, 1, (256, 0, 0))]:
            with self.assertRaises(SpectrumError):
                p.with_color(*args)

    def test_malformed_profiles(self):
        for data in [CAPTURE[:20], CAPTURE[:8] + b"\x00" + CAPTURE[9:],
                     b"\x07\xcb" + CAPTURE[2:], CAPTURE[:25] + b"\xff" + CAPTURE[26:]]:
            with self.assertRaises(SpectrumError):
                Profile.parse(data)

    def test_backup_exact_non_overwriting(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "backup.bin"
            save_backup(Profile.parse(CAPTURE), path)
            self.assertEqual(path.read_bytes(), CAPTURE)
            with self.assertRaises(FileExistsError):
                save_backup(Profile.parse(CAPTURE), path)
            self.assertEqual(path.read_bytes(), CAPTURE)

    def test_layout_preserves_effect_headers_and_colors(self):
        p = Profile.parse(CAPTURE)
        changed = p.with_layout({1: tuple(range(1, 13)), 2: tuple(range(13, 25))})
        self.assertEqual(changed.effects[0].zones, tuple(range(1, 13)))
        self.assertEqual(changed.effects[1].zones, tuple(range(13, 25)))
        for before, after in zip(p.effects, changed.effects):
            self.assertEqual(p.raw[before.color_offset - 15:before.color_offset + 3],
                             changed.raw[after.color_offset - 15:after.color_offset + 3])
        self.assertEqual(payload_end(changed.raw), payload_end(p.raw))
        # Rebuilding the actual original partition is byte-exact.
        self.assertEqual(p.with_layout({e.number: e.zones for e in p.effects}).raw, CAPTURE)

    def test_compose_reproduces_real_profile_byte_for_byte(self):
        p = Profile.parse(CAPTURE)
        result = p.composed([composition_value("fijo:#0015FF:1-19"),
                             composition_value("pulso:#08FF00:20-24")])
        self.assertEqual(result.raw, CAPTURE)

    def test_compose_one_effect_updates_declared_length(self):
        p = Profile.parse(CAPTURE)
        result = p.composed([composition_value("fijo:#FF0000:1-24")])
        self.assertEqual(len(result.raw), REPORT_SIZE)
        self.assertEqual(len(result.effects), 1)
        self.assertEqual(result.effects[0].zones, tuple(range(1, 25)))
        self.assertEqual(result.effects[0].colors, ((255, 0, 0),))
        self.assertEqual(result.raw[2:4], b"\x46\x00")
        self.assertEqual(result.write_report()[1], OP_SET_EFFECT)

    def test_all_confirmed_effect_headers_and_palettes(self):
        import struct
        p = Profile.parse(CAPTURE)
        zones = b"\x18" + struct.pack("<24H", *range(1, 25))
        # Literal headers from captures and the successful visual tests.
        cases = [
            ("fijo:#FF0000:1-24", "06 01 0b 02 00 03 00 04 04 05 02 06 00 01 ff 00 00"),
            ("apagado:-:1-24", "06 01 ff 02 00 03 00 04 04 05 00 06 00 00"),
            ("arcoiris:-:1-24", "06 01 02 02 02 03 00 04 04 05 00 06 00 00"),
            ("cambio:#FF0000,#0000FF:1-24", "06 01 03 02 02 03 00 04 04 05 02 06 00 02 ff 00 00 00 00 ff"),
            ("pulso:#FF0000:1-24", "06 01 04 02 02 03 00 04 04 05 02 06 00 01 ff 00 00"),
            ("pulso-aleatorio:-:1-24", "06 01 04 02 02 03 00 04 04 05 01 06 00 00"),
            ("onda:#FF0000,#0000FF:1-24", "06 01 05 02 02 03 00 04 04 05 02 06 00 02 ff 00 00 00 00 ff"),
            ("suave:-:1-24", "06 01 06 02 02 03 00 04 04 05 01 06 00 00"),
        ]
        for spec, header in cases:
            with self.subTest(spec=spec):
                payload = b"\x01\x01\x01\x01" + bytes.fromhex(header) + zones
                expected = bytes([7, OP_GET_EFFECT]) + struct.pack("<H", len(payload)) + payload
                result = p.composed([composition_value(spec)])
                self.assertEqual(result.raw[:payload_end(result.raw)], expected)
                self.assertEqual(result.effects[0].zones, tuple(range(1, 25)))

    def test_reject_unconfirmed_palette_counts_and_off_groups(self):
        import argparse
        p = Profile.parse(CAPTURE)
        for spec in ("arcoiris:#FF0000:1-24", "cambio:#FF0000:1-24", "pulso:-:1-24",
                     "suave:#FF0000:1-24", "lluvia:-:1-24", "apagado:#000000:1-24"):
            with self.assertRaises(argparse.ArgumentTypeError):
                composition_value(spec)
        with self.assertRaises(SpectrumError):
            p.composed([composition_value("apagado:-:1-12"), composition_value("fijo:#FF0000:13-24")])
        with self.assertRaises(SpectrumError):
            p.composed([("onda", (255,0,0), tuple(range(1,25)))])

    def test_reject_invalid_partitions(self):
        p = Profile.parse(CAPTURE)
        for groups in [{1: tuple(range(1, 25))},
                       {1: tuple(range(1, 14)), 2: tuple(range(13, 25))},
                       {1: tuple(range(1, 24)), 2: (25,)}, {1: (), 2: tuple(range(1, 25))}]:
            with self.assertRaises(SpectrumError):
                p.with_layout(groups)
        with self.assertRaises(SpectrumError):
            p.composed([composition_value("fijo:#FF0000:1-24")] * 3)
        with self.assertRaises(SpectrumError):
            p.composed([composition_value("apagado:-:1-23")])

    def test_windows_capture_byte_exact(self):
        profile = Profile.parse(WINDOWS_CAPTURE)
        self.assertEqual(profile.number, 6)
        self.assertEqual(profile.effects[0].colors,
                         ((21,141,221),(255,225,76),(240,29,29),(24,232,9)))
        self.assertEqual(profile.effects[0].speed, 3)
        self.assertEqual(profile.effects[1].speed, 1)
        result = profile.composed([
            composition_value("suave-personalizado:#158DDD,#FFE14C,#F01D1D,#18E809:1-6:3"),
            composition_value("pulso:#158DDD:19-24:1"),
        ])
        self.assertEqual(result.raw, WINDOWS_CAPTURE)
        self.assertEqual(profile.with_layout({1:tuple(range(1,7)),2:tuple(range(19,25))}).raw, WINDOWS_CAPTURE)

    def test_partial_zones_and_speed_validation(self):
        import argparse
        p = Profile.parse(CAPTURE)
        result = p.composed([composition_value("fijo:#FF0000:1-23")])
        self.assertEqual(len(result.effects[0].zones), 23)
        for value in ("fijo:#FF0000:1-5:3", "pulso:#FF0000:1-5:0",
                      "suave:-:1-5:4", "suave-personalizado:#000001,#000002,#000003,#000004,#000005:1-5:2",
                      "pulso-aleatorio:#111111:1-5:2"):
            with self.assertRaises(argparse.ArgumentTypeError):
                composition_value(value)
        for n in (1, 2, 3):
            result = p.composed([composition_value(f"arcoiris:-:1-5:{n}")])
            self.assertEqual(result.effects[0].speed, n)

    def test_defaults_reconstruct_reference_reports_byte_for_byte(self):
        for number, expected in DEFAULT_CAPTURES.items():
            with self.subTest(slot=number):
                original = Profile.parse(CAPTURE[:4] + bytes([number]) + CAPTURE[5:])
                reset = original.defaulted()
                self.assertEqual(reset.raw, expected)
                self.assertEqual(len(reset.effects), 1)
                self.assertEqual(reset.effects[0].zones, tuple(range(1, 27)))
                self.assertEqual(reset.defaulted().raw, expected)
        self.assertEqual(Profile.parse(WINDOWS_CAPTURE).defaulted().raw, DEFAULT_CAPTURES[6])

    def test_native_default_length_only_for_exact_capture(self):
        for n, raw in DEFAULT_CAPTURES.items():
            p = Profile.parse(raw)
            self.assertTrue(p.is_native_default)
            self.assertEqual(p.raw, raw)
            self.assertEqual(payload_end(raw), 960)
            self.assertEqual(p.effects[0].direction, 4 if n == 1 else 0)
            with self.assertRaises(SpectrumError):
                p.write_report()
            with self.assertRaises(SpectrumError):
                p.with_layout({1: tuple(range(1, 25))})
            with self.assertRaises(SpectrumError):
                Profile.parse(raw[:-1])
            invalid = bytearray(raw)
            invalid[-1] = 1
            with self.assertRaises(SpectrumError):
                Profile.parse(bytes(invalid))

    @patch("loq_spectrum.time.sleep")
    def test_native_backup_restored_with_c9_after_compose(self, _sleep):
        f = FakeTransport()
        f.profiles[1] = DEFAULT_CAPTURES[1]
        s = Spectrum(f)
        p = s.read_profile()
        custom = p.composed([composition_value("fijo:#FF0000:1-24")])
        self.assertEqual(s.apply_profile(custom, p).raw, custom.raw)
        self.assertEqual(s.apply_profile(p, custom).raw, p.raw)
        self.assertEqual([w[1] for w in f.writes], [OP_SET_EFFECT, OP_RESET_PROFILE])

    @patch("loq_spectrum.time.sleep")
    def test_native_backup_rollback_with_c9_after_failed_compose(self, _sleep):
        f = FakeTransport()
        f.profiles[1] = DEFAULT_CAPTURES[1]
        s = Spectrum(f)
        p = s.read_profile()
        custom = p.composed([composition_value("fijo:#FF0000:1-24")])
        f.corrupt_once = True
        with self.assertRaisesRegex(SpectrumError, "restaurado y verificado"):
            s.apply_profile(custom, p)
        self.assertEqual(f.profiles[1], p.raw)
        self.assertEqual([w[1] for w in f.writes], [OP_SET_EFFECT, OP_RESET_PROFILE])

    def test_default_rejects_slot_zero(self):
        original = Profile.parse(CAPTURE[:4] + b"\x00" + CAPTURE[5:])
        with self.assertRaises(SpectrumError):
            original.defaulted()

    def test_zone_list_sorts_and_rejects_invalid_ranges(self):
        import argparse
        self.assertEqual(zone_list("5,1-3,24"), (1, 2, 3, 5, 24))
        for text in ("1,1", "1-3,3", "0-1", "24-25", "9-3", "", "1-"):
            with self.assertRaises(argparse.ArgumentTypeError):
                zone_list(text)


class DeviceTests(unittest.TestCase):
    def test_detection_excludes_lamparray_and_other_usb(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            for i, hid, desc in [(0, HID_ID, SIGNATURE),
                                (1, HID_ID, b"\x05\x59"),
                                (2, HID_ID.replace("C914", "C197"), SIGNATURE)]:
                dev = root / "sys" / f"hidraw{i}" / "device"
                dev.mkdir(parents=True)
                (dev / "uevent").write_text(hid + "\n")
                (dev / "report_descriptor").write_bytes(desc)
            self.assertEqual(find_device(root / "sys", root / "dev"), root / "dev" / "hidraw0")

    def test_request_bytes(self):
        report = make_request(OP_GET_EFFECT, b"\x01")
        self.assertEqual(report[:5], b"\x07\xcc\xc0\x03\x01")
        self.assertEqual(len(report), 960)

    @patch("loq_spectrum.time.sleep")
    def test_hid_short_response(self, _sleep):
        def ioctl(fd, command, buf, mutable):
            self.assertEqual(fd, 42)
            if command == SET_FEATURE:
                self.assertEqual(bytes(buf[:5]), b"\x07\xcd\xc0\x03\x00")
                return 960
            self.assertEqual(command, GET_FEATURE)
            buf[:5] = b"\x07\xcd\x01\x00\x09"
            return 5
        with patch("loq_spectrum.find_device", return_value=Path("/dev/fake")):
            t = HIDTransport()
        t.fd = 42
        with patch("loq_spectrum.fcntl.ioctl", side_effect=ioctl):
            data = t.query(OP_GET_BRIGHTNESS)
        self.assertEqual(data[:5], b"\x07\xcd\x01\x00\x09")
        self.assertEqual(len(data), 960)

    @patch("loq_spectrum.time.sleep")
    def test_status_and_native_scalar_writes(self, _sleep):
        f = FakeTransport()
        s = Spectrum(f)
        self.assertTrue(s.compatible())
        self.assertEqual(s.geometry(), (9, 22))
        self.assertEqual(s.brightness(), 9)
        self.assertEqual(s.set_brightness(5), 5)
        self.assertEqual(s.select_profile(2), 2)
        self.assertEqual(s.active_profile(), 2)
        with self.assertRaises(SpectrumError):
            s.select_profile(4)
        self.assertEqual(s.active_profile(), 2)
        self.assertEqual(f.visible_profile, 2)

    @patch("loq_spectrum.time.sleep")
    def test_inactive_read_rejected_before_cc(self, _sleep):
        f = FakeTransport()
        s = Spectrum(f)
        with self.assertRaisesRegex(SpectrumError, "no esta activo"):
            s.read_profile(2)
        self.assertFalse(any(op == OP_GET_EFFECT for op, *_ in f.queries))
        self.assertEqual(s.active_profile(), 1)

    @patch("loq_spectrum.time.sleep")
    def test_select_even_if_reported_index_matches_but_content_stale(self, _sleep):
        f = FakeTransport()
        f.profile = 2  # stale CA after a previous unsafe CC
        s = Spectrum(f)
        self.assertEqual(s.select_profile(2), 2)
        self.assertEqual(f.visible_profile, 2)
        self.assertEqual(s.read_profile().number, 2)
        self.assertEqual(f.writes[0][1], OP_SET_PROFILE)

    @patch("loq_spectrum.time.sleep")
    def test_explicit_scan_restores_initial_profile(self, _sleep):
        f = FakeTransport()
        f.profile = f.visible_profile = 2
        s = Spectrum(f)
        original, result = s.scan_profiles()
        self.assertEqual(original, 2)
        self.assertEqual([n for n, p, _ in result if p is not None], [1, 2])
        self.assertEqual([n for n, p, _ in result if p is None], [3, 4, 5, 6])
        self.assertEqual(s.active_profile(), 2)
        self.assertEqual(f.visible_profile, 2)
        self.assertTrue(all(data[1] == OP_SET_PROFILE for data in f.writes))
        self.assertTrue(all(payload[0] == ca for op, payload, ca, _ in f.queries
                            if op == OP_GET_EFFECT))

    @patch("loq_spectrum.time.sleep")
    def test_profile_readback_and_restore(self, _sleep):
        f = FakeTransport()
        s = Spectrum(f)
        p = s.read_profile()
        changed = p.with_color(1, 1, (255, 0, 0))
        result = s.apply_profile(changed, p)
        self.assertEqual(result.raw, changed.raw)
        self.assertEqual(f.profiles[1], changed.raw)
        self.assertEqual(s.apply_profile(p, changed).raw, CAPTURE)

    @patch("loq_spectrum.time.sleep")
    def test_rollback_after_mismatch(self, _sleep):
        f = FakeTransport()
        s = Spectrum(f)
        p = s.read_profile()
        f.corrupt_once = True
        with self.assertRaisesRegex(SpectrumError, "restaurado y verificado"):
            s.apply_profile(p.with_color(1, 1, (255, 0, 0)), p)
        self.assertEqual(f.profiles[1], CAPTURE)
        self.assertEqual(len(f.writes), 2)

    @patch("loq_spectrum.time.sleep")
    def test_abort_on_external_change(self, _sleep):
        f = FakeTransport()
        s = Spectrum(f)
        p = s.read_profile()
        f.profiles[1] = p.with_color(2, 1, (1, 2, 3)).raw
        with self.assertRaisesRegex(SpectrumError, "cambio desde su lectura"):
            s.apply_profile(p.with_color(1, 1, (255, 0, 0)), p)
        self.assertEqual(f.writes, [])

    @patch("loq_spectrum.time.sleep")
    def test_compose_round_trip(self, _sleep):
        f = FakeTransport()
        s = Spectrum(f)
        original = s.read_profile()
        composed = original.composed([composition_value("fijo:#FF8000:1-24")])
        self.assertEqual(s.apply_profile(composed, original).raw, composed.raw)
        self.assertEqual(s.apply_profile(original, composed).raw, CAPTURE)

    def test_preview_does_not_write_or_backup(self):
        f = FakeTransport()
        with patch("loq_spectrum.HIDTransport", return_value=contextlib.nullcontext(f)), \
             patch("loq_spectrum.save_backup") as backup, contextlib.redirect_stdout(io.StringIO()) as log:
            self.assertEqual(main(["compose", "--effect", "fijo:#FF0000:1-24"]), 0)
            self.assertEqual(main(["layout", "1:1-12", "2:13-24"]), 0)
        self.assertIn("sin escritura", log.getvalue())
        self.assertEqual(f.writes, [])
        backup.assert_not_called()

    @patch("loq_spectrum.time.sleep")
    def test_cli_reset_preview_apply_and_noop(self, _sleep):
        f = FakeTransport()
        with tempfile.TemporaryDirectory() as tmp, \
             patch("loq_spectrum.HIDTransport", return_value=contextlib.nullcontext(f)), \
             patch("loq_spectrum.BACKUP_DIR", Path(tmp)), \
             contextlib.redirect_stdout(io.StringIO()):
            old = f.profiles.copy()
            self.assertEqual(main(["reset", "--profile", "1"]), 0)
            self.assertEqual(f.writes, [])
            self.assertEqual(list(Path(tmp).iterdir()), [])
            self.assertEqual(main(["reset", "--profile", "1", "--apply"]), 0)
            self.assertEqual(f.profiles[1], DEFAULT_CAPTURES[1])
            self.assertEqual(f.writes[0], make_request(OP_RESET_PROFILE, b"\x01"))
            self.assertEqual(f.profiles[2], old[2])
            self.assertEqual(f.level, 9)
            backups = list(Path(tmp).iterdir())
            self.assertEqual(len(backups), 1)
            self.assertEqual(backups[0].read_bytes(), old[1])
            self.assertEqual(main(["reset", "--apply"]), 0)
            self.assertEqual(len(f.writes), 1)
            self.assertEqual(list(Path(tmp).iterdir()), backups)
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(main(["reset", "--profile", "2", "--apply"]), 1)
            self.assertEqual(len(f.writes), 1)

    def test_argument_validation(self):
        with contextlib.redirect_stderr(io.StringIO()):
            for args in [["brightness", "10"], ["color", "1", "red"], ["select", "99"]]:
                with self.assertRaises(SystemExit) as error:
                    main(args)
                self.assertEqual(error.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
