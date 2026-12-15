"""Arrangement MIDI clip creation and note read/write (issue #48), against LOM fakes."""

import unittest
from types import SimpleNamespace

import _bootstrap  # noqa: F401
from test_live_ops import Song

from remote_scripts.Abletonian import live_ops
from remote_scripts.Abletonian.live_ops import (
    InvalidValue,
    LiveOpsError,
    NeedsConfirmation,
    NotSupported,
)


class MidiClip:
    def __init__(self, name, start, end, notes=(), audio=False):
        self.name = name
        self.start_time = start
        self.end_time = end
        self.length = end - start
        self.is_midi_clip = not audio
        self.is_audio_clip = audio
        self.muted = False
        self._notes = [dict(note) for note in notes]
        self.fail_add = False
        self.fail_rename = False

    def __setattr__(self, key, value):
        if key == "name" and getattr(self, "fail_rename", False):
            raise RuntimeError("rename failed")
        super().__setattr__(key, value)

    def get_notes_extended(self, from_pitch, pitch_span, from_time, time_span):
        out = []
        for note in self._notes:
            if not (from_pitch <= note["pitch"] < from_pitch + pitch_span):
                continue
            if not (from_time <= note["start_time"] < from_time + time_span):
                continue
            out.append(SimpleNamespace(**note))
        return tuple(out)

    def add_new_notes(self, specs):
        if self.fail_add:
            raise RuntimeError("add_new_notes failed")
        for spec in specs:
            self._notes.append(
                {
                    "pitch": spec.pitch,
                    "start_time": spec.start_time,
                    "duration": spec.duration,
                    "velocity": spec.velocity,
                    "mute": spec.mute,
                }
            )

    def remove_notes_extended(self, from_pitch, pitch_span, from_time, time_span):
        self._notes = [
            note
            for note in self._notes
            if not (
                from_pitch <= note["pitch"] < from_pitch + pitch_span
                and from_time <= note["start_time"] < from_time + time_span
            )
        ]


class MidiTrack:
    def __init__(self, name, clips=(), midi=True):
        self.name = name
        self.has_midi_input = midi
        self.arrangement_clips = list(clips)
        self.devices = ()
        self.mixer_device = SimpleNamespace(
            volume=SimpleNamespace(name="Volume", value=0.85, min=0.0, max=1.0),
            panning=SimpleNamespace(name="Pan", value=0.0, min=-1.0, max=1.0),
            sends=(),
        )
        self.mute = False
        self.solo = False
        self.deleted = []

    def create_midi_clip(self, start_time, length):
        for existing in self.arrangement_clips:
            if not (
                start_time + length <= existing.start_time or start_time >= existing.end_time
            ):
                raise RuntimeError("clip overlaps an existing clip")
        clip = MidiClip("", start_time, start_time + length)
        self.arrangement_clips.append(clip)
        self.arrangement_clips.sort(key=lambda c: c.start_time)

    def delete_clip(self, clip):
        self.deleted.append(clip)
        self.arrangement_clips.remove(clip)


def _fake_spec(pitch, start_time, duration, velocity, mute):
    return SimpleNamespace(
        pitch=pitch,
        start_time=start_time,
        duration=duration,
        velocity=velocity,
        mute=mute,
    )


class MidiTestCase(unittest.TestCase):
    def setUp(self):
        self.orig_note_spec = live_ops._note_spec
        self.addCleanup(setattr, live_ops, "_note_spec", self.orig_note_spec)
        live_ops._note_spec = _fake_spec

        self.midi_clip = MidiClip(
            "Riff",
            0.0,
            4.0,
            notes=[
                {"pitch": 64, "start_time": 1.5, "duration": 0.5, "velocity": 85, "mute": False},
                {"pitch": 60, "start_time": 0.0, "duration": 1.0, "velocity": 100, "mute": False},
            ],
        )
        self.audio_clip = MidiClip("Loop", 0.0, 4.0, audio=True)
        self.midi_track = MidiTrack("2-MIDI", [self.midi_clip], midi=True)
        self.audio_track = MidiTrack("3-Audio", [self.audio_clip], midi=False)
        self.song = Song()
        self.song.tracks = [self.midi_track, self.audio_track]


class PitchTests(unittest.TestCase):
    def test_pitch_parsing_and_names(self):
        self.assertEqual(live_ops._parse_pitch(60), 60)
        self.assertEqual(live_ops._parse_pitch("C3"), 60)
        self.assertEqual(live_ops._parse_pitch("F#1"), 42)
        self.assertEqual(live_ops._parse_pitch("Bb2"), 58)
        self.assertEqual(live_ops._parse_pitch("C-2"), 0)
        self.assertEqual(live_ops._parse_pitch("G8"), 127)
        self.assertEqual(live_ops._pitch_name(60), "C3")
        self.assertEqual(live_ops._pitch_name(0), "C-2")
        self.assertEqual(live_ops._pitch_name(127), "G8")

        for bad in (True, -1, 128, "H3", "C9", "not-a-note"):
            with self.subTest(bad=bad), self.assertRaises(InvalidValue):
                live_ops._parse_pitch(bad)


class GetClipNotesTests(MidiTestCase):
    def test_reads_sorted_notes_and_slice(self):
        full = live_ops.handle(self.song, "ableton.get_clip_notes", {"track": 0, "clip": 0})
        self.assertEqual(full["note_count"], 2)
        self.assertFalse(full["truncated"])
        self.assertEqual([n["name"] for n in full["notes"]], ["C3", "E3"])
        self.assertEqual(self.song.undo_steps, [])

        sliced = live_ops.handle(
            self.song,
            "ableton.get_clip_notes",
            {"track": 0, "clip": "Riff", "from_beats": 1.0, "to_beats": 4.0},
        )
        self.assertEqual([n["pitch"] for n in sliced["notes"]], [64])

    def test_truncates_at_max_notes_read(self):
        orig = live_ops.MAX_NOTES_READ
        self.addCleanup(setattr, live_ops, "MAX_NOTES_READ", orig)
        live_ops.MAX_NOTES_READ = 1
        res = live_ops.handle(self.song, "ableton.get_clip_notes", {"track": 0, "clip": 0})
        self.assertEqual(res["note_count"], 2)
        self.assertEqual(len(res["notes"]), 1)
        self.assertTrue(res["truncated"])
        self.assertIn("Showing the first 1 of 2", res["note"])

    def test_refuses_audio_clip_and_bad_range(self):
        with self.assertRaisesRegex(InvalidValue, "audio clip"):
            live_ops.handle(self.song, "ableton.get_clip_notes", {"track": 1, "clip": 0})
        with self.assertRaisesRegex(InvalidValue, "greater than from_beats"):
            live_ops.handle(
                self.song,
                "ableton.get_clip_notes",
                {"track": 0, "clip": 0, "from_beats": 2.0, "to_beats": 2.0},
            )


class WriteClipNotesTests(MidiTestCase):
    def test_add_and_warning_for_note_past_end(self):
        res = live_ops.handle(
            self.song,
            "ableton.write_clip_notes",
            {
                "track": 0,
                "clip": 0,
                "notes": [{"pitch": "G3", "start_beats": 3.5, "duration_beats": 1.0}],
            },
        )
        self.assertEqual(res["mode"], "add")
        self.assertEqual(res["notes_written"], 1)
        self.assertEqual(res["notes_removed"], 0)
        self.assertEqual(res["note_count"], 3)
        self.assertIn("cut off", res["warning"])
        self.assertEqual(self.song.undo_steps, ["begin", "end"])

    def test_replace_requires_confirm_and_restores_on_add_failure(self):
        with self.assertRaises(NeedsConfirmation):
            live_ops.handle(
                self.song,
                "ableton.write_clip_notes",
                {
                    "track": 0,
                    "clip": 0,
                    "mode": "replace",
                    "notes": [{"pitch": 69, "start_beats": 0, "duration_beats": 1}],
                },
            )
        self.assertEqual(len(self.midi_clip._notes), 2)

        ok = live_ops.handle(
            self.song,
            "ableton.write_clip_notes",
            {
                "track": 0,
                "clip": 0,
                "mode": "replace",
                "confirm": True,
                "notes": [{"pitch": "A3", "start_beats": 0, "duration_beats": 2}],
            },
        )
        self.assertEqual(ok["notes_removed"], 2)
        self.assertEqual(ok["note_count"], 1)

        # Rollback when _add_notes fails during replace
        calls = {"n": 0}

        def fail_first_add(specs):
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("Live boom")
            MidiClip.add_new_notes(self.midi_clip, specs)

        self.midi_clip.add_new_notes = fail_first_add
        with self.assertRaisesRegex(LiveOpsError, "removed notes were put back"):
            live_ops.handle(
                self.song,
                "ableton.write_clip_notes",
                {
                    "track": 0,
                    "clip": 0,
                    "mode": "replace",
                    "confirm": True,
                    "notes": [{"pitch": 72, "start_beats": 0, "duration_beats": 1}],
                },
            )
        self.assertEqual([n["pitch"] for n in self.midi_clip._notes], [69])

    def test_validates_notes_upfront(self):
        for bad_notes, pattern in (
            ([], "non-empty list"),
            ([{"pitch": "C3", "start_beats": 4.0, "duration_beats": 1.0}], "at or after the end"),
            ([{"pitch": "C3", "start_beats": 0.0, "duration_beats": 0.0}], "duration_beats"),
            (
                [{"pitch": "C3", "start_beats": 0.0, "duration_beats": 1.0, "velocity": 0}],
                "velocity",
            ),
        ):
            with self.subTest(pattern=pattern), self.assertRaisesRegex(InvalidValue, pattern):
                live_ops.handle(
                    self.song,
                    "ableton.write_clip_notes",
                    {"track": 0, "clip": 0, "notes": bad_notes},
                )


class CreateMidiClipTests(MidiTestCase):
    def test_creates_named_clip_with_notes_and_reports_index_shift(self):
        res = live_ops.handle(
            self.song,
            "ableton.create_midi_clip",
            {
                "track": 0,
                "start_beats": 8.0,
                "length_beats": 4.0,
                "name": "Chorus",
                "notes": [{"pitch": "C3", "start_beats": 0.0, "duration_beats": 1.0}],
            },
        )
        self.assertEqual(res["clip"]["name"], "Chorus")
        self.assertTrue(res["clip"]["is_midi"])
        self.assertEqual(res["notes_written"], 1)
        self.assertEqual(len(self.midi_track.arrangement_clips), 2)

        # Insert before existing clips so index shift note appears
        earlier = live_ops.handle(
            self.song,
            "ableton.create_midi_clip",
            {"track": 0, "start_beats": 4.0, "length_beats": 2.0, "name": "Fill"},
        )
        self.assertIn("moved down by one", earlier["note"])

    def test_rejects_audio_track_missing_method_and_rolls_back_on_setup_failure(self):
        with self.assertRaisesRegex(InvalidValue, "not a MIDI track"):
            live_ops.handle(
                self.song,
                "ableton.create_midi_clip",
                {"track": 1, "start_beats": 4.0, "length_beats": 4.0},
            )

        # Missing Live 12 create_midi_clip method
        old_track = SimpleNamespace(name="Old", has_midi_input=True, arrangement_clips=())
        song_old = Song()
        song_old.tracks = [old_track]
        with self.assertRaises(NotSupported):
            live_ops.handle(
                song_old,
                "ableton.create_midi_clip",
                {"track": 0, "start_beats": 0.0, "length_beats": 4.0},
            )

        # Fail-closed delete_clip if naming fails
        orig_create = self.midi_track.create_midi_clip

        def create_failing_rename(start, length):
            orig_create(start, length)
            self.midi_track.arrangement_clips[-1].fail_rename = True

        self.midi_track.create_midi_clip = create_failing_rename
        before_count = len(self.midi_track.arrangement_clips)
        with self.assertRaisesRegex(LiveOpsError, "removed again"):
            live_ops.handle(
                self.song,
                "ableton.create_midi_clip",
                {"track": 0, "start_beats": 12.0, "length_beats": 4.0, "name": "Bad"},
            )
        self.assertEqual(len(self.midi_track.arrangement_clips), before_count)
        self.assertEqual(len(self.midi_track.deleted), 1)

    def test_rejects_overlap_before_calling_live_and_leaves_clips_untouched(self):
        # A Live that would silently replace or append on overlap must never be reached.
        calls = []

        def permissive_create(start, length):
            calls.append((start, length))
            self.midi_track.arrangement_clips.append(MidiClip("", start, start + length))

        self.midi_track.create_midi_clip = permissive_create
        existing = list(self.midi_track.arrangement_clips)  # one clip, 0..4
        for start, length in ((0.0, 4.0), (2.0, 4.0), (1.0, 1.0), (0.0, 8.0)):
            with self.subTest(start=start, length=length):
                with self.assertRaisesRegex(InvalidValue, "already has clip 'Riff'.*overlaps"):
                    live_ops.handle(
                        self.song,
                        "ableton.create_midi_clip",
                        {"track": 0, "start_beats": start, "length_beats": length},
                    )
                self.assertEqual(calls, [])
                self.assertEqual(self.midi_track.arrangement_clips, existing)

    def test_adjacent_clips_are_not_overlaps(self):
        after = live_ops.handle(
            self.song,
            "ableton.create_midi_clip",
            {"track": 0, "start_beats": 4.0, "length_beats": 4.0, "name": "Next"},
        )
        self.assertEqual(after["clip"]["name"], "Next")
        before = live_ops.handle(
            self.song,
            "ableton.create_midi_clip",
            {"track": 0, "start_beats": 8.0, "length_beats": 2.0, "name": "After"},
        )
        self.assertEqual(before["clip"]["name"], "After")
        self.assertEqual(len(self.midi_track.arrangement_clips), 3)

    def test_batch_checks_midi_params_upfront_before_mutating(self):
        with self.assertRaisesRegex(InvalidValue, "operation 1.*length_beats"):
            live_ops.handle(
                self.song,
                "ableton.batch",
                {
                    "operations": [
                        {"method": "ableton.set_mixer", "params": {"track": 0, "mute": True}},
                        {
                            "method": "ableton.create_midi_clip",
                            "params": {"track": 0, "start_beats": 4.0, "length_beats": 0.0},
                        },
                    ]
                },
            )
        self.assertFalse(self.midi_track.mute)

        with self.assertRaises(NeedsConfirmation):
            live_ops.handle(
                self.song,
                "ableton.batch",
                {
                    "operations": [
                        {"method": "ableton.set_mixer", "params": {"track": 0, "mute": True}},
                        {
                            "method": "ableton.write_clip_notes",
                            "params": {
                                "track": 0,
                                "clip": 0,
                                "mode": "replace",
                                "notes": [{"pitch": 60, "start_beats": 0, "duration_beats": 1}],
                            },
                        },
                    ]
                },
            )
        self.assertFalse(self.midi_track.mute)


if __name__ == "__main__":
    unittest.main()
