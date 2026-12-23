import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from gui_model import Draft, ZONE_X_MM, ZONE_REFERENCES, horizontal_segments
from gui_helper import compose_specs, execute, snapshot
from loq_spectrum import Spectrum, SpectrumError, OP_SET_EFFECT
from test_spectrum import FakeTransport, CAPTURE, WINDOWS_CAPTURE, DEFAULT_CAPTURES


class DraftTests(unittest.TestCase):
    def test_physical_zone_order_and_widths(self):
        self.assertEqual(len(ZONE_X_MM), 24)
        self.assertEqual(tuple(sorted(ZONE_X_MM)), ZONE_X_MM)
        self.assertEqual(set(ZONE_REFERENCES), {1, 6, 12, 13, 19, 24})
        for width in (360, 480, 720, 1000):
            segments = horizontal_segments(width)
            self.assertEqual(len(segments), 24)
            # The strip exactly spans the available width; each ID remains
            # independently addressable from left to right.
            self.assertEqual(segments[0][0], 0)
            self.assertEqual(sum(span for _, span in segments), width)
            for i, (left, span) in enumerate(segments):
                self.assertGreater(span, 0)
                if i > 0:
                    self.assertEqual(left, sum(w for _, w in segments[:i]))
                self.assertLessEqual(left, ZONE_X_MM[i] / 333 * width + 1)
                self.assertGreaterEqual(left + span, ZONE_X_MM[i] / 333 * width - 1)
            self.assertGreater(segments[21][1], segments[19][1])

    def test_known_profile_can_be_edited(self):
        original = snapshot(Spectrum(FakeTransport()))
        d = Draft.from_snapshot(original)
        self.assertEqual(d.kinds, ["fijo", "pulso"])
        self.assertEqual(d.colors, ["#0015FF", "#08FF00"])
        self.assertEqual(len(d.groups[0]), 19)
        self.assertTrue(d.assign(16, 1))
        self.assertEqual(len(d.groups[0]), 18)
        self.assertEqual(len(d.groups[1]), 6)
        self.assertEqual(sum(len(spec["zones"]) for spec in d.specs()), 24)

    def test_unknown_effect_preserved_until_new_draft(self):
        original = snapshot(Spectrum(FakeTransport()))
        original["effects"][1]["mode"] = 1
        self.assertIsNone(Draft.from_snapshot(original))

    def test_cannot_remove_last_zone_from_group(self):
        d = Draft.new()
        d.set_count(2)
        for zone in range(1, 12):
            self.assertTrue(d.assign(zone, 1))
        self.assertFalse(d.assign(12, 1))
        self.assertEqual(d.groups[0], {12})
        d.set_count(1)
        self.assertEqual(len(d.groups[0]), 24)
        d.set_count(2)
        self.assertEqual(len(d.groups[0]), 12)

    def test_all_editable_presets_roundtrip(self):
        from loq_spectrum import COMPOSE_PRESETS, Profile
        p = Profile.parse(CAPTURE)
        for kind, preset in COMPOSE_PRESETS.items():
            with self.subTest(kind=kind):
                d = Draft.new()
                d.kinds[0] = kind
                d.colors[0] = "#FF0000"
                d.second_colors[0] = "#0000FF"
                specs = d.specs()
                self.assertEqual(len(specs[0]["colors"]), preset.palette_count)
                composed = p.composed(compose_specs(specs))
                f = FakeTransport(); f.profiles[1] = composed.raw
                captured = snapshot(Spectrum(f))
                loaded = Draft.from_snapshot(captured)
                self.assertEqual(loaded.specs(), specs)
                self.assertEqual(p.composed(compose_specs(loaded.specs())).raw, composed.raw)
                self.assertRegex(loaded.preview_color(0, 1), r"^#[0-9A-Fa-f]{6}$")

    def test_off_draft_only_full_keyboard(self):
        d = Draft.new()
        d.kinds[0] = "apagado"
        self.assertEqual(d.preview_color(0, 1), "#000000")
        d.set_count(2)
        with self.assertRaises(SpectrumError):
            d.specs()
        d.set_count(1)
        self.assertEqual(d.specs()[0]["colors"], [])

    def test_two_palette_group_composition(self):
        d = Draft.new()
        d.set_count(2)
        d.kinds = ["onda", "cambio"]
        d.colors = ["#FF0000", "#00FF00"]
        d.second_colors = ["#0000FF", "#000000"]
        self.assertEqual(d.preview_color(0, 1), "#FF0000")
        self.assertEqual(d.preview_color(0, 12), "#0000FF")
        from loq_spectrum import Profile
        result = Profile.parse(CAPTURE).composed(compose_specs(d.specs()))
        self.assertEqual(result.effects[0].kind, 5)
        self.assertEqual(result.effects[1].kind, 3)
        self.assertEqual(result.effects[1].colors, ((0,255,0),(0,0,0)))


    def test_windows_partial_profile_editable_byte_exact(self):
        from loq_spectrum import Profile
        f = FakeTransport()
        f.profile = f.visible_profile = 6
        f.profiles[6] = WINDOWS_CAPTURE
        d = Draft.from_snapshot(snapshot(Spectrum(f)))
        self.assertEqual(d.kinds, ["suave-personalizado", "pulso"])
        self.assertEqual(d.palette(0), ["#158DDD", "#FFE14C", "#F01D1D", "#18E809"])
        self.assertEqual([d.speed(0), d.speed(1)], [3, 1])
        self.assertEqual(d.groups, [set(range(1,7)),set(range(19,25))])
        self.assertEqual(Profile.parse(WINDOWS_CAPTURE).composed(compose_specs(d.specs())).raw, WINDOWS_CAPTURE)
        self.assertTrue(d.assign(7, 0))
        self.assertTrue(d.assign(7, -1))
        self.assertEqual(Profile.parse(WINDOWS_CAPTURE).composed(compose_specs(d.specs())).raw, WINDOWS_CAPTURE)
        self.assertEqual(d.preview_color(-1, 7), "#171717")
        self.assertEqual(d.preview_color(0, 6), "#18E809")

    def test_partial_assignment_and_variable_palette(self):
        d = Draft.new()
        d.set_kind(0, "suave-personalizado")
        d.counts[0] = 4
        d.speeds[0] = 3
        self.assertEqual(len(d.palette(0)), 4)
        self.assertEqual(d.speed(0), 3)
        self.assertTrue(d.assign(24, -1))
        self.assertEqual(len(d.specs()[0]["zones"]), 23)
        d.set_kind(0, "fijo")
        self.assertEqual(d.speed(0), 0)
        self.assertEqual(len(d.palette(0)), 1)


class BridgeTests(unittest.TestCase):
    def setUp(self):
        self.f = FakeTransport()
        self.s = Spectrum(self.f)

    @patch("loq_spectrum.time.sleep")
    def test_refresh_brightness_and_select(self, _):
        self.assertEqual(execute(self.s, {"action": "refresh"})["snapshot"]["profile"], 1)
        self.assertEqual(self.f.writes, [])
        result = execute(self.s, {"action": "brightness", "profile": 1, "value": 3})
        self.assertEqual(result["snapshot"]["brightness"], 3)
        result = execute(self.s, {"action": "select", "profile": 2})
        self.assertEqual(result["snapshot"]["profile"], 2)

    @patch("loq_spectrum.time.sleep")
    def test_apply_restore_and_backup(self, _):
        original = snapshot(self.s)
        draft = Draft.new()
        request = {"action": "compose", "profile": 1, "digest": original["digest"], "effects": draft.specs()}
        with tempfile.TemporaryDirectory() as tmp:
            backup = Path(tmp) / "perfil-1-20261223-003901-457162.bin"
            def save(profile):
                if not backup.exists():
                    backup.write_bytes(profile.raw)
                return backup
            with patch("gui_helper.BACKUP_DIR", Path(tmp)), patch("gui_helper.save_backup", side_effect=save):
                result = execute(self.s, request)
                self.assertEqual(result["snapshot"]["effects"][0]["colors"], ["#8000FF"])
                self.assertEqual(backup.read_bytes(), CAPTURE)
                restore = execute(self.s, {"action": "restore", "profile": 1,
                                           "digest": result["snapshot"]["digest"], "backup": result["backup"]})
                self.assertEqual(restore["snapshot"]["digest"], original["digest"])
                self.assertEqual(self.f.profiles[1], CAPTURE)

    def test_reject_stale_and_invalid_requests_before_write(self):
        original = snapshot(self.s)
        draft = Draft.new()
        good = {"action": "compose", "profile": 1, "digest": original["digest"], "effects": draft.specs()}
        for request in [
            {**good, "digest": "different"}, {**good, "profile": 2},
            {**good, "effects": [{"type": "fijo", "color": "#000000", "zones": [25]}]},
            {"action": "restore", "profile": 1, "digest": original["digest"], "backup": "../../etc/shadow"},
            {"action": "brightness", "profile": 1, "value": 10},
            {"action": "unknown"},
        ]:
            with self.assertRaises(SpectrumError):
                execute(self.s, request)
        self.assertEqual(self.f.writes, [])

    @patch("loq_spectrum.time.sleep")
    def test_reset_each_slot_with_backup_and_undo(self, _):
        from loq_spectrum import Profile
        self.f.profiles = {n: CAPTURE[:4] + bytes([n]) + CAPTURE[5:] for n in range(1, 7)}
        self.f.profiles[6] = WINDOWS_CAPTURE
        self.f.level = 3
        for n in range(1, 7):
            with self.subTest(slot=n), tempfile.TemporaryDirectory() as tmp:
                self.f.profile = self.f.visible_profile = n
                before = self.f.profiles.copy()
                original = snapshot(self.s)
                self.assertFalse(original["is_default"])
                req = {"action": "reset", "profile": n, "digest": original["digest"]}
                self.f.writes.clear()
                with patch("gui_helper.BACKUP_DIR", Path(tmp)), patch("loq_spectrum.BACKUP_DIR", Path(tmp)):
                    reply = execute(self.s, req)
                    self.assertTrue(reply["snapshot"]["is_default"])
                    self.assertEqual(self.f.profiles[n], DEFAULT_CAPTURES[n])
                    self.assertEqual(self.f.level, 3)
                    self.assertEqual(len(self.f.writes), 1)
                    from loq_spectrum import make_request, OP_RESET_PROFILE
                    self.assertEqual(self.f.writes[0], make_request(OP_RESET_PROFILE, bytes([n])))
                    self.assertIsNone(Draft.from_snapshot(reply["snapshot"]))
                    self.assertEqual({i: p for i, p in self.f.profiles.items() if i != n},
                                     {i: p for i, p in before.items() if i != n})
                    self.assertEqual((Path(tmp) / reply["backup"]).read_bytes(), before[n])
                    noop = execute(self.s, {**req, "digest": reply["snapshot"]["digest"]})
                    self.assertNotIn("backup", noop)
                    self.assertEqual(len(self.f.writes), 1)
                    restored = execute(self.s, {"action": "restore", "profile": n,
                                                "digest": reply["snapshot"]["digest"], "backup": reply["backup"]})
                    self.assertFalse(restored["snapshot"]["is_default"])
                    self.assertEqual(self.f.profiles, before)

    def test_reset_rejects_wrong_or_stale_profile(self):
        original = snapshot(self.s)
        for profile, digest in [(2, original["digest"]), (1, "bad"), (0, original["digest"])]:
            with self.assertRaises(SpectrumError):
                execute(self.s, {"action": "reset", "profile": profile, "digest": digest})
        self.assertEqual(self.f.writes, [])

    @patch("loq_spectrum.time.sleep")
    def test_reset_verification_failure_restores_previous(self, _):
        original = snapshot(self.s)
        self.f.corrupt_once = True
        with tempfile.TemporaryDirectory() as tmp, patch("loq_spectrum.BACKUP_DIR", Path(tmp)):
            with self.assertRaisesRegex(SpectrumError, "restaurado y verificado"):
                execute(self.s, {"action": "reset", "profile": 1, "digest": original["digest"]})
            self.assertEqual(self.f.profiles[1], CAPTURE)
            backups = list(Path(tmp).iterdir())
            self.assertEqual(len(backups), 1)
            self.assertEqual(backups[0].read_bytes(), CAPTURE)
