"""Arrangement clips and audio clip gain (issue #50), against LOM-shaped fakes.

The fakes follow the Cycling '74 LOM docs: ``Track.arrangement_clips``
(Live 11+), and ``Clip.name``, ``start_time``, ``end_time``,
``is_audio_clip``, ``muted``, ``gain`` (normalized 0..1) and
``gain_display_string``. The gain-to-dB curve below is invented; the real
one is unknown, which is why the script searches the display text instead
of computing dB. Not validated in Live.
"""

import math
import unittest

import _bootstrap  # noqa: F401
from test_live_ops import Song

from remote_scripts.Abletonian import live_ops
from remote_scripts.Abletonian.live_ops import InvalidValue, LiveOpsError, NotFound, NotSupported


def gain_text(gain):
    # Invented, non-linear: 0 shows "-inf dB", 1 shows "24.0 dB".
    if gain <= 0:
        return "-inf dB"
    return f"{-70 + 94 * math.sqrt(gain):.1f} dB"


class Clip:
    def __init__(self, name, start, end, audio=True, gain=0.5, muted=False):
        self.name = name
        self.start_time = start
        self.end_time = end
        self.is_audio_clip = audio
        self.muted = muted
        self.writes = 0
        self.color_index = 4
        self.color = 0x445566
        if audio:
            self._gain = gain

    @property
    def gain(self):
        if not self.is_audio_clip:
            raise RuntimeError("MIDI clips have no gain")
        return self._gain

    @gain.setter
    def gain(self, value):
        if not self.is_audio_clip:
            raise RuntimeError("MIDI clips have no gain")
        if not 0.0 <= value <= 1.0:
            raise ValueError("gain out of range")
        self.writes += 1
        self._gain = value

    @property
    def gain_display_string(self):
        if not self.is_audio_clip:
            raise RuntimeError("MIDI clips have no gain")
        return gain_text(self._gain)


class LaggingClip(Clip):
    """A display that shows the gain from before the last write."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._shown = self._gain

    @Clip.gain.setter
    def gain(self, value):
        self._shown = self._gain
        self._gain = value
        self.writes += 1

    @property
    def gain_display_string(self):
        return gain_text(self._shown)


class FailingRestoreClip(Clip):
    """Refuses to take its original gain back, as if Live rejected the write."""

    @Clip.gain.setter
    def gain(self, value):
        if self.writes and value == 0.25:
            raise RuntimeError("restore refused")
        Clip.gain.fset(self, value)


class ClipSong(Song):
    def __init__(self):
        super().__init__()
        self.signature_numerator = 4
        self.signature_denominator = 4
        bass = self.tracks[1]
        bass.arrangement_clips = (
            Clip("Bass Intro", 0.0, 16.0, gain=0.25),
            Clip("Bass Riff", 17.5, 33.0),
            Clip("Bass Riff", 64.0, 80.0, muted=True),
        )
        self.tracks[0].arrangement_clips = (Clip("Kick MIDI", 4.0, 8.0, audio=False),)


class ListClipsTests(unittest.TestCase):
    def setUp(self):
        self.song = ClipSong()

    def call(self, method, **params):
        return live_ops.handle(self.song, method, params)

    def test_lists_arrangement_clips_with_positions_and_gain(self):
        result = self.call("ableton.list_clips", track="Bass")

        self.assertEqual(result["track"], {"kind": "track", "index": 1, "name": "Bass"})
        self.assertEqual(result["time_signature"], "4/4")
        intro, riff, muted = result["clips"]
        self.assertEqual(
            intro,
            {
                "index": 0,
                "name": "Bass Intro",
                "start_beats": 0.0,
                "end_beats": 16.0,
                "length_beats": 16.0,
                "start_bar": "1.1.1",
                "end_bar": "5.1.1",
                "is_audio": True,
                "gain": 0.25,
                "gain_display": "-23.0 dB",
            },
        )
        self.assertEqual(riff["start_bar"], "5.2.3")
        self.assertNotIn("muted", riff)
        self.assertTrue(muted["muted"])

    def test_midi_clips_have_no_gain(self):
        clip = self.call("ableton.list_clips", track=0)["clips"][0]
        self.assertFalse(clip["is_audio"])
        self.assertNotIn("gain", clip)
        self.assertEqual(clip["start_bar"], "2.1.1")

    def test_bar_positions_follow_the_time_signature(self):
        self.song.signature_numerator, self.song.signature_denominator = 6, 8
        result = self.call("ableton.list_clips", track="Bass")

        self.assertEqual(result["time_signature"], "6/8")
        # A 6/8 bar is 3 quarter notes; beat 17.5 is bar 6, eighth 6, 1st sixteenth.
        self.assertEqual(result["clips"][1]["start_bar"], "6.6.1")
        del self.song.signature_numerator
        result = self.call("ableton.list_clips", track="Bass")
        self.assertIsNone(result["time_signature"])
        self.assertIsNone(result["clips"][0]["start_bar"])

    def test_listing_does_not_change_the_set(self):
        self.call("ableton.list_clips", track="Bass")

        self.assertEqual([c.writes for c in self.song.tracks[1].arrangement_clips], [0, 0, 0])
        self.assertEqual(self.song.undo_steps, [])

    def test_tracks_without_arrangement_clips(self):
        self.assertEqual(self.call("ableton.list_clips", track="A")["clips"], [])
        self.assertEqual(self.call("ableton.list_clips", track="main")["clips"], [])
        with self.assertRaises(NotSupported):
            self.call("ableton.list_clips", track="Vox")
        with self.assertRaises(NotFound):
            self.call("ableton.list_clips", track="Nope")


class SetClipGainTests(unittest.TestCase):
    def setUp(self):
        self.song = ClipSong()
        self.clips = self.song.tracks[1].arrangement_clips

    def call(self, method, **params):
        return live_ops.handle(self.song, method, params)

    def test_sets_gain_by_display_text_as_one_undo_step(self):
        result = self.call("ableton.set_clip_gain", track="Bass", clip=0, gain_db="-3 dB")

        self.assertEqual(result["clip"], {"index": 0, "name": "Bass Intro"})
        self.assertEqual(result["before"], {"gain": 0.25, "gain_display": "-23.0 dB"})
        self.assertEqual(result["after"]["gain_display"], "-3.0 dB")
        self.assertEqual(self.clips[0].gain_display_string, "-3.0 dB")
        self.assertEqual(self.song.undo_steps, ["begin", "end"])

    def test_number_of_db_and_clip_by_hash_index_or_unique_name(self):
        self.call("ableton.set_clip_gain", track=1, clip="#1", gain_db=-6)
        self.assertEqual(self.clips[1].gain_display_string, "-6.0 dB")
        self.call("ableton.set_clip_gain", track=1, clip="bass intro", gain_db=0)
        self.assertEqual(self.clips[0].gain_display_string, "0.0 dB")

    def test_gain_text_forms_that_are_accepted(self):
        for text, shown in (("+3", "3.0 dB"), ("-6dB", "-6.0 dB"), (" -1.5 db ", "-1.5 dB"),
                            ("0", "0.0 dB"), ("-inf", "-inf dB")):
            with self.subTest(gain_db=text):
                self.call("ableton.set_clip_gain", track=1, clip=0, gain_db=text)
                self.assertEqual(self.clips[0].gain_display_string, shown)

    def test_minus_infinity_and_the_top_of_the_range(self):
        self.call("ableton.set_clip_gain", track=1, clip=0, gain_db="-inf dB")
        self.assertEqual(self.clips[0].gain, 0.0)
        result = self.call("ableton.set_clip_gain", track=1, clip=0, gain_db="24 dB")
        self.assertEqual(self.clips[0].gain, 1.0)
        self.assertNotIn("note", result)

    def test_gain_just_past_the_top_is_clamped_with_a_note(self):
        result = self.call("ableton.set_clip_gain", track=1, clip=0, gain_db="25 dB")

        self.assertEqual(self.clips[0].gain, 1.0)
        self.assertIn("'24.0 dB'", result["note"])

    def test_out_of_range_gain_is_refused_and_put_back(self):
        with self.assertRaises(InvalidValue) as raised:
            self.call("ableton.set_clip_gain", track=1, clip=0, gain_db=40)

        self.assertIn("put back", str(raised.exception))
        self.assertEqual(self.clips[0].gain, 0.25)

    def test_out_of_range_gain_error_names_the_range_not_a_raw_value(self):
        # Live 12.4.16, 2026-11-08: -200 dB was refused with "Use a raw value
        # between 0.0 and 1.0", but gain_db takes no raw value.
        with self.assertRaises(InvalidValue) as raised:
            self.call("ableton.set_clip_gain", track=1, clip=0, gain_db=-200)

        message = str(raised.exception) + " " + str(raised.exception.hint)
        self.assertNotIn("raw value", message)
        self.assertIn("'-inf dB'", message)
        self.assertIn("'24.0 dB'", message)
        self.assertNotIn("..", message)

    def test_midi_clip_is_refused_without_writing(self):
        self.song.tracks[1].arrangement_clips = (Clip("Keys", 0.0, 4.0, audio=False),)
        with self.assertRaisesRegex(InvalidValue, "MIDI clip"):
            self.call("ableton.set_clip_gain", track=1, clip=0, gain_db=-3)

    def test_bad_clip_and_gain_references(self):
        with self.assertRaisesRegex(LiveOpsError, "ambiguous.*1, 2"):
            self.call("ableton.set_clip_gain", track=1, clip="Bass Riff", gain_db=-3)
        with self.assertRaisesRegex(NotFound, "out of range"):
            self.call("ableton.set_clip_gain", track=1, clip=9, gain_db=-3)
        with self.assertRaisesRegex(NotFound, "0:Bass Intro"):
            self.call("ableton.set_clip_gain", track=1, clip="Outro", gain_db=-3)
        with self.assertRaises(InvalidValue):
            self.call("ableton.set_clip_gain", track=1, clip=0, gain_db="loud")
        # Live 12.4.16, 2026-11-08: "#0" (a clip reference) was read as 0 dB.
        for bad in ("#0", "-3 dB louder", "3 Hz", "1/8", "about -3"):
            with self.subTest(gain_db=bad), self.assertRaises(InvalidValue):
                self.call("ableton.set_clip_gain", track=1, clip=0, gain_db=bad)
        for bad in (True, {"raw": 0.7}, [-3], None, float("nan")):
            with self.subTest(gain_db=bad), self.assertRaises(LiveOpsError):
                self.call("ableton.set_clip_gain", track=1, clip=0, gain_db=bad)
        self.assertEqual([c.writes for c in self.clips], [0, 0, 0])

    def test_a_display_that_lags_the_write_is_refused_and_put_back(self):
        clip = LaggingClip("Lag", 0.0, 4.0, gain=0.3)
        self.song.tracks[1].arrangement_clips = (clip,)

        with self.assertRaisesRegex(LiveOpsError, "did not follow the value"):
            self.call("ableton.set_clip_gain", track=1, clip=0, gain_db=-3)
        self.assertEqual(clip._gain, 0.3)

    def test_batch_shape_checks_gain_before_anything_runs(self):
        with self.assertRaisesRegex(InvalidValue, "operation 1.*nothing was changed"):
            self.call(
                "ableton.batch",
                operations=[
                    {
                        "method": "ableton.set_clip_gain",
                        "params": {"track": 1, "clip": 0, "gain_db": "-3 dB"},
                    },
                    {
                        "method": "ableton.set_clip_gain",
                        "params": {"track": 1, "clip": 1, "gain_db": {"raw": 0.7}},
                    },
                ],
            )
        self.assertEqual([c.writes for c in self.clips], [0, 0, 0])
        self.assertEqual(self.song.undo_steps, [])

    def test_a_lagging_display_is_refused_when_the_gain_starts_at_the_top(self):
        # With writes 0, 1, 0, 1 a one-write lag from gain 1.0 looked consistent.
        clip = LaggingClip("Lag", 0.0, 4.0, gain=1.0)
        self.song.tracks[1].arrangement_clips = (clip,)

        with self.assertRaisesRegex(LiveOpsError, "did not follow the value"):
            self.call("ableton.set_clip_gain", track=1, clip=0, gain_db=-3)
        self.assertEqual(clip._gain, 1.0)

    def test_a_failed_restore_keeps_the_error_and_says_the_gain_was_not_put_back(self):
        clip = FailingRestoreClip("Stuck", 0.0, 4.0, gain=0.25)
        self.song.tracks[1].arrangement_clips = (clip,)

        with self.assertRaises(LiveOpsError) as raised:
            self.call("ableton.set_clip_gain", track=1, clip=0, gain_db=40)

        message = str(raised.exception)
        self.assertIn("no gain of clip", message)
        self.assertIn("restore refused", message)
        self.assertIn("could NOT be put back", message)
        self.assertIn("'-23.0 dB'", message)

    def test_runs_inside_a_batch(self):
        result = self.call(
            "ableton.batch",
            operations=[
                {
                    "method": "ableton.set_clip_gain",
                    "params": {"track": "Bass", "clip": 0, "gain_db": "-12 dB"},
                }
            ],
        )
        self.assertIsNone(result["failed"])
        self.assertEqual(self.clips[0].gain_display_string, "-12.0 dB")


class FailingColorClip(Clip):
    """Refuses to take a new color, as if Live rejected the write."""

    @property
    def color_index(self):
        return self._color_index

    @color_index.setter
    def color_index(self, value):
        if value == 99:
            raise RuntimeError("color refused")
        self._color_index = value


class NoneColorIndexClip(Clip):
    """Clip whose color_index starts as None and rejects None writes."""

    def __init__(self, *args, color=0x112233, **kwargs):
        super().__init__(*args, **kwargs)
        self._color_index = None
        self.color = color

    @property
    def color_index(self):
        return self._color_index

    @color_index.setter
    def color_index(self, value):
        if value is None:
            raise TypeError("color_index cannot be None")
        self._color_index = value


class SetClipNameTests(unittest.TestCase):
    def setUp(self):
        self.song = ClipSong()
        self.clips = self.song.tracks[1].arrangement_clips

    def test_renames_one_clip_in_one_undo_step(self):
        result = live_ops.handle(
            self.song, "ableton.set_clip_name", {"track": "Bass", "clip": 0, "name": "Bass"}
        )

        self.assertEqual(result["clip"], {"index": 0, "before": "Bass Intro", "after": "Bass"})
        self.assertEqual(self.clips[0].name, "Bass")
        self.assertEqual(self.song.undo_steps, ["begin", "end"])

    def test_name_must_be_text(self):
        with self.assertRaises(live_ops.InvalidValue):
            live_ops.handle(self.song, "ableton.set_clip_name", {"track": 1, "clip": 0, "name": 3})

    def test_runs_inside_a_batch(self):
        result = live_ops.handle(
            self.song,
            "ableton.batch",
            {
                "operations": [
                    {
                        "method": "ableton.set_clip_name",
                        "params": {"track": "Bass", "clip": 0, "name": "Intro A"},
                    },
                    {
                        "method": "ableton.set_clip_name",
                        "params": {"track": "Bass", "clip": 1, "name": ""},
                    },
                ]
            },
        )
        self.assertIsNone(result["failed"])
        self.assertEqual(self.clips[0].name, "Intro A")
        self.assertEqual(self.clips[1].name, "")

    def test_batch_checks_name_before_anything_runs(self):
        for bad_params in (
            {"track": 1, "clip": 1, "name": 3},
            {"track": 1, "clip": 1},
        ):
            with self.subTest(bad_params=bad_params):
                with self.assertRaisesRegex(InvalidValue, "operation 1.*nothing was changed"):
                    live_ops.handle(
                        self.song,
                        "ableton.batch",
                        {
                            "operations": [
                                {
                                    "method": "ableton.set_clip_name",
                                    "params": {"track": 1, "clip": 0, "name": "Changed"},
                                },
                                {"method": "ableton.set_clip_name", "params": bad_params},
                            ]
                        },
                    )
                self.assertEqual(self.clips[0].name, "Bass Intro")
                self.assertEqual(self.song.undo_steps, [])


class SetClipColorTests(unittest.TestCase):
    def setUp(self):
        self.song = ClipSong()
        self.clips = self.song.tracks[1].arrangement_clips
        self.song.tracks[1].color_index = 9

    def call(self, **params):
        return live_ops.handle(self.song, "ableton.set_clip_color", params)

    def test_one_clip_by_color_index_reports_before_and_after_in_one_undo_step(self):
        result = self.call(track="Bass", clip=1, color_index=12)

        self.assertEqual(result["track"], {"kind": "track", "index": 1, "name": "Bass"})
        (changed,) = result["clips"]
        self.assertEqual(changed["index"], 1)
        self.assertEqual(changed["before"]["color_index"], 4)
        self.assertEqual(changed["after"]["color_index"], 12)
        self.assertEqual([c.color_index for c in self.clips], [4, 12, 4])
        self.assertEqual(self.song.undo_steps, ["begin", "end"])

    def test_all_clips_by_hex_color(self):
        result = self.call(track=1, **{"all": True}, color="#FF0000")

        self.assertEqual([c.color for c in self.clips], [0xFF0000] * 3)
        self.assertEqual([c["index"] for c in result["clips"]], [0, 1, 2])
        self.assertEqual(result["clips"][0]["before"]["color"], "#445566")
        self.assertEqual(result["clips"][0]["after"]["color"], "#FF0000")
        self.assertEqual(self.song.undo_steps, ["begin", "end"])

    def test_match_track_copies_the_track_color_index(self):
        self.call(track="Bass", **{"all": True}, match_track=True)

        self.assertEqual([c.color_index for c in self.clips], [9, 9, 9])

    def test_clip_by_name_and_midi_clips_are_colorable(self):
        self.call(track=1, clip="bass intro", color_index=2)
        self.call(track=0, **{"all": True}, color_index=3)

        self.assertEqual(self.clips[0].color_index, 2)
        self.assertEqual(self.song.tracks[0].arrangement_clips[0].color_index, 3)

    def test_choosing_clips_and_color_needs_exactly_one_of_each(self):
        bad_calls = (
            {"color_index": 1},
            {"clip": 0, "all": True, "color_index": 1},
            {"clip": 0},
            {"clip": 0, "color_index": 1, "color": "#FF0000"},
            {"clip": 0, "match_track": True, "color_index": 1},
            {"clip": 0, "all": "yes", "color_index": 1},
            {"clip": 0, "color_index": "3"},
            {"clip": 0, "color_index": True},
            {"clip": 0, "color": "red"},
            {"clip": 0, "match_track": False},
        )
        for params in bad_calls:
            with self.subTest(params=params), self.assertRaises(InvalidValue):
                self.call(track=1, **params)
        self.assertEqual([c.color_index for c in self.clips], [4, 4, 4])

    def test_missing_clip_and_empty_track(self):
        with self.assertRaisesRegex(NotFound, "out of range"):
            self.call(track=1, clip=9, color_index=1)
        with self.assertRaisesRegex(NotFound, "no arrangement clips"):
            self.call(track="A", **{"all": True}, color_index=1)

    def test_match_track_refuses_a_track_without_a_color_index(self):
        del self.song.tracks[1].color_index
        with self.assertRaises(NotSupported):
            self.call(track=1, clip=0, match_track=True)

    def test_a_failed_write_puts_the_earlier_clips_back(self):
        second = FailingColorClip("Stuck", 20.0, 24.0)
        second.color_index = 4
        self.song.tracks[1].arrangement_clips = (self.clips[0], second)

        with self.assertRaisesRegex(LiveOpsError, "color refused.*put back"):
            self.call(track=1, **{"all": True}, color_index=99)
        self.assertEqual(self.clips[0].color_index, 4)

    def test_three_clips_middle_failure_restores_earlier_clip(self):
        middle = FailingColorClip("Stuck", 20.0, 24.0)
        middle.color_index = 4
        self.song.tracks[1].arrangement_clips = (self.clips[0], middle, self.clips[2])

        with self.assertRaisesRegex(LiveOpsError, "color refused.*put back"):
            self.call(track=1, **{"all": True}, color_index=99)
        self.assertEqual(self.clips[0].color_index, 4)
        self.assertEqual(self.clips[2].color_index, 4)

    def test_three_clips_first_failure_raises_cleanly(self):
        first = FailingColorClip("Stuck", 0.0, 4.0)
        first.color_index = 4
        self.song.tracks[1].arrangement_clips = (first, self.clips[1], self.clips[2])

        with self.assertRaisesRegex(LiveOpsError, "color refused.*Nothing was changed"):
            self.call(track=1, **{"all": True}, color_index=99)
        self.assertEqual(self.clips[1].color_index, 4)
        self.assertEqual(self.clips[2].color_index, 4)

    def test_rollback_skips_none_color_index(self):
        with_rgb = NoneColorIndexClip("Has RGB", 0.0, 4.0, color=0x112233)
        without_rgb = NoneColorIndexClip("No RGB", 4.0, 8.0, color=None)
        failing = FailingColorClip("Stuck", 8.0, 12.0)
        failing.color_index = 4
        self.song.tracks[1].arrangement_clips = (with_rgb, without_rgb, failing)

        with self.assertRaisesRegex(LiveOpsError, "color refused.*put back"):
            self.call(track=1, **{"all": True}, color_index=99)
        self.assertEqual(with_rgb.color, 0x112233)
        self.assertIsNone(without_rgb.color)

    def test_batch_checks_clip_color_before_anything_runs(self):
        for bad_params in (
            {"track": 1, "clip": 1, "color": "red"},
            {"track": 1, "color_index": 2},
            {"track": 1, "clip": 1, "all": True, "color_index": 2},
            {"track": 1, "clip": True, "color_index": 2},
        ):
            with self.subTest(bad_params=bad_params):
                with self.assertRaisesRegex(InvalidValue, "operation 1.*nothing was changed"):
                    self.call_batch(
                        [
                            {
                                "method": "ableton.set_clip_color",
                                "params": {"track": 1, "clip": 0, "color_index": 7},
                            },
                            {"method": "ableton.set_clip_color", "params": bad_params},
                        ]
                    )
                self.assertEqual([c.color_index for c in self.clips], [4, 4, 4])
                self.assertEqual(self.song.undo_steps, [])

    def test_can_be_batched(self):
        result = self.call_batch(
            [
                {
                    "method": "ableton.set_clip_color",
                    "params": {"track": 1, "clip": 0, "color_index": 7},
                },
                {
                    "method": "ableton.set_clip_color",
                    "params": {"track": 1, "clip": 1, "match_track": True},
                },
            ]
        )

        self.assertIsNone(result["failed"])
        self.assertEqual([c.color_index for c in self.clips], [7, 9, 4])

    def call_batch(self, operations):
        return live_ops.handle(self.song, "ableton.batch", {"operations": operations})


if __name__ == "__main__":
    unittest.main()
