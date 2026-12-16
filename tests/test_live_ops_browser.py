"""browse_library and load_browser_item (RFC 0005, issue #51), against LOM-shaped fakes.

The fakes follow the shapes the code assumes of Live's browser:
``Application.browser`` with root items, and ``BrowserItem`` with ``name``,
``uri``, ``is_folder``, ``is_device``, ``is_loadable`` and ``children``;
``Browser.load_item(item)`` loads onto ``song.view.selected_track``. Every one
of those is a guess that has not been run in Live. Not validated in Live.
"""

import unittest
from types import SimpleNamespace

import _bootstrap  # noqa: F401
from test_live_ops import Song

from remote_scripts.Abletonian import live_ops
from remote_scripts.Abletonian.live_ops import (
    InvalidValue,
    LiveOpsError,
    NeedsConfirmation,
    NotFound,
    NotSupported,
)


class Item:
    def __init__(self, name, children=None, loadable=None, device=False, uri=None):
        self.name = name
        self.children = tuple(children) if children is not None else ()
        self.is_folder = children is not None
        self.is_loadable = (children is None) if loadable is None else loadable
        self.is_device = device
        self.uri = uri if uri is not None else f"query:Fake#{name.replace(' ', '_')}"
        self.reads = 0


def folder(name, *children):
    return Item(name, children=children, loadable=False)


class Browser:
    def __init__(self):
        self.instruments = folder(
            "Instruments",
            folder("Operator", Item("Operator", device=True), Item("Bright Pluck")),
            Item("Analog", device=True),
        )
        self.sounds = folder(
            "Sounds",
            folder("Brass", Item("Brass Section"), Item("Solo Trumpet")),
            folder("Pads", Item("Warm Pad")),
        )
        self.drums = folder("Drums", Item("808 Core Kit"), Item("Kit A/B"))
        self.audio_effects = folder("Audio Effects", Item("Reverb", device=True))
        self.midi_effects = folder("MIDI Effects", Item("Arpeggiator", device=True))
        self.user_library = folder("User Library", folder("Presets", Item("My Lead")))
        self.user_folders = [folder("Sample Packs", Item("Kick Loop"))]
        self.loaded = []
        self.song = None
        self.fail_load = False

    def load_item(self, item):
        if self.fail_load:
            raise RuntimeError("Live refused to load")
        self.loaded.append((item.name, self.song.view.selected_track.name))


class View:
    def __init__(self, selected):
        self._selected = selected
        self.writes = []
        self.fail_on = None

    @property
    def selected_track(self):
        return self._selected

    @selected_track.setter
    def selected_track(self, track):
        if self.fail_on is not None and track is self.fail_on:
            raise RuntimeError("selection refused")
        self.writes.append(track.name)
        self._selected = track


class Kit:
    """A song, a browser and a replaceable application, wired into live_ops."""

    def __init__(self):
        self.song = Song()
        self.browser = Browser()
        self.browser.song = self.song
        self.song.view = View(self.song.tracks[2])
        self.application = SimpleNamespace(browser=self.browser)

    def call(self, method, **params):
        return live_ops.handle(self.song, method, params)


class BrowserTestCase(unittest.TestCase):
    def setUp(self):
        self.kit = Kit()
        self.addCleanup(setattr, live_ops, "_application_provider", None)
        self.addCleanup(setattr, live_ops, "_browse_clock", None)
        live_ops._application_provider = lambda: self.kit.application

    def browse(self, **params):
        return self.kit.call("ableton.browse_library", **params)

    def load(self, **params):
        return self.kit.call("ableton.load_browser_item", **params)


class BrowseTests(BrowserTestCase):
    def test_lists_the_roots_without_a_path(self):
        result = self.browse()

        keys = [item["path"] for item in result["items"]]
        self.assertEqual(
            keys,
            [
                "instruments",
                "sounds",
                "drums",
                "audio_effects",
                "midi_effects",
                "user_library",
                "user_folders",
            ],
        )
        self.assertFalse(result["truncated"])
        self.assertTrue(all(item["is_folder"] for item in result["items"]))

    def test_lists_a_path_with_item_details(self):
        result = self.browse(path="instruments/Operator")

        self.assertEqual(result["path"], "instruments/Operator")
        self.assertEqual([i["name"] for i in result["items"]], ["Operator", "Bright Pluck"])
        operator = result["items"][0]
        self.assertEqual(
            operator,
            {
                "name": "Operator",
                "path": "instruments/Operator/Operator",
                "is_folder": False,
                "is_loadable": True,
                "is_device": True,
                "uri": "query:Fake#Operator",
            },
        )

    def test_root_matches_in_any_case_and_by_display_name(self):
        for path in ("DRUMS", "Drums", "audio_effects", "Audio Effects", "audio-effects"):
            with self.subTest(path=path):
                result = self.browse(path=path)
                self.assertGreaterEqual(len(result["items"]), 1)
        self.assertEqual(
            [i["name"] for i in self.browse(path="Audio Effects")["items"]], ["Reverb"]
        )

    def test_later_segments_match_exactly_then_ignoring_case(self):
        self.assertEqual(
            [i["name"] for i in self.browse(path="sounds/brass")["items"]],
            ["Brass Section", "Solo Trumpet"],
        )
        self.kit.browser.sounds.children = (
            folder("brass", Item("lower")),
            folder("Brass", Item("Upper")),
        )
        self.assertEqual([i["name"] for i in self.browse(path="sounds/Brass")["items"]], ["Upper"])
        self.assertEqual([i["name"] for i in self.browse(path="sounds/BRASS")["items"]], ["lower"])

    def test_user_folders_are_a_root_of_their_own(self):
        result = self.browse(path="user_folders/Sample Packs")
        self.assertEqual([i["name"] for i in result["items"]], ["Kick Loop"])
        self.assertEqual(result["items"][0]["path"], "user_folders/Sample Packs/Kick Loop")

    def test_a_slash_inside_a_name_is_escaped_in_paths(self):
        item = self.browse(path="drums")["items"][1]
        self.assertEqual(item["name"], "Kit A/B")
        self.assertEqual(item["path"], "drums/Kit A\\/B")
        # And the printed path walks back to the same item.
        self.assertEqual(self.browse(path=item["path"])["item"]["name"], "Kit A/B")

    def test_a_leaf_has_no_children(self):
        result = self.browse(path="drums/808 Core Kit")
        self.assertEqual(result["items"], [])
        self.assertIn("no children", result["note"])

    def test_listing_respects_limit(self):
        result = self.browse(path="sounds/Brass", limit=1)
        self.assertEqual(len(result["items"]), 1)
        self.assertTrue(result["truncated"])
        self.assertEqual(result["total_count"], 2)
        self.assertIn("limit", result["note"])

    def test_not_found_lists_the_choices(self):
        with self.assertRaisesRegex(
            NotFound, "no item 'Strings' in 'sounds'. Choices: Brass, Pads"
        ):
            self.browse(path="sounds/Strings")
        with self.assertRaisesRegex(NotFound, "no browser root 'banana'. Roots: instruments"):
            self.browse(path="banana")

    def test_bad_arguments(self):
        for params in (
            {"limit": 0},
            {"limit": 201},
            {"limit": True},
            {"limit": "5"},
            {"query": ""},
            {"query": 3},
            {"path": "  "},
        ):
            with self.subTest(params=params), self.assertRaises(InvalidValue):
                self.browse(**params)

    def test_no_browser_is_reported(self):
        self.kit.application = SimpleNamespace()
        with self.assertRaises(NotSupported):
            self.browse()

    def test_without_a_provider_outside_live_it_says_so(self):
        live_ops._application_provider = None
        with self.assertRaisesRegex(NotSupported, "application object is not available"):
            self.browse()


class SearchTests(BrowserTestCase):
    def test_searches_every_root_by_name_ignoring_case(self):
        result = self.browse(query="PAD")

        self.assertEqual(
            [i["path"] for i in result["items"]], ["sounds/Pads", "sounds/Pads/Warm Pad"]
        )
        self.assertFalse(result["truncated"])
        self.assertEqual(result["query"], "PAD")

    def test_roots_themselves_are_not_matches(self):
        # "Drums" matches the root's display name, but only its children count.
        self.assertEqual(self.browse(query="drums")["items"], [])
        self.assertEqual(self.browse(path="drums", query="drums")["items"], [])

    def test_searches_only_under_a_path(self):
        result = self.browse(path="sounds/Brass", query="trum")
        self.assertEqual([i["name"] for i in result["items"]], ["Solo Trumpet"])
        wide = self.browse(path="instruments", query="op")
        self.assertEqual(
            [i["path"] for i in wide["items"]],
            ["instruments/Operator", "instruments/Operator/Operator"],
        )

    def test_search_walks_children_even_when_is_folder_is_false(self):
        preset = Item("Auto Filter Preset.adv")
        device = Item("Auto Filter", children=[preset], loadable=True, device=True)
        device.is_folder = False
        root = Item("Audio Effects", children=[device], loadable=False)
        root.is_folder = False
        self.kit.browser.audio_effects = root

        result = self.browse(path="audio_effects", query="Preset")
        self.assertEqual(
            [i["path"] for i in result["items"]],
            ["audio_effects/Auto Filter/Auto Filter Preset.adv"],
        )

    def test_search_results_are_shallowest_first(self):
        paths = [i["path"] for i in self.browse(query="o")["items"]]
        self.assertEqual(paths, sorted(paths, key=lambda p: len(live_ops._split_path(p))))

    def test_stops_at_the_limit_and_says_so(self):
        result = self.browse(query="o", limit=2)
        self.assertEqual(len(result["items"]), 2)
        self.assertTrue(result["truncated"])
        self.assertIn("narrower path", result["note"])

    def test_a_search_that_ends_cleanly_is_not_truncated(self):
        result = self.browse(query="Trumpet")
        self.assertFalse(result["truncated"])
        self.assertNotIn("note", result)
        self.assertEqual(result["count"], 1)

    def test_the_visit_cap_stops_a_search(self):
        original = live_ops.BROWSE_MAX_VISITS
        self.addCleanup(setattr, live_ops, "BROWSE_MAX_VISITS", original)
        live_ops.BROWSE_MAX_VISITS = 5

        result = self.browse(query="zzz-nothing")

        self.assertTrue(result["truncated"])
        self.assertEqual(result["visited"], 5)
        self.assertIn("5 items", result["note"])
        self.assertIn("path", result["note"])

    def test_the_time_cap_stops_a_search(self):
        ticks = iter([0.0, 0.5, 1.0, 2.5, 3.0, 4.0, 5.0, 6.0, 7.0, 8.0])
        live_ops._browse_clock = lambda: next(ticks)

        result = self.browse(query="zzz-nothing")

        self.assertTrue(result["truncated"])
        self.assertIn("2 seconds", result["note"])
        self.assertLess(result["visited"], 7)

    def test_a_huge_tree_is_cut_short_not_walked(self):
        # A folder whose children are made on demand and never run out.
        counter = {"made": 0}

        class Endless:
            name = "Endless"
            is_folder = True
            is_loadable = False
            is_device = False
            uri = None

            @property
            def children(self):
                counter["made"] += 1
                return (Endless(), Endless())

        self.kit.browser.packs = Endless()
        result = self.browse(path="packs", query="zzz-nothing")
        self.assertTrue(result["truncated"])
        self.assertEqual(result["visited"], live_ops.BROWSE_MAX_VISITS)

    def test_browse_never_touches_the_selection_or_the_set(self):
        view = self.kit.song.view
        before = view.selected_track

        self.browse()
        self.browse(path="sounds/Brass")
        self.browse(query="pad")

        self.assertEqual(view.writes, [])
        self.assertIs(view.selected_track, before)
        self.assertEqual(self.kit.browser.loaded, [])
        self.assertEqual(self.kit.song.undo_steps, [])


class LoadTests(BrowserTestCase):
    def test_loads_onto_an_empty_track_without_confirm(self):
        def load_item(item):
            self.kit.browser.loaded.append(item.name)
            track = self.kit.song.view.selected_track
            track.devices.append(
                SimpleNamespace(name=item.name, class_name="Operator", can_have_chains=False)
            )

        self.kit.browser.load_item = load_item

        result = self.load(track="Kick", item="instruments/Operator/Bright Pluck")

        self.assertEqual(result["track"], {"kind": "track", "index": 0, "name": "Kick"})
        self.assertEqual(
            result["item"], {"name": "Bright Pluck", "path": "instruments/Operator/Bright Pluck"}
        )
        self.assertEqual(result["devices_before"], [])
        self.assertEqual(
            result["devices_after"],
            [{"index": 0, "name": "Bright Pluck", "class_name": "Operator"}],
        )
        self.assertIn("list_devices", result["note"])
        self.assertNotIn("warning", result)
        self.assertEqual(self.kit.browser.loaded, ["Bright Pluck"])

    def test_loads_onto_the_selected_track_then_restores_the_selection(self):
        view = self.kit.song.view
        original = view.selected_track
        self.assertEqual(original.name, "Vox")

        self.load(track="Kick", item="sounds/Pads/Warm Pad")

        self.assertEqual(self.kit.browser.loaded, [("Warm Pad", "Kick")])
        self.assertIs(view.selected_track, original)
        self.assertEqual(view.writes, ["Kick", "Vox"])

    def test_the_load_is_one_undo_step(self):
        self.load(track="Kick", item="sounds/Pads/Warm Pad")
        self.assertEqual(self.kit.song.undo_steps, ["begin", "end"])

    def test_nothing_visible_changed_gives_a_warning(self):
        result = self.load(track="Kick", item="sounds/Pads/Warm Pad")
        self.assertIn("No visible change", result["warning"])

    def test_a_folder_is_refused_and_its_children_are_listed(self):
        with self.assertRaisesRegex(InvalidValue, "holds: Brass Section, Solo Trumpet"):
            self.load(track="Kick", item="sounds/Brass")
        self.assertEqual(self.kit.browser.loaded, [])
        self.assertEqual(self.kit.song.view.writes, [])

    def test_a_root_and_a_non_loadable_leaf_are_refused(self):
        self.kit.browser.drums.children += (Item("Locked", loadable=False),)
        with self.assertRaisesRegex(InvalidValue, "browser root"):
            self.load(track="Kick", item="sounds")
        with self.assertRaisesRegex(InvalidValue, "cannot be loaded onto a track"):
            self.load(track="Kick", item="drums/Locked")

    def test_an_unknown_item_lists_the_choices(self):
        with self.assertRaisesRegex(NotFound, "Choices: Brass, Pads"):
            self.load(track="Kick", item="sounds/Strings/Violin")
        with self.assertRaisesRegex(NotFound, "no track named"):
            self.load(track="Nope", item="sounds/Pads/Warm Pad")

    def test_replacing_an_instrument_needs_confirm_and_names_the_devices(self):
        self.kit.song.tracks[0].devices = [
            SimpleNamespace(name="Analog", class_name="UltraAnalog"),
            SimpleNamespace(name="Utility", class_name="StereoGain"),
        ]

        with self.assertRaises(NeedsConfirmation) as raised:
            self.load(track="Kick", item="sounds/Pads/Warm Pad")

        message = str(raised.exception)
        self.assertIn("'Kick'", message)
        self.assertIn("Analog, Utility", message)
        self.assertIn("replaces", message)
        self.assertEqual(self.kit.browser.loaded, [])
        self.assertEqual(self.kit.song.view.writes, [])
        self.assertEqual(self.kit.song.undo_steps, ["begin", "end"])

        result = self.load(track="Kick", item="sounds/Pads/Warm Pad", confirm=True)
        self.assertEqual([d["name"] for d in result["devices_before"]], ["Analog", "Utility"])
        self.assertEqual(self.kit.browser.loaded, [("Warm Pad", "Kick")])

    def test_effects_never_need_confirm(self):
        self.kit.song.tracks[0].devices = [SimpleNamespace(name="Analog", class_name="x")]
        self.load(track="Kick", item="audio_effects/Reverb")
        self.load(track="Kick", item="Midi Effects/Arpeggiator")
        self.assertEqual(len(self.kit.browser.loaded), 2)

    def test_non_device_items_outside_device_roots_need_confirm_on_an_empty_track(self):
        self.kit.browser.samples = folder("Samples", folder("Loops", Item("Break Loop")))
        self.kit.browser.clips = folder("Clips", Item("Intro Clip"))
        self.assertEqual(self.kit.song.tracks[0].devices, [])

        for path, name in (
            ("user_folders/Sample Packs/Kick Loop", "Kick Loop"),
            ("samples/Loops/Break Loop", "Break Loop"),
            ("clips/Intro Clip", "Intro Clip"),
        ):
            with self.subTest(path=path):
                self.kit.browser.loaded.clear()
                self.kit.song.view.writes.clear()
                with self.assertRaises(NeedsConfirmation) as raised:
                    self.load(track="Kick", item=path, confirm=False)

                message = str(raised.exception)
                self.assertIn("not marked as a device", message)
                self.assertIn("'Kick'", message)
                self.assertEqual(self.kit.browser.loaded, [])
                self.assertEqual(self.kit.song.view.writes, [])

                self.load(track="Kick", item=path, confirm=True)
                self.assertEqual(self.kit.browser.loaded, [(name, "Kick")])

    def test_a_device_item_outside_device_roots_needs_no_confirm_on_an_empty_track(self):
        self.kit.browser.user_library.children += (Item("Saved Device", device=True),)
        self.assertEqual(self.kit.song.tracks[0].devices, [])

        self.load(track="Kick", item="user_library/Saved Device")

        self.assertEqual(self.kit.browser.loaded, [("Saved Device", "Kick")])

    def test_confirm_must_be_a_real_boolean(self):
        self.kit.song.tracks[0].devices = [SimpleNamespace(name="Analog", class_name="x")]
        for value in ("true", 1, "yes"):
            with self.subTest(value=value), self.assertRaises(InvalidValue):
                self.load(track="Kick", item="sounds/Pads/Warm Pad", confirm=value)
        self.assertEqual(self.kit.browser.loaded, [])

    def test_selection_is_restored_even_when_load_item_raises(self):
        view = self.kit.song.view
        original = view.selected_track
        self.kit.browser.fail_load = True

        with self.assertRaisesRegex(LiveOpsError, "could not load .* Live refused to load"):
            self.load(track="Kick", item="sounds/Pads/Warm Pad")

        self.assertIs(view.selected_track, original)
        self.assertEqual(view.writes, ["Kick", "Vox"])
        self.assertEqual(self.kit.song.undo_steps, ["begin", "end"])

    def test_a_failed_restore_is_reported(self):
        view = self.kit.song.view
        vox = view.selected_track
        view.fail_on = vox  # putting Vox back will fail

        result = self.load(track="Kick", item="sounds/Pads/Warm Pad")
        self.assertIn("earlier track selection", result["warning_selection"])

        view._selected = vox
        self.kit.browser.fail_load = True
        with self.assertRaisesRegex(LiveOpsError, "Live refused to load. Putting the earlier"):
            self.load(track="Kick", item="sounds/Pads/Warm Pad")

    def test_nothing_is_loaded_if_the_selection_did_not_take(self):
        view = self.kit.song.view

        class Stuck(View):
            @View.selected_track.setter
            def selected_track(self, track):
                self.writes.append(track.name)

        stuck = Stuck(view.selected_track)
        self.kit.song.view = stuck

        with self.assertRaisesRegex(LiveOpsError, "did not select track 'Kick'"):
            self.load(track="Kick", item="sounds/Pads/Warm Pad")
        self.assertEqual(self.kit.browser.loaded, [])

    def test_identity_is_compared_by_live_pointer_when_there_is_one(self):
        kick = self.kit.song.tracks[0]
        kick._live_ptr = 1
        other = SimpleNamespace(name="Kick", _live_ptr=2)
        self.assertFalse(live_ops._is_selected(SimpleNamespace(selected_track=other), kick))
        same = SimpleNamespace(name="Kick", _live_ptr=1)
        self.assertTrue(live_ops._is_selected(SimpleNamespace(selected_track=same), kick))

    def test_load_is_not_batchable(self):
        self.assertNotIn("ableton.load_browser_item", live_ops.BATCHABLE_METHODS)
        with self.assertRaisesRegex(LiveOpsError, "unsupported method"):
            self.kit.call(
                "ableton.batch",
                operations=[
                    {
                        "method": "ableton.load_browser_item",
                        "params": {"track": "Kick", "item": "sounds/Pads/Warm Pad"},
                    }
                ],
            )

    def test_a_missing_song_view_is_reported(self):
        del self.kit.song.view
        with self.assertRaisesRegex(NotSupported, "song view"):
            self.load(track="Kick", item="sounds/Pads/Warm Pad")

    def test_insert_device_hint_points_at_the_browser(self):
        with self.assertRaises(NotFound) as raised:
            self.kit.call("ableton.insert_device", track="Kick", device_name="Serum")
        self.assertIn("load_browser_item", raised.exception.hint)
        self.assertNotIn("cannot be inserted yet", raised.exception.hint)



class DrumRackKit:
    """A Drum Rack LOM shape: ``drum_pads`` with ``note``/``name``/``chains``, and a view."""

    def __init__(self, name="Kit", pads=((36, "Kick", 0), (37, "Snare", 1), (38, "Hat", 0))):
        self.name = name
        self.class_name = "DrumGroupDevice"
        self.can_have_chains = True
        self.drum_pads = tuple(
            SimpleNamespace(
                note=note,
                name=pad_name,
                chains=[SimpleNamespace(name=f"{pad_name} chain {i}") for i in range(chains)],
            )
            for note, pad_name, chains in pads
        )
        self.pad_writes = []

        outer = self

        class RackView:
            def __init__(self):
                self._pad = None

            @property
            def selected_drum_pad(self):
                return self._pad

            @selected_drum_pad.setter
            def selected_drum_pad(self, pad):
                outer.pad_writes.append(pad.note)
                if not outer.ignore_pad_writes:
                    self._pad = pad

        self.ignore_pad_writes = False
        self.view = RackView()

    def pad(self, note):
        return next(p for p in self.drum_pads if p.note == note)


class TrackView:
    def __init__(self, selected=None):
        self.selected_device = selected
        self.writes = []

    def __setattr__(self, key, value):
        if key == "selected_device" and hasattr(self, "writes"):
            self.writes.append(value.name)
        object.__setattr__(self, key, value)


class StuckTrackView:
    """A track view that ignores writes to selected_device."""

    def __init__(self, selected):
        self.selected_device = selected

    def __setattr__(self, key, value):
        if key != "selected_device" or not hasattr(self, "selected_device"):
            object.__setattr__(self, key, value)


class UnreadableTrackView:
    @property
    def selected_device(self):
        raise RuntimeError("cannot read")

    @selected_device.setter
    def selected_device(self, device):
        pass


class DrumPadLoadTests(BrowserTestCase):
    def setUp(self):
        super().setUp()
        self.rack = DrumRackKit()
        self.other = SimpleNamespace(name="Utility", class_name="StereoGain")
        self.track = self.kit.song.tracks[0]
        self.track.devices = [self.other, self.rack]
        self.track.view = TrackView(self.other)
        self.loaded_pads = []

        def load_item(item):
            pad = self.rack.view.selected_drum_pad
            self.loaded_pads.append((item.name, pad.note if pad else None))
            if pad is not None:
                pad.chains.append(SimpleNamespace(name=item.name))

        self.kit.browser.load_item = load_item

    def load_pad(self, pad="C1", **params):
        params.setdefault("track", "Kick")
        params.setdefault("item", "drums/808 Core Kit")
        return self.load(drum_pad=pad, **params)

    def test_loads_onto_an_empty_pad_without_confirm(self):
        result = self.load_pad(pad=38)

        self.assertEqual(self.loaded_pads, [("808 Core Kit", 38)])
        self.assertEqual(
            result["drum_pad"],
            {
                "device": "Kit",
                "note": 38,
                "pitch_name": "D1",
                "name": "Hat",
                "chains_before": 0,
                "chains_after": 1,
            },
        )
        self.assertNotIn("warning", result)
        self.assertEqual(self.kit.song.undo_steps, ["begin", "end"])

    def test_pad_by_note_name(self):
        self.rack.drum_pads[0].note = 24  # C0 in Live naming
        result = self.load_pad(pad="C0")
        self.assertEqual(result["drum_pad"]["note"], 24)
        self.assertEqual(self.loaded_pads[0][1], 24)

    def test_track_guard_does_not_apply_to_a_sample_or_device_root(self):
        self.kit.browser.samples = folder("Samples", Item("Snare Hit"))
        # the track has devices, but the sample goes onto a pad
        self.load_pad(pad=38, item="samples/Snare Hit")
        self.assertEqual(self.loaded_pads, [("Snare Hit", 38)])
        self.load_pad(pad=36, item="drums/808 Core Kit")
        self.assertEqual(len(self.loaded_pads), 2)

    def test_clip_guard_still_applies_to_other_roots_with_a_pad(self):
        self.kit.browser.clips = folder("Clips", Item("Loop Clip"))
        self.kit.browser.packs = folder("Packs", Item("Pack Item"))
        for path in (
            "user_folders/Sample Packs/Kick Loop",
            "user_library/Presets/My Lead",
            "clips/Loop Clip",
            "packs/Pack Item",
        ):
            with self.subTest(path=path), self.assertRaises(NeedsConfirmation):
                self.load_pad(pad=38, item=path)
        self.assertEqual(self.loaded_pads, [])
        self.load_pad(pad=38, item="user_folders/Sample Packs/Kick Loop", confirm=True)
        self.assertEqual(self.loaded_pads, [("Kick Loop", 38)])

    def test_unreadable_chains_are_treated_as_occupied(self):
        class Broken:
            note = 38
            name = "Hat"

            @property
            def chains(self):
                raise RuntimeError("no chains")

        self.rack.drum_pads = (*self.rack.drum_pads[:2], Broken())
        with self.assertRaises(NeedsConfirmation) as raised:
            self.load_pad(pad=38)
        self.assertIn("treated as occupied", str(raised.exception))
        self.assertEqual(self.loaded_pads, [])
        self.assertEqual(self.rack.pad_writes, [])

    def test_missing_chains_attribute_is_treated_as_occupied(self):
        self.rack.drum_pads = (SimpleNamespace(note=38, name="Hat"),)
        with self.assertRaises(NeedsConfirmation):
            self.load_pad(pad=38)

    def test_unreadable_chains_with_confirm_load_and_warn(self):
        class Broken:
            note = 38
            name = "Hat"

            @property
            def chains(self):
                raise RuntimeError("no chains")

        self.rack.drum_pads = (Broken(),)
        self.kit.browser.load_item = lambda item: self.loaded_pads.append(item.name)
        result = self.load_pad(pad=38, confirm=True)
        self.assertEqual(self.loaded_pads, ["808 Core Kit"])
        self.assertIsNone(result["drum_pad"]["chains_before"])
        self.assertIn("would not report", result["warning"])

    def test_rack_not_selected_stops_before_loading_and_restores(self):
        self.track.view = StuckTrackView(self.other)
        with self.assertRaisesRegex(LiveOpsError, "did not make Drum Rack 'Kit' the selected"):
            self.load_pad(pad=38)
        self.assertEqual(self.loaded_pads, [])
        self.assertEqual(self.rack.pad_writes, [])
        self.assertEqual(self.kit.song.view.selected_track.name, "Vox")

    def test_unreadable_selected_device_stops_before_loading(self):
        self.track.view = UnreadableTrackView()
        with self.assertRaisesRegex(LiveOpsError, "would not say which device"):
            self.load_pad(pad=38)
        self.assertEqual(self.loaded_pads, [])

    def test_selection_is_not_rewritten_when_unchanged(self):
        self.track.view = TrackView(self.rack)
        self.rack.view._pad = self.rack.pad(38)
        result = self.load_pad(pad=38)
        self.assertNotIn("warning_selection", result)
        self.assertEqual(self.rack.pad_writes, [38])

    def test_occupied_pad_is_refused_then_confirmed(self):
        with self.assertRaises(NeedsConfirmation) as raised:
            self.load_pad(pad=37)

        message = str(raised.exception)
        self.assertIn("pad 37", message)
        self.assertIn("C#1", message)
        self.assertIn("'Snare'", message)
        self.assertIn("Snare chain 0", message)
        self.assertIn("Nothing was changed", message)
        self.assertEqual(self.loaded_pads, [])
        self.assertEqual(self.kit.song.view.writes, [])
        self.assertEqual(self.rack.pad_writes, [])

        result = self.load_pad(pad=37, confirm=True)
        self.assertEqual(self.loaded_pads, [("808 Core Kit", 37)])
        self.assertEqual(result["drum_pad"]["chains_before"], 1)
        self.assertEqual(result["drum_pad"]["chains_after"], 2)

    def test_unchanged_chain_count_gives_a_warning(self):
        self.kit.browser.load_item = lambda item: None
        result = self.load_pad(pad=38)
        self.assertIn("chain count did not change", result["warning"])

    def test_selection_is_restored_on_success(self):
        self.rack.view._pad = self.rack.pad(36)
        view = self.kit.song.view
        original = view.selected_track

        result = self.load_pad(pad=38)

        self.assertNotIn("warning_selection", result)
        self.assertIs(view.selected_track, original)
        self.assertIs(self.rack.view.selected_drum_pad, self.rack.pad(36))
        self.assertIs(self.track.view.selected_device, self.other)
        self.assertEqual(self.track.view.writes, ["Kit", "Utility"])
        self.assertEqual(self.rack.pad_writes, [38, 36])

    def test_device_selection_is_restored_when_the_rack_was_selected_before(self):
        # Live 12.4.17 (2026-12-16): after a pad load Live selects the new chain's
        # device, so a rack that was selected before must be selected again.
        self.track.view = TrackView(self.rack)
        chain_device = SimpleNamespace(name="Simpler", class_name="OriginalSimpler")
        original_load = self.kit.browser.load_item

        def load_item(item):
            original_load(item)
            self.track.view.selected_device = chain_device

        self.kit.browser.load_item = load_item

        result = self.load_pad(pad=38)

        self.assertNotIn("warning_selection", result)
        self.assertIs(self.track.view.selected_device, self.rack)

    def test_selection_is_restored_when_the_load_fails(self):
        self.rack.view._pad = self.rack.pad(36)
        view = self.kit.song.view
        original = view.selected_track

        def refuse(item):
            raise RuntimeError("Live refused to load")

        self.kit.browser.load_item = refuse

        with self.assertRaisesRegex(LiveOpsError, "could not load .* Live refused to load"):
            self.load_pad(pad=38)

        self.assertIs(view.selected_track, original)
        self.assertIs(self.rack.view.selected_drum_pad, self.rack.pad(36))
        self.assertIs(self.track.view.selected_device, self.other)

    def test_a_pad_that_did_not_get_selected_stops_before_loading(self):
        self.rack.ignore_pad_writes = True
        with self.assertRaisesRegex(LiveOpsError, "did not select pad 38"):
            self.load_pad(pad=38)
        self.assertEqual(self.loaded_pads, [])
        self.assertEqual(self.kit.song.view.selected_track.name, "Vox")

    def test_a_failed_restore_is_reported(self):
        view = self.kit.song.view
        view.fail_on = view.selected_track
        result = self.load_pad(pad=38)
        self.assertIn("earlier track selection", result["warning_selection"])

    def test_no_drum_rack_is_an_error(self):
        self.track.devices = [self.other]
        with self.assertRaisesRegex(NotFound, "has no Drum Rack"):
            self.load_pad(pad=38)
        self.assertEqual(self.kit.song.view.writes, [])

    def test_several_drum_racks_list_the_choices_and_device_picks_one(self):
        second = DrumRackKit("Layered Kit", pads=((38, "Clap", 0),))
        self.track.devices = [self.other, self.rack, second]
        with self.assertRaisesRegex(InvalidValue, "several Drum Racks .*1: Kit, 2: Layered Kit"):
            self.load_pad(pad=38)
        self.assertEqual(self.loaded_pads, [])

        def load_item(item):
            pad = second.view.selected_drum_pad
            self.loaded_pads.append((item.name, pad.name))

        self.kit.browser.load_item = load_item
        result = self.load_pad(pad=38, device="Layered Kit")
        self.assertEqual(self.loaded_pads, [("808 Core Kit", "Clap")])
        self.assertEqual(result["drum_pad"]["device"], "Layered Kit")
        self.load_pad(pad=38, device=2)
        self.assertEqual(len(self.loaded_pads), 2)

    def test_device_must_be_a_drum_rack(self):
        with self.assertRaisesRegex(InvalidValue, "not a Drum Rack"):
            self.load_pad(pad=38, device="Utility")
        with self.assertRaises(NotFound):
            self.load_pad(pad=38, device="Nope")
        self.assertEqual(self.loaded_pads, [])

    def test_device_without_drum_pad_is_refused(self):
        with self.assertRaisesRegex(InvalidValue, "only used together with drum_pad"):
            self.load(track="Kick", item="drums/808 Core Kit", device="Kit")

    def test_bad_notes_are_refused(self):
        for bad in (True, "H9", "", 128, -1, 2.5, [36]):
            with self.subTest(bad=bad), self.assertRaises(InvalidValue):
                self.load_pad(pad=bad)
        self.assertEqual(self.loaded_pads, [])
        self.assertEqual(self.kit.song.view.writes, [])

    def test_pad_not_found_names_the_range(self):
        with self.assertRaisesRegex(NotFound, "no pad for note 60 .*3 pads from note 36 to 38"):
            self.load_pad(pad=60)

    def test_without_drum_pad_the_old_guards_still_apply(self):
        with self.assertRaises(NeedsConfirmation):
            self.load(track="Kick", item="sounds/Pads/Warm Pad")
        self.assertEqual(self.loaded_pads, [])


if __name__ == "__main__":
    unittest.main()
