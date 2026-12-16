"""set_track_input, select_track and transport (0.11.0), against LOM-shaped fakes.

Not run in Live. The fakes only prove the code matches its assumptions about
Track.input_routing_type, current_monitoring_state, arm, Song.view and the
Song transport properties.
"""

import math
import unittest
from types import SimpleNamespace

import _bootstrap  # noqa: F401
from test_live_ops import Routing, Song, Track

from remote_scripts.Abletonian import live_ops
from remote_scripts.Abletonian.live_ops import (
    InvalidValue,
    LiveOpsError,
    NeedsConfirmation,
    NotFound,
    NotSupported,
)


class InputTrack(Track):
    """A regular track with input routing, monitoring and arm.

    ``refuse`` maps an attribute name to a function of the value; a write the
    function accepts raises, so a test can fail one write or one restore.
    """

    def __init__(self, name, can_be_armed=True, monitoring=True):
        self.refuse = {}
        # Attributes whose writes Live accepts without raising and without
        # changing anything (arm with an unavailable input, Live 12.4.17).
        self.ignore = set()
        super().__init__(name)
        self.available_input_routing_types = (
            Routing("Ext. In"),
            Routing("All Ins"),
            Routing("No Input"),
        )
        self.input_routing_type = self.available_input_routing_types[0]
        if monitoring:
            self.current_monitoring_state = 1
        self.arm = False
        self.can_be_armed = can_be_armed
        self.writes = []

    def __setattr__(self, key, value):
        refuse = getattr(self, "refuse", {}).get(key)
        if refuse is not None and refuse(value):
            raise RuntimeError(f"Live refused {key}")
        if key in ("input_routing_type", "current_monitoring_state", "arm"):
            getattr(self, "writes", []).append(key)
        if key in getattr(self, "ignore", ()):
            return
        super().__setattr__(key, value)


class StubbornView:
    """A view that ignores a new selection, as if Live refused it."""

    def __init__(self, selected):
        self.selected_track = selected

    def __setattr__(self, key, value):
        if key == "selected_track" and "selected_track" in self.__dict__:
            return
        super().__setattr__(key, value)


class TransportSong(Song):
    def __init__(self):
        super().__init__()
        self.tracks = (
            InputTrack("Kick"),
            InputTrack("Bass"),
            InputTrack("Vox", can_be_armed=False),
        )
        self.view = SimpleNamespace(selected_track=self.tracks[0])
        self.is_playing = False
        self.record_mode = False
        self.current_song_time = 0.0
        self.tempo = 120.0
        self.calls = []

    def start_playing(self):
        self.calls.append("start_playing")
        self.is_playing = True

    def stop_playing(self):
        self.calls.append("stop_playing")
        self.is_playing = False


def routing_name(track):
    return track.input_routing_type.display_name


class SetTrackInputTests(unittest.TestCase):
    def setUp(self):
        self.song = TransportSong()
        self.kick = self.song.tracks[0]

    def call(self, **params):
        return live_ops.set_track_input(self.song, params)

    def test_sets_routing_monitoring_and_arm_together(self):
        result = self.call(track="Kick", routing_type="All Ins", monitoring="off", arm=True)

        self.assertEqual(routing_name(self.kick), "All Ins")
        self.assertEqual(self.kick.current_monitoring_state, 2)
        self.assertIs(self.kick.arm, True)
        self.assertEqual(
            result,
            {
                "track": {"kind": "track", "index": 0, "name": "Kick"},
                "input_routing_type": "All Ins",
                "available_input_routing_types": ["Ext. In", "All Ins", "No Input"],
                "monitoring": "off",
                "monitoring_state": 2,
                "arm": True,
            },
        )

    def test_each_field_can_be_sent_alone(self):
        result = self.call(track=0, routing_type="No Input")
        self.assertEqual(result["input_routing_type"], "No Input")
        self.assertEqual(self.kick.current_monitoring_state, 1)
        self.assertIs(self.kick.arm, False)

        self.assertEqual(self.call(track=0, monitoring=0)["monitoring"], "in")
        self.assertEqual(routing_name(self.kick), "No Input")

        self.assertIs(self.call(track=0, arm=True)["arm"], True)
        self.assertIs(self.call(track=0, arm=False)["arm"], False)

    def test_tracks_can_be_named_or_indexed(self):
        self.assertEqual(self.call(track=1, arm=True)["track"]["name"], "Bass")
        self.assertEqual(self.call(track="vox", monitoring="in")["track"]["index"], 2)

    def test_monitoring_accepts_numbers_and_names_in_any_case(self):
        for value, state, name in (
            (0, 0, "in"),
            (1, 1, "auto"),
            (2, 2, "off"),
            ("IN", 0, "in"),
            ("Auto", 1, "auto"),
            (" off ", 2, "off"),
        ):
            with self.subTest(value=value):
                result = self.call(track="Kick", monitoring=value)
                self.assertEqual(self.kick.current_monitoring_state, state)
                self.assertEqual((result["monitoring_state"], result["monitoring"]), (state, name))

    def test_routing_matches_exactly_first_then_ignoring_case(self):
        self.call(track="Kick", routing_type="all ins")
        self.assertEqual(routing_name(self.kick), "All Ins")

        self.kick.available_input_routing_types = (
            Routing("ext. in"),
            Routing("Ext. In"),
        )
        self.call(track="Kick", routing_type="Ext. In")
        self.assertIs(self.kick.input_routing_type, self.kick.available_input_routing_types[1])
        self.call(track="Kick", routing_type="EXT. IN")
        self.assertIs(self.kick.input_routing_type, self.kick.available_input_routing_types[0])

    def test_unknown_routing_lists_the_choices_and_changes_nothing(self):
        with self.assertRaisesRegex(InvalidValue, "Choices: Ext. In, All Ins, No Input"):
            self.call(track="Kick", routing_type="Bluetooth", monitoring="off", arm=True)
        self.assertEqual(self.kick.writes, [])
        self.assertEqual(routing_name(self.kick), "Ext. In")

    def test_bad_monitoring_values_are_refused(self):
        for bad in (3, -1, 1.5, True, False, "loud", "", [1], {"state": 1}):
            with self.subTest(bad=bad), self.assertRaises(InvalidValue):
                self.call(track="Kick", routing_type="All Ins", monitoring=bad)
        self.assertEqual(self.kick.writes, [])

    def test_arm_must_be_a_real_boolean(self):
        for bad in ("yes", "true", 1, 0, [True]):
            with self.subTest(bad=bad), self.assertRaises(InvalidValue):
                self.call(track="Kick", arm=bad)
        self.assertEqual(self.kick.writes, [])

    def test_routing_type_must_be_text(self):
        for bad in (3, True, "", "  ", ["All Ins"]):
            with self.subTest(bad=bad), self.assertRaises(InvalidValue):
                self.call(track="Kick", routing_type=bad)

    def test_needs_at_least_one_change(self):
        with self.assertRaisesRegex(InvalidValue, "at least one of routing_type, monitoring, arm"):
            self.call(track="Kick")
        with self.assertRaises(InvalidValue):
            self.call(track="Kick", routing_type=None, monitoring=None, arm=None)

    def test_track_is_required_and_must_exist(self):
        with self.assertRaisesRegex(InvalidValue, "missing required parameter 'track'"):
            self.call(arm=True)
        with self.assertRaises(NotFound):
            self.call(track="Nope", arm=True)
        with self.assertRaises(NotFound):
            self.call(track=9, arm=True)

    def test_only_regular_tracks_have_an_input(self):
        for ref in ("return:0", "A", "master"):
            with self.subTest(ref=ref), self.assertRaisesRegex(InvalidValue, "regular tracks"):
                self.call(track=ref, arm=True)

    def test_track_that_cannot_be_armed_is_refused_before_any_write(self):
        vox = self.song.tracks[2]
        with self.assertRaisesRegex(InvalidValue, "'Vox' cannot be armed"):
            self.call(track="Vox", routing_type="All Ins", arm=True)
        self.assertEqual(vox.writes, [])
        self.assertEqual(routing_name(vox), "Ext. In")
        # Routing and monitoring alone still work on that track.
        self.call(track="Vox", routing_type="All Ins", monitoring="in")
        self.assertEqual(routing_name(vox), "All Ins")

    def test_track_without_a_monitoring_state_is_refused_before_any_write(self):
        self.song.tracks = (InputTrack("Group", monitoring=False),)
        with self.assertRaises(NotSupported):
            self.call(track="Group", routing_type="All Ins", monitoring="off")
        self.assertEqual(self.song.tracks[0].writes, [])

    def test_writes_happen_in_order_routing_monitoring_arm(self):
        self.call(track="Kick", arm=True, monitoring=2, routing_type="All Ins")
        self.assertEqual(
            self.kick.writes, ["input_routing_type", "current_monitoring_state", "arm"]
        )

    def test_a_failed_write_puts_earlier_writes_back(self):
        self.kick.refuse["arm"] = lambda value: True
        original = self.kick.input_routing_type

        with self.assertRaisesRegex(LiveOpsError, "Live refused arm.*were put back"):
            self.call(track="Kick", routing_type="No Input", monitoring="off", arm=True)

        self.assertIs(self.kick.input_routing_type, original)
        self.assertEqual(self.kick.current_monitoring_state, 1)
        self.assertIs(self.kick.arm, False)

    def test_silently_ignored_arm_raises_and_puts_earlier_writes_back(self):
        # Live 12.4.17 ignores arm=True without raising when the input routing
        # is unavailable (2026-12-16 Live run).
        self.kick.ignore.add("arm")
        original = self.kick.input_routing_type

        with self.assertRaises(LiveOpsError) as caught:
            self.call(track="Kick", routing_type="No Input", monitoring="off", arm=True)

        message = str(caught.exception)
        self.assertIn("Live did not set arm to True on 'Kick'", message)
        self.assertIn("'No Input'", message)
        self.assertIn("were put back", message)
        self.assertIn("Ext. In, All Ins, No Input", caught.exception.hint)
        self.assertIs(self.kick.input_routing_type, original)
        self.assertEqual(self.kick.current_monitoring_state, 1)
        self.assertIs(self.kick.arm, False)

    def test_silently_ignored_arm_alone_says_nothing_else_changed(self):
        self.kick.ignore.add("arm")
        with self.assertRaisesRegex(LiveOpsError, "Live did not set arm to True on 'Kick'"):
            self.call(track="Kick", arm=True)
        self.assertIs(self.kick.arm, False)

    def test_ignored_disarm_is_also_caught(self):
        self.kick.arm = True
        self.kick.ignore.add("arm")
        with self.assertRaisesRegex(LiveOpsError, "Live did not set arm to False"):
            self.call(track="Kick", arm=False)

    def test_arm_is_not_checked_when_it_was_not_requested(self):
        self.kick.ignore.add("arm")
        result = self.call(track="Kick", monitoring="off")
        self.assertEqual(result["monitoring"], "off")

    def test_a_failure_on_the_second_write_restores_only_the_first(self):
        self.kick.refuse["current_monitoring_state"] = lambda value: True
        original = self.kick.input_routing_type

        with self.assertRaises(LiveOpsError):
            self.call(track="Kick", routing_type="No Input", monitoring="off", arm=True)

        self.assertIs(self.kick.input_routing_type, original)
        self.assertIs(self.kick.arm, False)
        self.assertNotIn("arm", self.kick.writes)

    def test_a_failure_on_the_first_write_says_nothing_changed(self):
        self.kick.refuse["input_routing_type"] = lambda value: True
        with self.assertRaisesRegex(LiveOpsError, "Nothing was changed"):
            self.call(track="Kick", routing_type="No Input", arm=True)
        self.assertEqual(self.kick.writes, [])

    def test_a_failed_restore_is_reported(self):
        original = self.kick.input_routing_type
        self.kick.refuse["arm"] = lambda value: True
        # Writing the new type works; putting the original back does not.
        self.kick.refuse["input_routing_type"] = lambda value: value is original

        with self.assertRaisesRegex(LiveOpsError, "Putting these back failed: input_routing_type"):
            self.call(track="Kick", routing_type="No Input", arm=True)

        self.assertEqual(routing_name(self.kick), "No Input")

    def test_arming_while_recording_needs_confirm_and_changes_nothing(self):
        for flag in ("record_mode", "session_record"):
            with self.subTest(flag=flag):
                self.kick.writes.clear()
                self.song.is_playing = True
                setattr(self.song, flag, True)
                before = (routing_name(self.kick), self.kick.current_monitoring_state)

                for confirm in ({}, {"confirm": False}):
                    with self.assertRaisesRegex(
                        NeedsConfirmation,
                        "starts recording onto it immediately.*Nothing was changed",
                    ):
                        self.call(
                            track="Kick",
                            routing_type="All Ins",
                            monitoring="off",
                            arm=True,
                            **confirm,
                        )

                self.assertEqual(self.kick.writes, [])
                self.assertEqual(
                    (routing_name(self.kick), self.kick.current_monitoring_state), before
                )
                self.assertIs(self.kick.arm, False)

                result = self.call(track="Kick", arm=True, confirm=True)
                self.assertIs(result["arm"], True)
                self.kick.arm = False
                setattr(self.song, flag, False)

    def test_arming_needs_no_confirm_when_not_recording_or_not_playing(self):
        for playing, record_mode, session_record in (
            (False, True, True),
            (True, False, False),
            (False, False, False),
        ):
            with self.subTest(playing=playing, record_mode=record_mode):
                self.song.is_playing = playing
                self.song.record_mode = record_mode
                self.song.session_record = session_record
                self.kick.arm = False

                self.assertIs(self.call(track="Kick", arm=True)["arm"], True)

    def test_already_armed_track_and_disarming_need_no_confirm(self):
        self.song.is_playing = True
        self.song.record_mode = True
        self.kick.arm = True

        self.assertIs(self.call(track="Kick", arm=True)["arm"], True)
        self.assertIs(self.call(track="Kick", arm=False)["arm"], False)

    def test_other_fields_need_no_confirm_while_recording(self):
        self.song.is_playing = True
        self.song.record_mode = True

        result = self.call(track="Kick", monitoring="off", routing_type="No Input")

        self.assertEqual(result["monitoring"], "off")
        self.assertIs(self.kick.arm, False)

    def test_a_non_bool_confirm_is_rejected_before_anything_changes(self):
        for confirm in ("true", 1, None):
            with self.subTest(confirm=confirm):
                with self.assertRaisesRegex(InvalidValue, "confirm must be true or false"):
                    self.call(track="Kick", monitoring="off", arm=True, confirm=confirm)
                self.assertEqual(self.kick.writes, [])

    def test_handle_runs_it_as_one_undo_step(self):
        live_ops.handle(self.song, "ableton.set_track_input", {"track": "Kick", "arm": True})
        self.assertEqual(self.song.undo_steps, ["begin", "end"])

    def test_it_is_registered_and_batchable(self):
        self.assertIn("ableton.set_track_input", live_ops._HANDLERS)
        self.assertIn("ableton.set_track_input", live_ops.BATCHABLE_METHODS)


class SetTrackInputBatchTests(unittest.TestCase):
    def setUp(self):
        self.song = TransportSong()
        self.kick = self.song.tracks[0]

    def batch(self, *operations, **extra):
        return live_ops.batch(
            self.song,
            {
                "operations": [
                    {"method": "ableton.set_track_input", "params": p} for p in operations
                ],
                **extra,
            },
        )

    def test_runs_in_one_undo_step_with_other_changes(self):
        result = live_ops.batch(
            self.song,
            {
                "operations": [
                    {
                        "method": "ableton.set_track_input",
                        "params": {
                            "track": "Kick",
                            "monitoring": "off",
                            "arm": True,
                            "confirm": True,
                        },
                    },
                    {
                        "method": "ableton.set_track_input",
                        "params": {"track": "Bass", "routing_type": "No Input"},
                    },
                ]
            },
        )

        self.assertIsNone(result["failed"])
        self.assertEqual(len(result["completed"]), 2)
        self.assertEqual(self.kick.current_monitoring_state, 2)
        self.assertIs(self.kick.arm, True)
        self.assertEqual(routing_name(self.song.tracks[1]), "No Input")
        self.assertEqual(result["undo_steps"], "one")
        self.assertEqual(self.song.undo_steps, ["begin", "end"])

    def test_a_bad_value_rejects_the_whole_batch_before_anything_changes(self):
        bad_second = (
            {"track": "Bass"},
            {"track": "Bass", "arm": "yes"},
            {"track": "Bass", "monitoring": 7},
            {"track": "Bass", "monitoring": True},
            {"track": "Bass", "routing_type": 5},
            {"arm": True},
        )
        for second in bad_second:
            with self.subTest(second=second):
                with self.assertRaisesRegex(InvalidValue, "operation 1: .*nothing was changed"):
                    self.batch({"track": "Kick", "arm": True}, second)
                self.assertEqual(self.kick.writes, [])
                self.assertEqual(self.song.undo_steps, [])

    def test_a_run_time_failure_is_reported_with_its_code(self):
        result = self.batch(
            {"track": "Kick", "arm": True, "confirm": True},
            {"track": "Bass", "routing_type": "Bluetooth"},
        )

        self.assertEqual(result["failed"]["index"], 1)
        self.assertEqual(result["failed"]["code"], "invalid_value")
        self.assertEqual(len(result["completed"]), 1)
        self.assertIs(self.kick.arm, True)

    def test_arm_true_needs_confirm_true_in_a_batch(self):
        # Even with Live stopped: an earlier operation could change that.
        for second in (
            {"track": "Bass", "arm": True},
            {"track": "Bass", "arm": True, "confirm": False},
        ):
            with self.subTest(second=second):
                with self.assertRaisesRegex(
                    NeedsConfirmation,
                    r'operation 1 \(ableton\.set_track_input\) with "arm": true needs '
                    r'"confirm": true inside a batch; nothing was changed',
                ):
                    self.batch({"track": "Kick", "monitoring": "off"}, second)
                self.assertEqual(self.kick.writes, [])
                self.assertEqual(self.song.tracks[1].writes, [])
                self.assertEqual(self.song.undo_steps, [])

    def test_arm_false_and_other_fields_need_no_confirm_in_a_batch(self):
        result = self.batch(
            {"track": "Kick", "arm": False},
            {"track": "Bass", "monitoring": "in", "routing_type": "No Input"},
        )

        self.assertIsNone(result["failed"])
        self.assertEqual(len(result["completed"]), 2)

    def test_a_non_bool_confirm_rejects_the_batch(self):
        with self.assertRaisesRegex(InvalidValue, "operation 0: confirm must be true or false"):
            self.batch({"track": "Kick", "arm": True, "confirm": "yes"})
        self.assertEqual(self.kick.writes, [])

    def test_arm_with_confirm_in_a_batch_runs_while_recording(self):
        self.song.is_playing = True
        self.song.record_mode = True

        result = self.batch({"track": "Kick", "arm": True, "confirm": True})

        self.assertIsNone(result["failed"])
        self.assertIs(self.kick.arm, True)

    def test_select_track_and_transport_are_not_batchable(self):
        for method in ("ableton.select_track", "ableton.transport"):
            with self.subTest(method=method):
                self.assertNotIn(method, live_ops.BATCHABLE_METHODS)
                with self.assertRaisesRegex(LiveOpsError, "unsupported method"):
                    live_ops.batch(
                        self.song,
                        {"operations": [{"method": method, "params": {"track": 0}}]},
                    )


class SelectTrackTests(unittest.TestCase):
    def setUp(self):
        self.song = TransportSong()

    def call(self, track):
        return live_ops.select_track(self.song, {"track": track})

    def test_selects_a_regular_track_by_name_or_index(self):
        self.assertEqual(
            self.call("Bass"), {"track": {"kind": "track", "index": 1, "name": "Bass"}}
        )
        self.assertIs(self.song.view.selected_track, self.song.tracks[1])
        self.call(2)
        self.assertIs(self.song.view.selected_track, self.song.tracks[2])

    def test_selects_return_and_main_tracks(self):
        self.assertEqual(
            self.call("return:1"), {"track": {"kind": "return", "index": 1, "name": "B-Delay"}}
        )
        self.assertIs(self.song.view.selected_track, self.song.return_tracks[1])
        self.assertEqual(
            self.call("master"), {"track": {"kind": "master", "index": 0, "name": "Main"}}
        )
        self.assertIs(self.song.view.selected_track, self.song.master_track)

    def test_unknown_or_missing_track(self):
        with self.assertRaises(NotFound):
            self.call("Nope")
        with self.assertRaises(NotFound):
            self.call(12)
        with self.assertRaisesRegex(InvalidValue, "missing required parameter 'track'"):
            live_ops.select_track(self.song, {})
        self.assertIs(self.song.view.selected_track, self.song.tracks[0])

    def test_refused_selection_is_reported(self):
        self.song.view = StubbornView(self.song.tracks[0])
        with self.assertRaisesRegex(LiveOpsError, "did not select track 'Bass'"):
            self.call("Bass")

    def test_a_view_that_raises_is_reported_not_swallowed(self):
        class Raising:
            selected_track = None

            def __setattr__(self, key, value):
                raise RuntimeError("view is locked")

        self.song.view = Raising()
        with self.assertRaisesRegex(RuntimeError, "view is locked"):
            self.call("Bass")

    def test_missing_view_is_not_supported(self):
        with self.assertRaises(NotSupported):
            live_ops.select_track(Song(), {"track": "Kick"})

    def test_registered_but_neither_batchable_nor_an_undo_step(self):
        self.assertIn("ableton.select_track", live_ops._HANDLERS)
        self.assertNotIn("ableton.select_track", live_ops.BATCHABLE_METHODS)
        self.assertNotIn("ableton.select_track", live_ops.UNDO_STEP_METHODS)
        live_ops.handle(self.song, "ableton.select_track", {"track": "Bass"})
        self.assertEqual(self.song.undo_steps, [])


class TransportTests(unittest.TestCase):
    def setUp(self):
        self.song = TransportSong()

    def call(self, **params):
        return live_ops.transport(self.song, params)

    def test_status_only_reads(self):
        self.song.is_playing = True
        self.song.current_song_time = 12.5
        self.song.tempo = 98.0

        result = self.call(action="status")

        self.assertEqual(
            result,
            {
                "action": "status",
                "is_playing": True,
                "record_mode": False,
                "time_beats": 12.5,
                "tempo": 98.0,
            },
        )
        self.assertEqual(self.song.calls, [])
        self.assertEqual(self.song.undo_steps, [])

    def test_play_and_stop_carry_the_next_tick_note_and_status_does_not(self):
        # Live 12.4.17 applies transport changes on the next engine tick
        # (2026-12-16 Live run).
        note = (
            "Live applies transport changes on the next engine tick; "
            "call transport status to confirm."
        )
        self.assertEqual(self.call(action="play")["note"], note)
        self.assertEqual(self.call(action="stop")["note"], note)
        self.assertNotIn("note", self.call(action="status"))
        self.assertNotIn("note", self.call())

    def test_status_is_the_default_action(self):
        self.assertEqual(self.call()["action"], "status")
        self.assertEqual(self.song.calls, [])

    def test_missing_live_properties_read_as_defaults(self):
        result = live_ops.transport(SimpleNamespace(), {"action": "status"})
        self.assertEqual(
            result,
            {
                "action": "status",
                "is_playing": False,
                "record_mode": False,
                "time_beats": 0.0,
                "tempo": 0.0,
            },
        )

    def test_play_starts_playback_without_recording(self):
        self.song.record_mode = True

        result = self.call(action="play")

        self.assertEqual(self.song.calls, ["start_playing"])
        self.assertIs(result["is_playing"], True)
        self.assertIs(result["record_mode"], False)
        self.assertEqual(result["time_beats"], 0.0)

    def test_play_from_a_position(self):
        result = self.call(action="play", time_beats=16)

        self.assertEqual(self.song.current_song_time, 16.0)
        self.assertIsInstance(self.song.current_song_time, float)
        self.assertEqual(result["time_beats"], 16.0)
        self.assertEqual(self.song.calls, ["start_playing"])

    def test_play_from_zero_is_allowed(self):
        self.song.current_song_time = 9.0
        self.call(action="play", time_beats=0)
        self.assertEqual(self.song.current_song_time, 0.0)

    def test_play_without_a_position_keeps_the_playhead(self):
        self.song.current_song_time = 9.0
        self.call(action="play")
        self.assertEqual(self.song.current_song_time, 9.0)

    def test_record_needs_confirm_and_changes_nothing_without_it(self):
        self.song.current_song_time = 3.0
        for params in ({"record": True}, {"record": True, "confirm": False}):
            with self.subTest(params=params):
                with self.assertRaisesRegex(
                    NeedsConfirmation, "in real time.*Nothing was changed"
                ):
                    self.call(action="play", time_beats=8, **params)
                self.assertEqual(self.song.calls, [])
                self.assertIs(self.song.record_mode, False)
                self.assertEqual(self.song.current_song_time, 3.0)
                self.assertIs(self.song.is_playing, False)

    def test_confirmed_record_turns_on_record_mode_then_plays(self):
        result = self.call(action="play", record=True, confirm=True, time_beats=4)

        self.assertIs(self.song.record_mode, True)
        self.assertEqual(self.song.calls, ["start_playing"])
        self.assertEqual(self.song.current_song_time, 4.0)
        self.assertIs(result["record_mode"], True)
        self.assertIs(result["is_playing"], True)

    def test_confirm_alone_does_not_start_recording(self):
        result = self.call(action="play", confirm=True)
        self.assertIs(result["record_mode"], False)

    def test_stop_stops_playback_and_turns_recording_off(self):
        self.call(action="play", record=True, confirm=True)

        result = self.call(action="stop")

        self.assertEqual(self.song.calls, ["start_playing", "stop_playing"])
        self.assertIs(result["is_playing"], False)
        self.assertIs(result["record_mode"], False)

    def test_stop_when_already_stopped_is_harmless(self):
        result = self.call(action="stop")
        self.assertIs(result["is_playing"], False)
        self.assertEqual(self.song.calls, ["stop_playing"])

    def test_unknown_actions_are_refused(self):
        for bad in ("pause", "PLAY", "", None, 1, ["play"]):
            with self.subTest(bad=bad), self.assertRaisesRegex(InvalidValue, "action must be"):
                self.call(action=bad)
        self.assertEqual(self.song.calls, [])

    def test_confirm_and_record_must_be_real_booleans(self):
        for key in ("confirm", "record"):
            for bad in ("true", "yes", 1, 0, None):
                with self.subTest(key=key, bad=bad), self.assertRaises(InvalidValue):
                    self.call(action="play", **{key: bad})
        self.assertEqual(self.song.calls, [])
        self.assertIs(self.song.record_mode, False)

    def test_a_string_confirm_never_unlocks_recording(self):
        with self.assertRaises(InvalidValue):
            self.call(action="play", record=True, confirm="true")
        self.assertEqual(self.song.calls, [])

    def test_record_is_only_for_play(self):
        for action in ("status", "stop"):
            with self.subTest(action=action), self.assertRaisesRegex(InvalidValue, "only be used"):
                self.call(action=action, record=True, confirm=True)
        self.assertEqual(self.song.calls, [])

    def test_time_beats_is_only_for_play(self):
        for action in ("status", "stop"):
            with self.subTest(action=action), self.assertRaisesRegex(InvalidValue, "only be used"):
                self.call(action=action, time_beats=4)
        self.assertEqual(self.song.calls, [])

    def test_time_beats_must_be_a_finite_number_of_zero_or_more(self):
        for bad in (-0.5, -1, math.nan, math.inf, -math.inf, True, "4", [4]):
            with self.subTest(bad=bad), self.assertRaises(InvalidValue):
                self.call(action="play", time_beats=bad)
        self.assertEqual(self.song.calls, [])
        self.assertEqual(self.song.current_song_time, 0.0)

    def test_registered_but_neither_batchable_nor_an_undo_step(self):
        self.assertIn("ableton.transport", live_ops._HANDLERS)
        self.assertNotIn("ableton.transport", live_ops.BATCHABLE_METHODS)
        self.assertNotIn("ableton.transport", live_ops.UNDO_STEP_METHODS)
        live_ops.handle(self.song, "ableton.transport", {"action": "play"})
        self.assertEqual(self.song.undo_steps, [])

    def test_a_song_that_cannot_start_or_stop_is_not_supported(self):
        song = SimpleNamespace(record_mode=False, current_song_time=0.0)
        with self.assertRaises(NotSupported):
            live_ops.transport(song, {"action": "play"})
        with self.assertRaises(NotSupported):
            live_ops.transport(song, {"action": "stop"})


class MonitoringTableTests(unittest.TestCase):
    def test_names_and_states_are_inverse(self):
        self.assertEqual(live_ops.MONITORING_STATES, {"in": 0, "auto": 1, "off": 2})
        self.assertEqual(live_ops.MONITORING_NAMES, {0: "in", 1: "auto", 2: "off"})
        for name, state in live_ops.MONITORING_STATES.items():
            self.assertEqual(live_ops.MONITORING_NAMES[state], name)


if __name__ == "__main__":
    unittest.main()
