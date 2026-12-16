"""Tests for ableton.set_rack_macro_value (RFC 0002, issue #8).

Uses LOM-shaped fakes from test_live_ops and verifies fingerprint parity with
abletonian.cockpit.rack_fingerprint.
"""

import unittest
from types import SimpleNamespace

import _bootstrap  # noqa: F401
from test_live_ops import Param, Song, instrument_rack, utility

from abletonian.cockpit import rack_fingerprint
from remote_scripts.Abletonian import live_ops
from remote_scripts.Abletonian.live_ops import InvalidValue, LiveOpsError


class SetRackMacroValueTests(unittest.TestCase):
    def setUp(self):
        self.song = Song()
        self.track = self.song.tracks[1]
        self.rack = instrument_rack(
            names={1: "Brightness", 2: "Drive"},
            mapped=(True, True, False) + (True,) * 13,
        )
        # Give Macro 2 a dB-like display so display-text and clamping are exercised.
        self.rack.parameters[2]._display = lambda v: f"{(v - 63.5) * 0.2:.1f} dB"
        self.track.devices = [utility(), self.rack]
        self.track.view = SimpleNamespace(selected_device=self.rack)
        self.song.view = SimpleNamespace(selected_track=self.track)
        self.read = live_ops.handle(self.song, "ableton.get_selected_rack_macros", {})
        self.fp = rack_fingerprint(self.read)

    def move(self, **params):
        defaults = {"track": 1, "device": 1, "macro": 1, "value": 64, "fingerprint": self.fp}
        defaults.update(params)
        return live_ops.handle(self.song, "ableton.set_rack_macro_value", defaults)

    def test_live_ops_fingerprint_matches_cockpit_fingerprint(self):
        self.assertEqual(live_ops._rack_fingerprint(self.read), self.fp)

    def test_moves_macro_with_raw_value_and_runs_in_one_undo_step(self):
        result = self.move(macro=1, value=90.5)

        self.assertEqual(result["track"], {"kind": "track", "index": 1, "name": "Bass"})
        self.assertEqual(result["device"], {"index": 1, "name": "Keys Rack", "path": "Keys Rack"})
        self.assertEqual(
            result["macro"], {"index": 1, "name": "Brightness", "original_name": "Macro 1"}
        )
        self.assertEqual(result["fingerprint"], self.fp)
        self.assertEqual(result["before"]["value"], 1.0)
        self.assertEqual(result["after"]["value"], 90.5)
        self.assertEqual(result["read_as"], "raw")
        self.assertEqual(self.rack.parameters[1].value, 90.5)
        self.assertEqual(self.song.undo_steps, ["begin", "end"])

    def test_moves_macro_with_display_text(self):
        result = self.move(macro=2, value="-3.0 dB")

        self.assertEqual(result["read_as"], "display")
        self.assertAlmostEqual(self.rack.parameters[2].value, 48.5, places=1)
        self.assertEqual(result["after"]["display"], "-3.0 dB")

    def test_moves_unit_display_macro_with_bare_number_and_raw_dict(self):
        # Macro 2 formats in dB, so _resolve_number adds an informational note;
        # valid in-range bare numbers and {"raw": n} must still succeed.
        first = self.move(macro=2, value=64)
        self.assertEqual(first["read_as"], "raw")
        self.assertEqual(self.rack.parameters[2].value, 64.0)

        second = self.move(macro=2, value={"raw": 32})
        self.assertEqual(second["read_as"], "raw")
        self.assertEqual(self.rack.parameters[2].value, 32.0)

    def test_text_edge_macro_refuses_clamp_and_booleans(self):
        # "Off" at 0.0 and "10.0 Hz".."100.0 Hz" across 1.0..127.0.
        self.rack.parameters[4]._display = lambda v: (
            "Off" if v < 1.0 else f"{10.0 + (v - 1.0) / 126.0 * 90.0:.1f} Hz"
        )
        before = self.rack.parameters[4].value
        with self.assertRaisesRegex(InvalidValue, "outside 'Macro 4' range"):
            self.move(macro=4, value="9.8 Hz")
        self.assertEqual(self.rack.parameters[4].value, before)

        for bad_val in (True, False, {"raw": True}):
            with self.subTest(bad_val=bad_val), self.assertRaises(InvalidValue):
                self.move(macro=1, value=bad_val)
        self.assertEqual(self.rack.parameters[1].value, 1.0)

    def test_stale_fingerprint_is_refused_without_changing_rack(self):
        before = self.rack.parameters[1].value
        with self.assertRaisesRegex(InvalidValue, "fingerprint"):
            self.move(fingerprint="deadbeefdeadbeef")
        self.assertEqual(self.rack.parameters[1].value, before)

        # Renaming a macro changes the fingerprint so an earlier one becomes stale.
        self.rack.parameters[1].name = "Tone"
        with self.assertRaisesRegex(InvalidValue, "regenerate the macro cockpit"):
            self.move(macro=1, value=40, fingerprint=self.fp)
        self.assertEqual(self.rack.parameters[1].value, before)

    def test_out_of_range_raw_and_display_values_are_refused_never_clamped(self):
        before_raw = self.rack.parameters[1].value
        before_db = self.rack.parameters[2].value
        for bad in (-1.0, 128.0, {"raw": 200.0}):
            with self.subTest(bad=bad), self.assertRaises(InvalidValue):
                self.move(macro=1, value=bad)
        # Just past max (127.0 -> +12.7 dB): must refuse rather than clamp to 12.7 dB.
        with self.assertRaisesRegex(InvalidValue, "outside 'Drive' range"):
            self.move(macro=2, value="13.0 dB")
        self.assertEqual(self.rack.parameters[1].value, before_raw)
        self.assertEqual(self.rack.parameters[2].value, before_db)

    def test_unmapped_hidden_and_non_rack_are_refused(self):
        with self.assertRaisesRegex(InvalidValue, "not mapped"):
            self.move(macro=3, value=10)
        with self.assertRaisesRegex(InvalidValue, "hidden"):
            self.move(macro=9, value=10)
        with self.assertRaisesRegex(InvalidValue, "not a Rack"):
            self.move(device="Utility", value=10)

    def test_rejects_bad_macro_index_and_empty_fingerprint(self):
        for bad_macro in (0, 17, True, "1"):
            with self.subTest(bad_macro=bad_macro), self.assertRaises(InvalidValue):
                self.move(macro=bad_macro)
        for bad_fp in ("", "   ", 123):
            with self.subTest(bad_fp=bad_fp), self.assertRaises(InvalidValue):
                self.move(fingerprint=bad_fp)

    def test_not_batchable(self):
        with self.assertRaisesRegex(LiveOpsError, "unsupported method"):
            live_ops.handle(
                self.song,
                "ableton.batch",
                {
                    "operations": [
                        {
                            "method": "ableton.set_rack_macro_value",
                            "params": {
                                "track": 1,
                                "device": 1,
                                "macro": 1,
                                "value": 50,
                                "fingerprint": self.fp,
                            },
                        }
                    ]
                },
            )

    def test_disabled_macro_raises_before_writing(self):
        self.rack.parameters[1].is_enabled = False
        before = self.rack.parameters[1].value
        with self.assertRaisesRegex(LiveOpsError, "not editable"):
            self.move(macro=1, value=50)
        self.assertEqual(self.rack.parameters[1].value, before)
        # Ensure Param import is exercised for type/coverage parity.
        self.assertIsInstance(self.rack.parameters[1], Param)
