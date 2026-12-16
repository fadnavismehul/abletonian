# RFC 0005: Browse the Live browser and load items onto a track

**Status:** Draft  
**Created:** 2026-11-29  
**Owner:** @fadnavismehul  
**Tracking issue:** #51 (also #22)

## Summary

Two new tools let the model find an item in Live's browser (a preset, a rack,
a sample, a third-party plugin) and load it onto a track. `browse_library`
reads the browser tree and never changes the Set. `load_browser_item` loads
one item onto one track.

## Motivation

`insert_device` can only add Live's own devices by name. Presets, racks,
samples and VST or AU plugins are only reachable through the browser, so a
musician cannot ask for "a brass sound on this track" or "my favourite
reverb rack". Loading is a new kind of write: it can replace the instrument
that is already on a track, and Live gives no direct way to load onto a track
without selecting it first.

## Design

Both methods use `Live.Application.get_application().browser`. These are
guesses from the Live Object Model and are not yet checked in Live.

- Root items: `instruments`, `sounds`, `drums`, `audio_effects`,
  `midi_effects`, `max_for_live`, `plugins`, `clips`, `samples`, `packs`,
  `user_library`, `current_project`, and the list `user_folders`.
- A browser item has `name`, `uri`, `is_folder`, `is_device`, `is_loadable`,
  `source` and `children`.
- `Browser.load_item(item)` loads onto the track in `Song.view.selected_track`.
  Loading an instrument onto a MIDI track that already has one replaces it.

### `ableton.browse_library` (read-only)

Params: `path`, `query`, `limit` (default 50, at most 200). A path is a root
key followed by child names, joined with "/" (a "/" inside a name is written
`\/`). The root is matched without regard to case and also by display name
("Audio Effects"). Later segments match exactly first, then without regard to
case. Without `query` it lists the direct children of the path, or the roots.
With `query` it searches item names for the text under the path, or under all
roots. The search is bounded so it cannot freeze Live's main thread: it stops
after 5,000 items or 2.0 seconds and then reports `truncated` with a note to
give a narrower `path`. It never touches the selection.

### `ableton.load_browser_item` (transformative)

Params: `track`, `item` (a `path` from `browse_library`), `confirm`.

1. Resolve the track and the item. The item must be loadable.
2. If the item is not under `audio_effects` or `midi_effects` and the track
   already has devices, refuse with `confirmation_required` naming the
   current devices, unless `confirm` is true. Loading an instrument or a
   sound replaces the current instrument. Items that are not devices under
   `samples`, `clips`, `packs`, `user_library`, `current_project`, or
   `user_folders` also require `confirm` even when the track has no devices,
   because loading them may add or replace clips. Items marked `is_device` are
   exempt.
3. Remember `selected_track`, select the target track, check the selection
   took, call `load_item`, and put the earlier selection back in a `finally`.
4. Return the devices before and after. Live may finish loading a moment
   later, so the result says to call `list_devices`, and warns when nothing
   visible changed.

It runs in one undo step. It is not batchable: it changes the selection, may
finish after the call returns, and a batch could not show the replace rule.
Safety class: transformative. Capabilities: `browse_library` and
`load_browser_item`. The Remote Script bumps to 0.8.0 (0.13.0 with drum pad
targeting, below).

### Drum pad targeting (adapter 0.13.0, partly checked in Live 12.4.17 on 2026-12-16)

`load_browser_item` takes two more optional params:

- `drum_pad`: a MIDI note 0..127 or a note name such as `C1` or `F#2` (Live's
  naming, where 60 is C3). Booleans are refused.
- `device`: the Drum Rack, as an index, name or path. If `drum_pad` is set and
  `device` is not, the track's only `DrumGroupDevice` is used; none or several
  is an error that lists the choices. `device` without `drum_pad` is refused.

Steps with `drum_pad`:

1. Find the pad in `rack.drum_pads` with `pad.note == note`; a missing pad is a
   `not_found` error naming the available range.
2. If `len(pad.chains) > 0`, or `pad.chains` cannot be read, and `confirm` is
   not true, refuse with `confirmation_required`, naming the pad (note, pitch
   name, `pad.name`) and its chains. An empty pad loads without `confirm`. The
   track-level "track already has devices" rule does not apply, because the
   Drum Rack is the device. The clip rule still applies, except for items
   under `samples` or a device root, where a sample on a pad is the point.
3. Remember the selected track, `track.view.selected_device` and
   `rack.view.selected_drum_pad`. Select the track, select the rack as the
   track's selected device (writable on some versions; `Song.view.select_device`
   is the fallback) and refuse before loading if `selected_device` is not the
   rack or cannot be read. Set `rack.view.selected_drum_pad` to the pad and
   refuse before loading if the pad did not become selected.
4. Call `Browser.load_item`, then restore pad, device and track in a `finally`,
   only those that changed. Restore failures go in `warning_selection`.
5. The result adds `drum_pad` with `device`, `note`, `pitch_name`, `name`,
   `chains_before` and `chains_after`, and a `warning` when the two counts match
   (the load may be pending, may have replaced a chain, or may have loaded
   nothing).

Live Object Model sources: Cycling '74 `DrumGroupDevice.view.selected_drum_pad`,
`DrumGroupDevice.drum_pads`, `DrumPad.note`, `DrumPad.name`, `DrumPad.chains`.
Confirmed in Live 12.4.17 on 2026-12-16 for empty pads: `load_item` loads onto
the selected pad of the selected rack, and `chains` grows after the load (0 to
1). Guesses still to check: `Track.View.selected_device` can be written, and
`DrumPad.note` uses the same numbering as the pitch names here. Not shown in
Live: that a confirmed load replaces an occupied pad's chain (the run reported
1 to 1 and the name stayed Bassdrum), and that `daw.health` reports 0.13.0 with
the `load_browser_item_drum_pad` capability, which the adapter requires before
it sends `drum_pad` (unit-tested only; `bridge_server.py` was not reloaded in
that run). See the validation log in live-control.md.

## Safety and backout

Live's Undo reverts a load. The replace rule asks before an instrument is
replaced. The selection is restored even when loading fails. If Live refuses
to restore the selection, the result says so. To turn the feature off,
remove the two capabilities from `daw.health`; the tools then refuse locally.

## Verification

Unit tests with fakes shaped like the browser tree cover listing, path
walking, search limits, the visit cap, the confirm rule, and selection
restore. A run in Live must check every guess above, and in particular that
`load_item` follows `selected_track` at once, whether the load finishes after
the call returns, and what Live does when an instrument is loaded onto an
audio, return or main track.

## Alternatives

- Load by `uri` instead of path. Rejected for now: URIs are opaque and a model
  cannot guess them, while paths can be browsed. `uri` is still returned.
- Make `insert_device` take plugin names. Rejected: `Track.insert_device`
  only knows Live's own devices.

## Unresolved questions

- Whether `children` of a large folder (`plugins`, `packs`) is slow enough to
  need a smaller visit cap.
- Whether duplicate names in one folder happen often enough to need an index
  in the path. Today the first match is taken.

## Implementation notes

Code is in `remote_scripts/Abletonian/live_ops.py` (`browse_library`,
`load_browser_item`) with the Python side in `adapters/base.py` and
`server.py`. Browser load and browse were validated in Live 12.4.17 on 2026-12-16; drum pad
targeting was only partly checked (see above and the validation log in live-control.md).
