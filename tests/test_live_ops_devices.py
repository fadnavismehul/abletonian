"""list_devices detail levels and get_device (issue #42); printed paths (issue #24)."""

import json
import unittest
from types import SimpleNamespace

import _bootstrap  # noqa: F401
from test_live_ops import Param, Song, gain_display
from test_live_ops_mix_session import Chain, plain, rack

from remote_scripts.Abletonian import live_ops
from remote_scripts.Abletonian.live_ops import LiveOpsError


class RecordingParam(Param):
    """A Param that records every write to ``value``, so reads can prove none."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.writes = []

    def __setattr__(self, key, value):
        if key == "value" and "writes" in self.__dict__:
            self.writes.append(value)
        object.__setattr__(self, key, value)


def simpler(name, parameter_count=40):
    """A Simpler-sized device: Device On plus many continuous parameters."""

    parameters = [RecordingParam("Device On", 1.0, items=("Off", "On"))]
    parameters += [
        RecordingParam(f"Param {i}", 0.5, display=lambda v: f"{v * 100:.0f} %")
        for i in range(parameter_count - 1)
    ]
    return SimpleNamespace(
        name=name,
        class_name="OriginalSimpler",
        class_display_name="Simpler",
        can_have_chains=False,
        is_active=True,
        parameters=tuple(parameters),
    )


def utility():
    return SimpleNamespace(
        name="Utility",
        class_name="StereoGain",
        class_display_name="Utility",
        can_have_chains=False,
        is_active=True,
        parameters=(
            RecordingParam("Device On", 1.0, items=("Off", "On")),
            RecordingParam("Output", 0.0, -1.0, 1.0, display=gain_display),
            RecordingParam("Width", 0.5),
            RecordingParam("Mute", 0.0, items=("Off", "On")),
        ),
    )


def all_payloads(result):
    found = []

    def walk(devices):
        for device in devices:
            found.append(device)
            for chain in device.get("chains", []) + device.get("return_chains", []):
                walk(chain.get("devices", []))

    for track in result["tracks"]:
        walk(track["devices"])
    return found


def all_objects(devices):
    """Live device objects in the order list_devices prints them."""

    found = []
    for device in devices:
        found.append(device)
        if getattr(device, "can_have_chains", False):
            for chain in (*device.chains, *getattr(device, "return_chains", ())):
                found.extend(all_objects(chain.devices))
    return found


class DrumKitSong:
    """The C78 Core Kit from issue #24: chains 4 and 6 are both "Guiro Short"."""

    def __init__(self, pads=16):
        self.song = Song()
        self.track = self.song.tracks[0]
        names = ["Kick", "Snare", "Clap", "Hat", "Guiro Short", "Tom", "Guiro Short"]
        names += [f"Pad {i}" for i in range(len(names), pads)]
        self.chains = [
            Chain(name, [simpler(name), plain("Saturator"), plain("Reverb")]) for name in names
        ]
        self.kit = rack(
            "C78 Core Kit",
            self.chains,
            return_chains=[Chain("Room", [plain("Limiter")])],
            class_name="DrumGroupDevice",
        )
        self.utility = utility()
        self.track.devices = [self.kit, self.utility]

    def call(self, method, **params):
        return live_ops.handle(self.song, method, params)


class ListDevicesDetailTests(unittest.TestCase):
    def setUp(self):
        self.kit = DrumKitSong()

    def test_compact_has_names_paths_and_chain_counts_but_no_parameters(self):
        result = self.kit.call("ableton.list_devices", track=0, detail="compact")

        self.assertEqual(result["detail"], "compact")
        rack_payload, utility_payload = result["tracks"][0]["devices"]
        self.assertEqual(rack_payload["path"], "C78 Core Kit")
        self.assertEqual(rack_payload["class_name"], "DrumGroupDevice")
        self.assertTrue(utility_payload["is_active"])
        kick = rack_payload["chains"][0]
        self.assertEqual((kick["index"], kick["name"], kick["device_count"]), (0, "Kick", 3))
        self.assertEqual(kick["devices"][0]["path"], "C78 Core Kit/Kick/Kick")
        self.assertNotIn("parameters", json.dumps(result))

    def test_include_parameters_true_is_still_the_full_listing(self):
        result = self.kit.call("ableton.list_devices", track=0, include_parameters=True)

        self.assertEqual(result["detail"], "full")
        for payload in all_payloads(result):
            self.assertIn("parameters", payload)
        utility_payload = result["tracks"][0]["devices"][1]
        self.assertEqual(utility_payload["parameters"][1]["name"], "Output")
        self.assertEqual(utility_payload["parameters"][0]["options"], ["Off", "On"])

    def test_include_parameters_wins_over_detail(self):
        result = self.kit.call(
            "ableton.list_devices", track=0, detail="full", include_parameters=False
        )

        self.assertEqual(result["detail"], "compact")
        self.assertNotIn("parameters", json.dumps(result))

    def test_bridge_default_is_unchanged_without_either_switch(self):
        one_track = self.kit.call("ableton.list_devices", track=0)
        whole_set = self.kit.call("ableton.list_devices")

        self.assertEqual(one_track["detail"], "full")
        self.assertEqual(whole_set["detail"], "compact")

    def test_max_depth_zero_lists_chains_without_their_devices(self):
        result = self.kit.call("ableton.list_devices", track=0, max_depth=0, detail="full")

        rack_payload = result["tracks"][0]["devices"][0]
        self.assertEqual(result["max_depth"], 0)
        self.assertEqual(len(rack_payload["chains"]), 16)
        self.assertEqual(
            rack_payload["chains"][4],
            {"index": 4, "name": "Guiro Short", "device_count": 3, "truncated": True},
        )
        self.assertEqual(rack_payload["return_chains"][0]["name"], "Room")
        self.assertNotIn("devices", json.dumps(rack_payload["chains"]))
        self.assertIn("parameters", rack_payload)  # the rack's own parameters only

    def test_compact_and_max_depth_shrink_a_drum_rack_listing(self):
        def size(**params):
            return len(json.dumps(self.kit.call("ableton.list_devices", track=0, **params)))

        full = size(include_parameters=True)
        compact = size(detail="compact")
        shallow = size(detail="compact", max_depth=0)

        self.assertLess(compact * 5, full)
        self.assertLess(shallow * 3, compact)

    def test_rejects_bad_detail_and_max_depth(self):
        for params in (
            {"detail": "everything"},
            {"max_depth": -1},
            {"max_depth": live_ops.MAX_RACK_DEPTH + 1},
            {"max_depth": "2"},
            {"max_depth": True},
            {"include_parameters": "yes"},
        ):
            with self.subTest(params=params), self.assertRaises(LiveOpsError):
                self.kit.call("ableton.list_devices", track=0, **params)


class GetDeviceTests(unittest.TestCase):
    def setUp(self):
        self.kit = DrumKitSong()

    def get(self, device, **params):
        return self.kit.call("ableton.get_device", track=0, device=device, **params)["device"]

    def test_reads_every_parameter_of_one_device(self):
        device = self.get("Utility")

        self.assertEqual(device["path"], "Utility")
        self.assertEqual(device["parameter_count"], 4)
        output = device["parameters"][1]
        self.assertEqual(output["index"], 1)
        self.assertEqual(output["name"], "Output")
        self.assertEqual(output["original_name"], "Output")
        self.assertEqual((output["value"], output["min"], output["max"]), (0.0, -1.0, 1.0))
        self.assertEqual(output["display"], "0.0 dB")
        self.assertEqual(device["parameters"][3]["options"], ["Off", "On"])

    def test_filters_by_substring_list_and_alias(self):
        self.assertEqual([p["name"] for p in self.get(1, parameters="mu")["parameters"]], ["Mute"])
        names = [p["name"] for p in self.get(1, parameters=["width", "DEVICE"])["parameters"]]
        self.assertEqual(names, ["Device On", "Width"])
        # Utility shows "Gain"; the API calls it "Output".
        self.assertEqual(
            [p["name"] for p in self.get(1, parameters="Gain")["parameters"]], ["Output"]
        )

    def test_no_match_lists_the_parameters(self):
        with self.assertRaisesRegex(LiveOpsError, "Parameters: Device On, Output, Width, Mute"):
            self.get("Utility", parameters="Cutoff")
        for bad in ("", [], [3], {"a": 1}):
            with self.subTest(bad=bad), self.assertRaises(LiveOpsError):
                self.get("Utility", parameters=bad)

    def test_reads_a_device_inside_a_duplicate_named_chain(self):
        device = self.get("C78 Core Kit/6/Guiro Short", parameters="Device On")

        self.assertEqual(device["path"], "C78 Core Kit/6/Guiro Short")
        self.assertEqual(device["class_name"], "OriginalSimpler")
        self.assertEqual(len(device["parameters"]), 1)

    def test_a_rack_lists_its_chains_without_their_devices(self):
        device = self.get("C78 Core Kit")

        self.assertEqual(len(device["chains"]), 16)
        self.assertEqual(device["chains"][0]["device_count"], 3)
        self.assertNotIn("devices", json.dumps(device["chains"]))
        self.assertEqual(device["return_chains"][0]["name"], "Room")

    def test_a_device_with_many_parameters_comes_back_in_a_short_form(self):
        self.kit.track.devices.append(simpler("Operator", parameter_count=250))

        device = self.get("Operator")

        self.assertTrue(device["parameters_compact"])
        self.assertIn("parameters", device["note"])
        self.assertEqual(device["parameter_count"], 250)
        self.assertEqual(len(device["parameters"]), 250)
        self.assertEqual(
            device["parameters"][1],
            {"index": 1, "name": "Param 0", "value": 0.5, "display": "50 %"},
        )
        short = len(json.dumps(device))
        full = len(json.dumps(self.get("Operator", parameters="Param")))
        self.assertLess(short, full)

    def test_a_filter_gets_the_full_form_even_on_a_big_device(self):
        self.kit.track.devices.append(simpler("Operator", parameter_count=250))

        device = self.get("Operator", parameters=["Device On", "Param 100"])

        self.assertNotIn("parameters_compact", device)
        self.assertNotIn("note", device)
        self.assertEqual([p["name"] for p in device["parameters"]], ["Device On", "Param 100"])
        self.assertEqual(device["parameters"][0]["options"], ["Off", "On"])
        self.assertEqual(device["parameters"][1]["min"], 0.0)
        self.assertIn("original_name", device["parameters"][1])

    def test_forty_parameters_still_come_back_in_full(self):
        self.kit.track.devices.append(simpler("Simpler", parameter_count=40))
        device = self.get("Simpler")
        self.assertNotIn("parameters_compact", device)
        self.assertIn("max", device["parameters"][1])

        self.kit.track.devices.append(simpler("Simpler 2", parameter_count=41))
        self.assertTrue(self.get("Simpler 2")["parameters_compact"])

    def test_reads_do_not_change_the_set(self):
        parameters = [
            parameter
            for device in all_objects(self.kit.track.devices)
            for parameter in getattr(device, "parameters", ())
            if isinstance(parameter, RecordingParam)
        ]
        self.assertIn(self.kit.utility.parameters[1], parameters)

        self.get("Utility")
        self.get("Utility", parameters="Gain")
        self.get("C78 Core Kit/Kick/Kick")
        self.kit.call("ableton.list_devices", track=0, detail="full")

        self.assertEqual([p.writes for p in parameters if p.writes], [])
        self.assertEqual(self.kit.song.undo_steps, [])
        self.assertEqual(len(self.kit.track.devices), 2)

    def test_unknown_device(self):
        with self.assertRaisesRegex(LiveOpsError, "no device named"):
            self.get("Compressor")
        with self.assertRaisesRegex(LiveOpsError, "ambiguous"):
            self.get("C78 Core Kit/Guiro Short/Guiro Short")


class PrintedPathsResolveTests(unittest.TestCase):
    """Issue #24: every path list_devices prints resolves to the device it labels."""

    def setUp(self):
        self.kit = DrumKitSong()

    def test_duplicate_chain_names_print_the_index(self):
        result = self.kit.call("ableton.list_devices", track=0, detail="compact")
        paths = [payload["path"] for payload in all_payloads(result)]

        self.assertIn("C78 Core Kit/4/Guiro Short", paths)
        self.assertIn("C78 Core Kit/6/Guiro Short", paths)
        self.assertNotIn("C78 Core Kit/Guiro Short/Guiro Short", paths)
        self.assertIn("C78 Core Kit/Tom/Tom", paths)

    def test_every_printed_path_resolves_to_that_object(self):
        expected = all_objects(self.kit.track.devices)
        for params in ({"detail": "compact"}, {"include_parameters": True}):
            result = self.kit.call("ableton.list_devices", track=0, **params)
            payloads = all_payloads(result)
            self.assertEqual(len(payloads), len(expected))
            for payload, device in zip(payloads, expected, strict=True):
                with self.subTest(path=payload["path"], **params):
                    self.assertEqual(payload["name"], device.name)
                    path, _index, found, _owner = live_ops.resolve_device_path(
                        self.kit.track, payload["path"]
                    )
                    self.assertIs(found, device)
                    self.assertEqual(path, payload["path"])
                    read = self.kit.call("ableton.get_device", track=0, device=payload["path"])[
                        "device"
                    ]
                    self.assertEqual(read["path"], payload["path"])


class PluginDisplayTextTests(unittest.TestCase):
    """Display text on plugin-shaped parameters (issue #16).

    Plugins show thousands separators ("1,200 Hz") and spell units their own
    way ("250 msec"). Fakes only prove the code matches these shapes; no real
    VST/AU plugin has been run in Live.
    """

    @staticmethod
    def linear_hz():
        # Valhalla Supermassive LowCut shape: raw 0..1 maps linearly to 10..2000 Hz.
        return Param("LowCut", 0.5, display=lambda raw: f"{10 + raw * 1990:,.0f} Hz")

    @staticmethod
    def log_hz():
        def shown(raw):
            hz = 20 * 1000**raw
            return f"{hz:.0f} Hz" if hz < 1000 else f"{hz / 1000:.2f} kHz"

        return Param("Freq", 0.5, display=shown)

    @staticmethod
    def time_msec():
        def shown(raw):
            ms = 10000**raw
            return f"{ms:.0f} msec" if ms < 1000 else f"{ms / 1000:.2f} sec"

        return Param("Delay", 0.5, display=shown)

    @staticmethod
    def off_then_hz():
        def shown(raw):
            if raw < 0.05:
                return "Off"
            return f"{10 + (raw - 0.05) / 0.95 * 1990:.0f} Hz"

        return Param("HighPass", 0.0, display=shown)

    def assert_sets(self, parameter, text, expected_display):
        raw = live_ops.value_for_display(parameter, text)
        self.assertEqual(parameter.str_for_value(raw), expected_display, text)
        return raw

    def test_linear_frequency_accepts_plain_separated_and_khz_text(self):
        knob = self.linear_hz()
        for text, shown in (
            ("400 Hz", "400 Hz"),
            ("400Hz", "400 Hz"),
            ("1,200 Hz", "1,200 Hz"),
            ("1.2 kHz", "1,200 Hz"),
            ("1.2kHz", "1,200 Hz"),
        ):
            with self.subTest(text=text):
                self.assert_sets(knob, text, shown)

    def test_log_frequency_accepts_hz_and_khz_text(self):
        knob = self.log_hz()
        self.assert_sets(knob, "400 Hz", "400 Hz")
        self.assert_sets(knob, "2.5kHz", "2.50 kHz")

    def test_time_accepts_msec_and_sec_text(self):
        knob = self.time_msec()
        self.assert_sets(knob, "250 msec", "250 msec")
        self.assert_sets(knob, "0.5 sec", "500 msec")

    def test_display_numbers_parse_with_separators_and_units(self):
        self.assertEqual(live_ops.parse_display_number("1,200 Hz"), 1200.0)
        self.assertEqual(live_ops.parse_display_number("20,000.5 Hz"), 20000.5)
        self.assertEqual(live_ops.parse_display_number("250 msec"), 0.25)
        self.assertEqual(live_ops.parse_display_number("0.5 sec"), 0.5)
        self.assertEqual(live_ops.parse_display_number("1.5kHz"), 1500.0)
        self.assertEqual(live_ops.parse_display_number("850 ms"), 0.85)

    def test_off_at_minimum_does_not_block_a_numeric_search(self):
        knob = self.off_then_hz()
        self.assertEqual(knob.str_for_value(knob.min), "Off")
        self.assert_sets(knob, "400 Hz", "400 Hz")
        self.assert_sets(knob, "1,200 Hz", "1200 Hz")

    def test_off_still_matches_the_minimum(self):
        knob = self.off_then_hz()
        self.assertEqual(live_ops.value_for_display(knob, "Off"), 0.0)
        self.assertEqual(live_ops.value_for_display(knob, "off"), 0.0)

    def test_out_of_range_error_shows_display_at_both_ends(self):
        for knob, low, high in (
            (self.linear_hz(), "10 Hz", "2,000 Hz"),
            (self.off_then_hz(), "Off", "2000 Hz"),
        ):
            with self.subTest(low=low):
                with self.assertRaises(LiveOpsError) as caught:
                    live_ops.value_for_display(knob, "9000 Hz")
                self.assertIn(f"'{low}' to '{high}'", str(caught.exception))

    def test_unreadable_text_error_shows_display_at_both_ends(self):
        for knob, low, high in (
            (self.linear_hz(), "10 Hz", "2,000 Hz"),
            (self.off_then_hz(), "Off", "2000 Hz"),
        ):
            with self.subTest(low=low):
                with self.assertRaises(LiveOpsError) as caught:
                    live_ops.value_for_display(knob, "banana")
                self.assertIn(f"'{low}' to '{high}'", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
