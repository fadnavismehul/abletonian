import unittest

from abletonian.adapters.base import (
    AdapterHealth,
    AdapterRefused,
    AdapterResponseError,
    Batch,
    ClipColorChange,
    ClipGainChange,
    ClipNameChange,
    ClipNotesQuery,
    ClipNotesWrite,
    DawAdapter,
    DeviceDelete,
    DeviceInsert,
    MidiClipCreate,
    MixerChange,
    RackMacroValueSet,
    TrackInputChange,
    TrackQuery,
    TrackSelect,
    TransportRequest,
    UndoRequest,
    UnsupportedOperation,
    _check_note_list,
)

HEALTH = {
    "target_daw": "ableton",
    "adapter_type": "ableton_remote_script",
    "adapter_version": "0.5.0",
    "live_version": "12.4.16",
    "protocol_version": "abletonian.bridge.v1",
    "capabilities": ["list_tracks", "set_mixer"],
    "unsupported_capabilities": ["create_track"],
}


class RequestParamsTests(unittest.TestCase):
    def test_none_fields_are_left_out(self) -> None:
        change = MixerChange(track="Bass", volume="-6 dB")
        self.assertEqual(change.params(), {"track": "Bass", "volume": "-6 dB"})

    def test_defaults_are_sent(self) -> None:
        self.assertEqual(
            TrackQuery().params(),
            {"include_returns": True, "include_master": True, "detail": "compact"},
        )

    def test_mappings_become_plain_dicts(self) -> None:
        change = DeviceInsert(track=0, device_name="Utility", parameters={"Gain": "-3 dB"})
        self.assertEqual(type(change.params()["parameters"]), dict)

    def test_delete_always_sends_confirm(self) -> None:
        self.assertEqual(
            DeviceDelete(track=0, device=1).params(),
            {"track": 0, "device": 1, "confirm": False},
        )
        self.assertTrue(DeviceDelete(track=0, device=1, confirm=True).params()["confirm"])

    def test_operation_names_match_bridge_methods(self) -> None:
        self.assertEqual(MixerChange.OPERATION, "set_mixer")
        self.assertEqual(UndoRequest.OPERATION, "undo")


class BatchTests(unittest.TestCase):
    def test_empty_batch_is_refused(self) -> None:
        with self.assertRaises(ValueError):
            Batch(operations=())

    def test_batch_holds_only_changes(self) -> None:
        with self.assertRaises(TypeError):
            Batch(operations=(TrackQuery(),))  # type: ignore[arg-type]

    def test_batch_stores_a_tuple(self) -> None:
        batch = Batch(operations=[MixerChange(track=0, mute=True)])  # type: ignore[arg-type]
        self.assertIsInstance(batch.operations, tuple)

    def test_batch_keeps_order(self) -> None:
        first = MixerChange(track=0, mute=True)
        second = DeviceDelete(track=1, device=0, confirm=True)
        self.assertEqual(Batch(operations=(first, second)).operations, (first, second))


class UndoRequestTests(unittest.TestCase):
    def test_count_must_be_in_range(self) -> None:
        for bad in (0, -3, 21, True, 1.5, "2"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                UndoRequest(count=bad)  # type: ignore[arg-type]

    def test_valid_counts(self) -> None:
        self.assertEqual(UndoRequest(count=20, confirm=True).count, 20)


class ClipGainChangeTests(unittest.TestCase):
    def test_gain_is_a_number_or_text_only(self) -> None:
        for bad in ({"raw": 0.7}, True, None, [-3]):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                ClipGainChange(track=1, clip=0, gain_db=bad)  # type: ignore[arg-type]
        self.assertEqual(ClipGainChange(track=1, clip=0, gain_db=-3).gain_db, -3)
        self.assertEqual(ClipGainChange(track=1, clip=0, gain_db="-3 dB").gain_db, "-3 dB")


class ClipColorChangeTests(unittest.TestCase):
    def test_needs_one_clip_choice_and_one_color_choice(self) -> None:
        for bad in (
            {},
            {"clip": 0},
            {"clip": True, "color_index": 1},
            {"clip": [0], "color_index": 1},
            {"clip": 0, "all": True, "color_index": 1},
            {"clip": 0, "color_index": 1, "color": "#FF0000"},
            {"all": True, "match_track": True, "color_index": 1},
            {"clip": 0, "color_index": True},
            {"clip": 0, "match_track": False},
            {"clip": 0, "color": "red"},
            {"clip": 0, "color": "FF0000"},
            {"clip": 0, "color": "#12345"},
            {"clip": 0, "color": "#GGGGGG"},
            {"clip": 0, "color": 123},
            {"clip": 0, "color": True},
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                ClipColorChange(track=1, **bad)  # type: ignore[arg-type]
        self.assertEqual(
            ClipColorChange(track=1, all=True, match_track=True).params(),
            {"track": 1, "all": True, "match_track": True},
        )
        self.assertEqual(
            ClipColorChange(track="Bass", clip="#2", color="#FF0000").params(),
            {"track": "Bass", "clip": "#2", "color": "#FF0000"},
        )


class ClipNameChangeTests(unittest.TestCase):
    def test_validates_clip_and_name(self) -> None:
        for bad in (
            {"clip": True, "name": "Intro"},
            {"clip": [0], "name": "Intro"},
            {"clip": 0, "name": 3},
            {"clip": 0, "name": None},
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                ClipNameChange(track=1, **bad)  # type: ignore[arg-type]
        self.assertEqual(
            ClipNameChange(track="Bass", clip=0, name="Intro").params(),
            {"track": "Bass", "clip": 0, "name": "Intro"},
        )
        self.assertEqual(
            ClipNameChange(track=1, clip="#2", name="").params(),
            {"track": 1, "clip": "#2", "name": ""},
        )


class TrackInputChangeTests(unittest.TestCase):
    def test_operation_name_and_batchability(self) -> None:
        self.assertEqual(TrackInputChange.OPERATION, "set_track_input")
        change = TrackInputChange(track=0, arm=True)
        self.assertEqual(Batch(operations=(change,)).operations, (change,))

    def test_params_leave_out_unset_fields(self) -> None:
        full = TrackInputChange(track="Vox", routing_type="Ext. In", monitoring="auto", arm=False)
        self.assertEqual(
            full.params(),
            {"track": "Vox", "routing_type": "Ext. In", "monitoring": "auto", "arm": False},
        )
        monitoring_only = TrackInputChange(track=1, monitoring=0)
        self.assertEqual(monitoring_only.params(), {"track": 1, "monitoring": 0})

    def test_confirm_is_sent_only_when_true(self) -> None:
        self.assertIs(TrackInputChange(track=0, arm=True).confirm, False)
        self.assertEqual(TrackInputChange(track=0, arm=True).params(), {"track": 0, "arm": True})
        self.assertEqual(
            TrackInputChange(track=0, arm=True, confirm=False).params(),
            {"track": 0, "arm": True},
        )
        self.assertEqual(
            TrackInputChange(track=0, arm=True, confirm=True).params(),
            {"track": 0, "arm": True, "confirm": True},
        )

    def test_confirm_must_be_a_bool(self) -> None:
        for bad in ("true", 1, 0, None):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                TrackInputChange(track=0, arm=True, confirm=bad)  # type: ignore[arg-type]

    def test_monitoring_accepts_numbers_and_names(self) -> None:
        for good in (0, 1, 2, "in", "auto", "off", "IN", " Off "):
            with self.subTest(good=good):
                self.assertEqual(TrackInputChange(track=0, monitoring=good).monitoring, good)

    def test_bad_requests_are_refused_up_front(self) -> None:
        for bad in (
            {"track": 0},
            {"track": 0, "routing_type": None, "monitoring": None, "arm": None},
            {"track": True, "arm": True},
            {"track": 0, "routing_type": ""},
            {"track": 0, "routing_type": "  "},
            {"track": 0, "routing_type": 3},
            {"track": 0, "monitoring": 3},
            {"track": 0, "monitoring": -1},
            {"track": 0, "monitoring": True},
            {"track": 0, "monitoring": 1.0},
            {"track": 0, "monitoring": "loud"},
            {"track": 0, "arm": "yes"},
            {"track": 0, "arm": 1},
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                TrackInputChange(**bad)  # type: ignore[arg-type]

    def test_is_frozen(self) -> None:
        change = TrackInputChange(track=0, arm=True)
        with self.assertRaises(AttributeError):
            change.arm = False  # type: ignore[misc]


class TrackSelectTests(unittest.TestCase):
    def test_params_and_operation(self) -> None:
        self.assertEqual(TrackSelect.OPERATION, "select_track")
        self.assertEqual(TrackSelect(track="return:0").params(), {"track": "return:0"})
        self.assertEqual(TrackSelect(track=0).params(), {"track": 0})

    def test_bool_track_is_refused(self) -> None:
        with self.assertRaises(ValueError):
            TrackSelect(track=True)  # type: ignore[arg-type]

    def test_is_not_a_batch_member(self) -> None:
        with self.assertRaises(TypeError):
            Batch(operations=(TrackSelect(track=0),))  # type: ignore[arg-type]


class TransportRequestTests(unittest.TestCase):
    def test_defaults_are_a_status_read(self) -> None:
        request = TransportRequest()
        self.assertEqual(TransportRequest.OPERATION, "transport")
        self.assertEqual(
            request.params(), {"action": "status", "record": False, "confirm": False}
        )

    def test_play_params(self) -> None:
        self.assertEqual(
            TransportRequest(action="play", time_beats=8, record=True, confirm=True).params(),
            {"action": "play", "time_beats": 8.0, "record": True, "confirm": True},
        )
        self.assertEqual(
            TransportRequest(action="play", time_beats=0).params()["time_beats"], 0.0
        )

    def test_stop_params(self) -> None:
        self.assertEqual(
            TransportRequest(action="stop").params(),
            {"action": "stop", "record": False, "confirm": False},
        )

    def test_bad_requests_are_refused_up_front(self) -> None:
        for bad in (
            {"action": "pause"},
            {"action": "PLAY"},
            {"action": None},
            {"action": "play", "confirm": "true"},
            {"action": "play", "confirm": 1},
            {"action": "play", "record": "yes"},
            {"action": "play", "record": 1},
            {"action": "status", "record": True},
            {"action": "stop", "record": True, "confirm": True},
            {"action": "status", "time_beats": 4},
            {"action": "stop", "time_beats": 0},
            {"action": "play", "time_beats": -1},
            {"action": "play", "time_beats": float("nan")},
            {"action": "play", "time_beats": float("inf")},
            {"action": "play", "time_beats": True},
            {"action": "play", "time_beats": "4"},
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                TransportRequest(**bad)  # type: ignore[arg-type]

    def test_is_not_a_batch_member(self) -> None:
        with self.assertRaises(TypeError):
            Batch(operations=(TransportRequest(),))  # type: ignore[arg-type]


class MidiRequestTests(unittest.TestCase):
    def test_clip_notes_query_validation(self) -> None:
        q = ClipNotesQuery(track=0, clip="Riff", from_beats=0.0, to_beats=4.0)
        self.assertEqual(
            q.params(),
            {"track": 0, "clip": "Riff", "from_beats": 0.0, "to_beats": 4.0},
        )
        for bad in (
            {"track": 0, "clip": True},
            {"track": 0, "clip": 0, "from_beats": -1},
            {"track": 0, "clip": 0, "from_beats": 4, "to_beats": 4},
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                ClipNotesQuery(**bad)  # type: ignore[arg-type]

    def test_midi_clip_create_validation(self) -> None:
        note = {"pitch": "C3", "start_beats": 0, "duration_beats": 1}
        req = MidiClipCreate(track=1, start_beats=0, length_beats=4, name="Riff", notes=(note,))
        self.assertEqual(req.params()["notes"], [note])
        for bad in (
            {"track": 1, "start_beats": -1, "length_beats": 4},
            {"track": 1, "start_beats": 0, "length_beats": 0},
            {"track": 1, "start_beats": 0, "length_beats": 5000},
            {"track": 1, "start_beats": 0, "length_beats": 4, "notes": []},
            {"track": 1, "start_beats": 0, "length_beats": 4, "notes": "bad"},
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                MidiClipCreate(**bad)  # type: ignore[arg-type]

    def test_clip_notes_write_validation(self) -> None:
        note = {"pitch": 60, "start_beats": 0, "duration_beats": 1}
        req = ClipNotesWrite(track=0, clip=0, notes=(note,), mode="replace", confirm=True)
        self.assertEqual(req.params()["confirm"], True)
        self.assertEqual(req.params()["mode"], "replace")
        for bad in (
            {"track": 0, "clip": False, "notes": (note,)},
            {"track": 0, "clip": 0, "notes": (note,), "mode": "overwrite"},
            {"track": 0, "clip": 0, "notes": (note,), "confirm": "true"},
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                ClipNotesWrite(**bad)  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            _check_note_list([{"pitch": 60}] * 2001)


class HealthTests(unittest.TestCase):
    def test_valid_health(self) -> None:
        health = AdapterHealth.from_wire(HEALTH)
        self.assertEqual(health.adapter_version, "0.5.0")
        self.assertEqual(health.daw_version, "12.4.16")
        self.assertEqual(health.capabilities, frozenset({"list_tracks", "set_mixer"}))
        self.assertEqual(health.unsupported_capabilities, frozenset({"create_track"}))

    def test_rejects_non_objects(self) -> None:
        with self.assertRaises(AdapterResponseError):
            AdapterHealth.from_wire(["not", "a", "dict"])

    def test_rejects_missing_version(self) -> None:
        with self.assertRaises(AdapterResponseError):
            AdapterHealth.from_wire({**HEALTH, "adapter_version": ""})

    def test_rejects_bad_capabilities(self) -> None:
        for bad in (None, "list_tracks", ["list_tracks", 3]):
            with self.subTest(bad=bad), self.assertRaises(AdapterResponseError):
                AdapterHealth.from_wire({**HEALTH, "capabilities": bad})

    def test_rejects_non_text_daw_version(self) -> None:
        with self.assertRaises(AdapterResponseError):
            AdapterHealth.from_wire({**HEALTH, "live_version": 12})


class ErrorTests(unittest.TestCase):
    def test_refused_includes_code_and_hint(self) -> None:
        error = AdapterRefused("no track 'X'", code="not_found", hint="Use list_tracks.")
        self.assertEqual(str(error), "not_found: no track 'X' Hint: Use list_tracks.")

    def test_unsupported_names_the_operation(self) -> None:
        error = UnsupportedOperation("set_track_output_routing")
        self.assertIn("set track output routing", str(error))



class RackMacroValueSetTests(unittest.TestCase):
    def test_validates_macro_fingerprint_and_value(self) -> None:
        for bad in (
            {"track": True, "device": 0, "macro": 1, "value": 64, "fingerprint": "abc"},
            {"track": 0, "device": False, "macro": 1, "value": 64, "fingerprint": "abc"},
            {"track": 0, "device": 0, "macro": 0, "value": 64, "fingerprint": "abc"},
            {"track": 0, "device": 0, "macro": 17, "value": 64, "fingerprint": "abc"},
            {"track": 0, "device": 0, "macro": True, "value": 64, "fingerprint": "abc"},
            {"track": 0, "device": 0, "macro": 1, "value": True, "fingerprint": "abc"},
            {"track": 0, "device": 0, "macro": 1, "value": "  ", "fingerprint": "abc"},
            {"track": 0, "device": 0, "macro": 1, "value": {"raw": True}, "fingerprint": "abc"},
            {"track": 0, "device": 0, "macro": 1, "value": {"x": 1}, "fingerprint": "abc"},
            {"track": 0, "device": 0, "macro": 1, "value": 64, "fingerprint": "  "},
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                RackMacroValueSet(**bad)  # type: ignore[arg-type]
        req = RackMacroValueSet(track=0, device="Rack", macro=5, value="0.0 dB", fingerprint="fp1")
        self.assertEqual(
            req.params(),
            {"track": 0, "device": "Rack", "macro": 5, "value": "0.0 dB", "fingerprint": "fp1"},
        )


class ProtocolTests(unittest.TestCase):
    def test_an_object_without_methods_is_not_an_adapter(self) -> None:
        self.assertNotIsInstance(object(), DawAdapter)

    def test_a_full_implementation_is_an_adapter(self) -> None:
        names = [
            name
            for name in vars(DawAdapter)
            if not name.startswith("_") and callable(getattr(DawAdapter, name))
        ]
        implementation = type("Impl", (), {name: lambda self, *a: {} for name in names})()
        self.assertIsInstance(implementation, DawAdapter)


if __name__ == "__main__":
    unittest.main()
