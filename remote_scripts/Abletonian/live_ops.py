"""Mixer, routing, and device operations on the open Live Set.

Every function here takes Live's ``song`` object and plain JSON params, and
returns plain JSON. The bridge calls them on Live's main thread.

Track references accept:

- an integer index into ``song.tracks``,
- ``"master"`` or ``"main"`` for the main track,
- ``"return:N"`` or a return letter such as ``"A"`` for return tracks,
- a track name (exact match first, then case-insensitive).
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import time
from collections import deque

# Live's API names some parameters differently from the device UI.
PARAMETER_ALIASES = {
    "StereoGain": {"gain": "Output"},  # Utility shows "Gain"; the API calls it "Output".
}

# Live 12 racks have up to 16 macros.
MAX_RACK_MACROS = 16
# Racks inside racks are listed this deep; deeper chains are marked truncated.
# list_devices' max_depth can lower it (issue #42).
MAX_RACK_DEPTH = 4
# get_device returns every parameter in full up to this many; above it, with
# no name filter, each parameter is shortened (Operator has about 250).
MAX_FULL_PARAMETERS = 40

# Track.current_monitoring_state: 0 = In, 1 = Auto, 2 = Off (Cycling '74 LOM
# docs, Track; confirmed in a local Live run on 2026-12-03).
MONITORING_STATES = {"in": 0, "auto": 1, "off": 2}
MONITORING_NAMES = {0: "in", 1: "auto", 2: "off"}

BATCHABLE_METHODS = (
    "ableton.set_device_parameter",
    "ableton.set_track_output_routing",
    "ableton.set_track_properties",
    "ableton.set_device_properties",
    "ableton.set_chain_properties",
    "ableton.set_mixer",
    "ableton.insert_device",
    "ableton.create_return_track",
    "ableton.create_track",
    "ableton.delete_device",
    "ableton.set_device_sidechain",
    "ableton.set_clip_gain",
    "ableton.set_clip_color",
    "ableton.set_clip_name",
    "ableton.create_midi_clip",
    "ableton.write_clip_notes",
    "ableton.set_track_input",
)


# Mutating methods that run in one undo step but are not allowed in a batch.
UNDO_STEP_METHODS = ("ableton.load_browser_item", "ableton.set_rack_macro_value")


class LiveOpsError(RuntimeError):
    """Raised when a request cannot be applied to the open Live Set.

    ``code`` and ``hint`` reach the caller in the bridge error payload. The
    message says what is wrong; the hint says what to do next. Subclasses
    set both for a kind of error, and a raise can pass a more exact hint.
    """

    code = "live_error"
    hint = None

    def __init__(self, message, hint=None):
        super().__init__(message)
        if hint is not None:
            self.hint = hint


class NotFound(LiveOpsError):
    code = "not_found"
    hint = (
        "Use list_tracks or list_devices to see what is there, then use a name, "
        "index or path from that list."
    )


class InvalidValue(LiveOpsError):
    code = "invalid_value"


class NotSupported(LiveOpsError):
    code = "not_supported"


class NeedsConfirmation(LiveOpsError):
    code = "confirmation_required"
    hint = "Show the user what would change and ask them. Send confirm=true only if they agree."


TRACK_HINT = "Use list_tracks to see track names and indexes."
DEVICE_HINT = "Use list_devices on that track to see its devices, paths and parameters."
VALUE_HINT = (
    "Use list_devices on that track to see this parameter's range, display text "
    "and options, or send {\"raw\": <number>} within its range."
)
CLIP_HINT = "Use list_clips on that track to see its arrangement clips and their indexes."
SELECTION_HINT = "Select the track (and Rack) in Live, or name the track and device in the call."


def handle(song, method, params):
    """Dispatch one ``ableton.*`` method. Returns None for unknown methods.

    A mutating call runs as its own Live undo step, so one Undo reverts that
    call and nothing before it (issue #3). ``batch`` brackets its own steps.
    """

    handler = _HANDLERS.get(method)
    if handler is None:
        return None
    if method in UNDO_STEP_METHODS or (
        method in BATCHABLE_METHODS and not _is_delete_preview(method, params)
    ):
        return _in_undo_step(song, lambda: handler(song, params))
    return handler(song, params)


def _is_delete_preview(method, params):
    return method == "ableton.delete_device" and params.get("confirm") is not True


def _in_undo_step(song, action):
    """Run ``action`` between ``Song.begin_undo_step`` and ``end_undo_step``.

    In Live 12.4.16 separate unbracketed calls in a row merged into one
    "Custom Action" step (issue #3). Community reports (for example
    adamjmurray/producer-pal#1209) say a begin/end pair makes its writes one
    step and that steps do not nest, so this is never called inside
    ``batch``'s own bracket.

    Checked in Live 12.4.16 on 2026-11-03 (issue #26): a bracketed call is
    kept apart from the call before it. Within one call Live still keeps
    parameter value changes ("Change ...") in a separate step from other
    changes ("Custom Action"), and it merges parameter changes made in the
    same main-thread callback even across separate brackets.
    """

    begin = getattr(song, "begin_undo_step", None)
    end = getattr(song, "end_undo_step", None)
    if not (callable(begin) and callable(end)):
        return action()
    begin()
    try:
        return action()
    finally:
        end()


def list_tracks(song, params):
    """List tracks. ``detail`` is "full" (default) or "compact".

    Compact leaves out the available routing options and gives volume, pan,
    and sends as display text only, so large sets fit in one tool result.
    ``name`` keeps tracks whose name contains it (case-insensitive).
    """

    include_returns = params.get("include_returns", True)
    include_master = params.get("include_master", True)
    detail = params.get("detail", "full")
    if detail not in ("full", "compact"):
        raise InvalidValue(f"detail must be 'full' or 'compact', got '{detail}'")
    name_filter = params.get("name")
    name_filter = str(name_filter).lower() if name_filter else None
    return_names = [_str(track.name) for track in _tuple(song.return_tracks)]
    items = [("track", i, t) for i, t in enumerate(_tuple(song.tracks))]
    if include_returns:
        items.extend(("return", i, t) for i, t in enumerate(_tuple(song.return_tracks)))
    if include_master:
        items.append(("master", 0, song.master_track))
    if name_filter is not None:
        items = [item for item in items if name_filter in _str(item[2].name).lower()]
    payload = _compact_track_payload if detail == "compact" else _track_payload
    return {
        "tracks": [payload(track, kind, index, return_names) for kind, index, track in items],
        "return_track_names": return_names,
        "detail": detail,
    }


def list_devices(song, params):
    """List devices on one track, or on every track. Never changes the Live Set.

    ``detail`` is "compact" (no parameters) or "full" (every parameter of
    every listed device). ``include_parameters`` is the older switch and wins
    when given: true is "full", false is "compact". With neither, the bridge
    keeps its old default: "full" for one track, "compact" for the whole set
    (the MCP tool always sends one, defaulting to compact).
    ``max_depth`` is how many rack levels have their chains expanded
    (0..MAX_RACK_DEPTH, default MAX_RACK_DEPTH); chains below it are listed by
    index, name and device count only, marked ``truncated`` (issue #42).
    """

    track_ref = params.get("track")
    detail = params.get("detail")
    if detail not in (None, "full", "compact"):
        raise InvalidValue(f"detail must be 'full' or 'compact', got '{detail}'")
    include_parameters = params.get("include_parameters")
    if include_parameters is None:
        # Every parameter of every device can exceed the bridge frame limit.
        include_parameters = detail == "full" if detail else track_ref is not None
    elif not isinstance(include_parameters, bool):
        raise InvalidValue("include_parameters must be true or false")
    detail = "full" if include_parameters else "compact"
    max_depth = params.get("max_depth")
    if max_depth is None:
        max_depth = MAX_RACK_DEPTH
    elif (
        isinstance(max_depth, bool)
        or not isinstance(max_depth, int)
        or not 0 <= max_depth <= MAX_RACK_DEPTH
    ):
        raise InvalidValue(
            f"max_depth must be a whole number from 0 to {MAX_RACK_DEPTH}, got {max_depth!r}"
        )
    if track_ref is None:
        targets = _all_tracks(song)
    else:
        targets = [resolve_track(song, track_ref)]
    return {
        "tracks": [
            {
                "track": _track_ref_payload(kind, index, track),
                "devices": [
                    _device_payload(
                        device,
                        device_index,
                        include_parameters,
                        track,
                        device_index,
                        max_depth=max_depth,
                    )
                    for device_index, device in enumerate(_tuple(track.devices))
                ],
            }
            for kind, index, track in targets
        ],
        "detail": detail,
        "max_depth": max_depth,
    }


def get_device(song, params):
    """Read one device and its parameters. Never changes the Live Set.

    ``device`` takes the same index, name or rack path as
    set_device_parameter. ``parameters`` optionally keeps only parameters
    whose name (or original name, or a known alias such as Utility's "Gain")
    contains it, case-insensitively; a list keeps parameters matching any
    entry. Rack chains are listed by index, name and device count only.
    Reads Device.parameters, DeviceParameter.name/original_name/value/min/
    max/is_quantized/value_items and RackDevice.chains/return_chains with
    Chain.devices (Cycling '74 LOM docs; all already used by list_devices
    and get_selected_rack_macros). Not yet run in Live.

    Without a ``parameters`` filter, a device with more than
    ``MAX_FULL_PARAMETERS`` parameters is returned in a short form (index,
    name, value and display only) with ``parameters_compact`` true and a
    ``note``, because the full form of Operator was 60,784 characters and the
    MCP client rejected it. With a filter, or with that many parameters or
    fewer, the full form is returned.
    """

    kind, index, track = resolve_track(song, _required(params, "track"))
    path, device_index, device, _owner = resolve_device_path(track, _required(params, "device"))
    wanted = _parameter_filter(params.get("parameters"))
    parameters = _tuple(device.parameters)
    selected = [
        (i, parameter)
        for i, parameter in enumerate(parameters)
        if wanted is None or _parameter_matches(device, parameter, wanted)
    ]
    if wanted is not None and not selected:
        names = ", ".join(_str(p.name) for p in parameters) or "(none)"
        raise NotFound(
            f"no parameter matching {', '.join(repr(w) for w in wanted)} on "
            f"'{_str(device.name)}'. Parameters: {names}",
            DEVICE_HINT,
        )
    payload = _device_summary(device, device_index, path)
    if bool(_get(device, "can_have_chains", False)):
        payload["chains"] = _chain_summaries(_get(device, "chains", ()))
        return_chains = _tuple(_get(device, "return_chains", ()))
        if return_chains:
            payload["return_chains"] = _chain_summaries(return_chains)
    payload["parameter_count"] = len(parameters)
    if wanted is None and len(parameters) > MAX_FULL_PARAMETERS:
        payload["parameters"] = [
            {
                "index": i,
                "name": _str(parameter.name),
                **_param_payload(parameter, compact=True),
            }
            for i, parameter in selected
        ]
        payload["parameters_compact"] = True
        payload["note"] = (
            f"This device has {len(parameters)} parameters, so each is shown as index, name, "
            "value and display only. Pass parameters (a name or a list of names) to get "
            "ranges and options for the ones you need."
        )
    else:
        payload["parameters"] = [
            {"index": i, **_param_payload(parameter, original_name=True)}
            for i, parameter in selected
        ]
    return {"track": _track_ref_payload(kind, index, track), "device": payload}


def _parameter_filter(value):
    if value is None:
        return None
    items = [value] if isinstance(value, str) else value
    if (
        not isinstance(items, (list, tuple))
        or not items
        or not all(isinstance(item, str) and item.strip() for item in items)
    ):
        raise InvalidValue("parameters must be a name, or a list of names, to look for")
    return [item.strip().lower() for item in items]


def _parameter_matches(device, parameter, wanted):
    aliases = PARAMETER_ALIASES.get(_str(_get(device, "class_name", "")), {})
    names = [
        _str(parameter.name).lower(),
        _str(_get(parameter, "original_name", "")).lower(),
    ]
    for text in wanted:
        targets = (text, aliases.get(text, text).lower())
        if any(target in name for target in targets for name in names if name):
            return True
    return False


def _rack_payload(kind, index, track, device_index, device, selection):
    macro_parameters = _macro_parameters(device)
    mapped = _tuple(_get(device, "macros_mapped", None)) or None
    visible = _get(device, "visible_macro_count", None)
    macros = []
    for macro_index, parameter in enumerate(macro_parameters, start=1):
        if visible is not None and macro_index > int(visible):
            break
        value = float(parameter.value)
        macros.append(
            {
                "index": macro_index,
                "name": _str(parameter.name),
                "original_name": _str(_get(parameter, "original_name", parameter.name)),
                "value": value,
                "min": float(parameter.min),
                "max": float(parameter.max),
                "display": _display(parameter, value),
                "is_mapped": (
                    bool(mapped[macro_index - 1])
                    if mapped is not None and macro_index <= len(mapped)
                    else None
                ),
                "is_enabled": bool(_get(parameter, "is_enabled", True)),
            }
        )

    class_name = _str(_get(device, "class_name", ""))
    return {
        "track": {
            **_track_ref_payload(kind, index, track),
            "color": _hex_color(_get(track, "color")),
        },
        "device": {
            "index": device_index,
            "name": _str(device.name),
            "class_name": class_name,
            "class_display_name": _str(_get(device, "class_display_name", "")),
            "type": "drum_rack" if class_name == "DrumGroupDevice" else "rack",
            "chain_names": [_str(chain.name) for chain in _tuple(_get(device, "chains", ()))],
        },
        "selection": selection,
        "visible_macro_count": None if visible is None else int(visible),
        "macros": macros,
    }


def _rack_fingerprint(rack):
    """Same SHA-256 identity hash as ``abletonian.cockpit.rack_fingerprint``."""

    device = rack.get("device") or {}
    identity = {
        "class_name": device.get("class_name"),
        "name": device.get("name"),
        "chain_names": device.get("chain_names", []),
        "macros": [
            [m.get("index"), m.get("original_name"), m.get("name"), m.get("is_mapped")]
            for m in rack.get("macros", [])
            if isinstance(m, dict)
        ],
    }
    encoded = json.dumps(identity, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()[:16]


def get_selected_rack_macros(song, params):
    """Read the macros of the selected Rack. Never changes the Live Set.

    ``track`` and ``device`` pick a rack explicitly. Without them the selected
    track is used, and its selected device if that is a rack, else the first
    rack on the track.
    """

    track_ref = params.get("track")
    if track_ref is None:
        kind, index, track = _locate_track(song, song.view.selected_track)
    else:
        kind, index, track = resolve_track(song, track_ref)
    devices = _tuple(track.devices)

    device_ref = params.get("device")
    if device_ref is not None:
        device_index, device = resolve_device(track, device_ref)
        selection = "explicit"
    else:
        device_index, device, selection = _selected_or_first_rack(track, devices)
    if not _is_rack(device):
        raise LiveOpsError(
            f"device '{_str(device.name)}' on track '{_str(track.name)}' is not a Rack"
        )
    return _rack_payload(kind, index, track, device_index, device, selection)


def set_rack_macro_value(song, params):
    """Move one macro of a Rack, verifying the cockpit fingerprint (issue #8).

    Refuses stale fingerprints, unmapped or hidden macros, non-racks, and
    out-of-range values (never silently clamps). Runs in one Live undo step.
    """

    kind, index, track = resolve_track(song, _required(params, "track"))
    path, device_index, device, _owner = resolve_device_path(track, _required(params, "device"))
    macro = _required(params, "macro")
    if isinstance(macro, bool) or not isinstance(macro, int) or not 1 <= macro <= MAX_RACK_MACROS:
        raise InvalidValue(f"macro must be an integer from 1 to {MAX_RACK_MACROS}, got {macro!r}")
    fingerprint = _required(params, "fingerprint")
    if not isinstance(fingerprint, str) or not fingerprint.strip():
        raise InvalidValue("fingerprint must be a non-empty string from generate_macro_cockpit")
    value = _required(params, "value")
    if isinstance(value, bool) or (isinstance(value, dict) and isinstance(value.get("raw"), bool)):
        raise InvalidValue("macro value cannot be a boolean", VALUE_HINT)
    check_value_shape(value, f"Macro {macro}")

    if not _is_rack(device):
        raise InvalidValue(
            f"device '{_str(device.name)}' on track '{_str(track.name)}' is not a Rack",
            DEVICE_HINT,
        )
    rack = _rack_payload(kind, index, track, device_index, device, "explicit")
    live_fp = _rack_fingerprint(rack)
    if live_fp != fingerprint:
        raise InvalidValue(
            f"rack '{_str(device.name)}' fingerprint '{live_fp}' does not match "
            f"'{fingerprint}'; regenerate the macro cockpit before moving controls"
        )

    macro_parameters = _macro_parameters(device)
    visible = _get(device, "visible_macro_count", None)
    if visible is not None and macro > int(visible):
        raise InvalidValue(
            f"macro {macro} is hidden on '{_str(device.name)}' "
            f"(only {int(visible)} macros are visible)"
        )
    if macro > len(macro_parameters):
        raise InvalidValue(
            f"rack '{_str(device.name)}' has only {len(macro_parameters)} macros"
        )
    mapped = _tuple(_get(device, "macros_mapped", None)) or None
    if mapped is not None and macro <= len(mapped) and not bool(mapped[macro - 1]):
        raise InvalidValue(
            f"macro {macro} ('{_str(macro_parameters[macro - 1].name)}') on "
            f"'{_str(device.name)}' is not mapped"
        )

    parameter = macro_parameters[macro - 1]
    reading = resolve_value(parameter, value, allow_clamp=False)
    before = _param_payload(parameter, compact=True)
    parameter.value = reading["raw"]
    return {
        "track": _track_ref_payload(kind, index, track),
        "device": {"index": device_index, "name": _str(device.name), "path": path},
        "macro": {
            "index": macro,
            "name": _str(parameter.name),
            "original_name": _str(_get(parameter, "original_name", parameter.name)),
        },
        "fingerprint": live_fp,
        "before": before,
        "after": _param_payload(parameter, compact=True),
        "read_as": reading["read_as"],
    }


def set_device_parameter(song, params):
    kind, index, track = resolve_track(song, _required(params, "track"))
    path, device_index, device, _owner = resolve_device_path(track, _required(params, "device"))
    parameter = resolve_parameter(device, _required(params, "parameter"))
    before = _param_payload(parameter)
    reading = set_parameter_value(parameter, _required(params, "value"))
    result = {
        "track": _track_ref_payload(kind, index, track),
        "device": {"index": device_index, "name": _str(device.name), "path": path},
        "before": before,
        "after": _param_payload(parameter),
        "read_as": reading["read_as"],
    }
    if reading["note"]:
        result["note"] = reading["note"]
    return result


def set_track_output_routing(song, params):
    kind, index, track = resolve_track(song, _required(params, "track"))
    routing_type = _required(params, "routing_type")
    routing_channel = params.get("routing_channel")
    before = _routing_payload(track)
    _apply_routing(
        track,
        "output",
        routing_type,
        routing_channel,
        ("output routing type", "output routing channel", "output type"),
    )
    return {
        "track": _track_ref_payload(kind, index, track),
        "before": before,
        "after": _routing_payload(track),
    }


def _check_monitoring(value):
    """Return a monitoring state 0..2 for ``value``, or None for None."""

    if value is None:
        return None
    choices = ", ".join(f"{name} ({state})" for name, state in MONITORING_STATES.items())
    hint = "Use 'in', 'auto' or 'off' (or 0, 1, 2)."
    if isinstance(value, bool):
        raise InvalidValue(f"monitoring must be one of {choices}, got {value!r}", hint)
    if isinstance(value, int):
        if value in MONITORING_NAMES:
            return value
        raise InvalidValue(f"monitoring must be one of {choices}, got {value!r}", hint)
    if isinstance(value, str):
        state = MONITORING_STATES.get(value.strip().lower())
        if state is not None:
            return state
    raise InvalidValue(f"monitoring must be one of {choices}, got {value!r}", hint)


def _check_track_input_params(params):
    """Validate ``set_track_input`` arguments without touching Live objects.

    Returns ``(routing_type, monitoring_state, arm)``; each is None when not
    asked for. At least one must be given. ``confirm``, if present, must be a
    real bool (it only matters with ``arm``; see ``set_track_input``).
    """

    routing_type = params.get("routing_type")
    if routing_type is not None and not (
        isinstance(routing_type, str) and routing_type.strip()
    ):
        raise InvalidValue(f"routing_type must be non-empty text, got {routing_type!r}")
    monitoring = _check_monitoring(params.get("monitoring"))
    arm = params.get("arm")
    if arm is not None and not isinstance(arm, bool):
        raise InvalidValue(f"arm must be true or false, got {arm!r}")
    if "confirm" in params and not isinstance(params["confirm"], bool):
        raise InvalidValue("confirm must be true or false")
    if routing_type is None and monitoring is None and arm is None:
        raise InvalidValue("set_track_input needs at least one of routing_type, monitoring, arm")
    return routing_type, monitoring, arm


def _match_input_routing(track, wanted):
    """The input routing type of ``track`` named ``wanted``: exact, then any case."""

    options = _tuple(_get(track, "available_input_routing_types", ()))
    text = wanted.strip()
    for matcher in (lambda name: name == text, lambda name: name.lower() == text.lower()):
        matches = [o for o in options if matcher(_str(_get(o, "display_name", "")))]
        if matches:
            return matches[0]
    names = ", ".join(_str(_get(o, "display_name", "")) for o in options) or "(none)"
    raise InvalidValue(
        f"track '{_str(track.name)}' has no input routing type '{wanted}'. Choices: {names}",
        "Use one of the names listed: they are every input Live offers this track right now.",
    )


def _input_routing_name(track):
    routing = _get(track, "input_routing_type")
    return _str(_get(routing, "display_name", "")) if routing is not None else None


def _track_input_payload(kind, index, track):
    state = _get(track, "current_monitoring_state")
    state = int(state) if isinstance(state, (int, float)) and not isinstance(state, bool) else None
    return {
        "track": _track_ref_payload(kind, index, track),
        "input_routing_type": _input_routing_name(track),
        "available_input_routing_types": [
            _str(_get(o, "display_name", ""))
            for o in _tuple(_get(track, "available_input_routing_types", ()))
        ],
        "monitoring": MONITORING_NAMES.get(state),
        "monitoring_state": state,
        "arm": bool(_get(track, "arm", False)),
    }


def set_track_input(song, params):
    """Set a track's input routing type, monitoring state and/or record arm.

    Transformative. Send at least one of ``routing_type`` (a name from
    ``Track.available_input_routing_types``, exact match first, then
    case-insensitive), ``monitoring`` (0..2 or "in"/"auto"/"off") and ``arm``
    (true/false). Only regular tracks: return and main tracks have no input.
    Arming a track while Live is playing with record mode (or session record)
    on makes it record immediately, so that case needs ``confirm`` true; an
    already armed track, or any other state, does not. Uses
    ``Track.input_routing_type``, ``available_input_routing_types``,
    ``current_monitoring_state`` and ``arm``/``can_be_armed`` (Cycling '74 LOM
    docs, Track; monitoring values checked in a local Live run on 2026-12-03,
    not re-run for this change), and ``Song.is_playing``, ``record_mode`` and
    ``session_record`` (LOM docs, Song; the confirm check is not validated in
    Live). Every field is checked before any is
    written, and if a later write fails the earlier ones are put back.
    """

    kind, index, track = resolve_track(song, _required(params, "track"))
    if kind != "track":
        raise InvalidValue(
            f"set_track_input works on regular tracks, not the {kind} track "
            f"'{_str(track.name)}'",
            TRACK_HINT,
        )
    routing_type, monitoring, arm = _check_track_input_params(params)
    confirm = params.get("confirm", False)
    if not isinstance(confirm, bool):
        raise InvalidValue("confirm must be true or false")

    # Check every request before the first write.
    new_routing = None
    if routing_type is not None:
        new_routing = _match_input_routing(track, routing_type)
    if monitoring is not None and _get(track, "current_monitoring_state") is None:
        raise NotSupported(
            f"track '{_str(track.name)}' does not expose a monitoring state",
            "Set monitoring in Live yourself.",
        )
    if arm is not None and not bool(_get(track, "can_be_armed", True)):
        raise InvalidValue(
            f"track '{_str(track.name)}' cannot be armed",
            "Only tracks that can record can be armed; use list_tracks to see the tracks.",
        )

    # Arming while Live is playing with recording enabled starts recording onto
    # the track at once, so it needs an explicit confirm. Checked before
    # anything is recorded or written.
    if (
        arm is True
        and not bool(_get(track, "arm", False))
        and bool(_get(song, "is_playing", False))
        and (bool(_get(song, "record_mode", False)) or bool(_get(song, "session_record", False)))
        and confirm is not True
    ):
        raise NeedsConfirmation(
            f"Live is playing with record enabled, so arming '{_str(track.name)}' starts "
            "recording onto it immediately. Pass confirm=true only if you want to record. "
            "Nothing was changed."
        )

    previous = {
        "input_routing_type": _get(track, "input_routing_type"),
        "current_monitoring_state": _get(track, "current_monitoring_state"),
        "arm": _get(track, "arm"),
    }
    writes = []
    if new_routing is not None:
        writes.append(("input_routing_type", new_routing))
    if monitoring is not None:
        writes.append(("current_monitoring_state", monitoring))
    if arm is not None:
        writes.append(("arm", arm))

    written = []
    try:
        for attribute, value in writes:
            setattr(track, attribute, value)
            written.append(attribute)
        # Live 12.4.17 silently ignores arm=True without raising when the
        # input routing is unavailable (for example "Ext. In" with no audio
        # input device enabled), so read it back (2026-12-16 Live run).
        if arm is not None and bool(_get(track, "arm", False)) != bool(arm):
            routing = _str(_get(_get(track, "input_routing_type"), "display_name", ""))
            options = ", ".join(
                _str(_get(o, "display_name", ""))
                for o in _tuple(_get(track, "available_input_routing_types", ()))
            )
            raise LiveOpsError(
                f"Live did not set arm to {bool(arm)} on '{_str(track.name)}' (its input "
                f"routing '{routing}' may be unavailable or 'No Input')",
                "Choose an input routing that is available; "
                f"available_input_routing_types: {options or 'none listed'}.",
            )
    except Exception as exc:
        failed = []
        for attribute in reversed(written):
            if previous[attribute] is None:
                continue
            try:
                setattr(track, attribute, previous[attribute])
            except Exception:
                failed.append(attribute)
        if failed:
            suffix = (
                f" Putting these back failed: {', '.join(failed)}; check track "
                f"'{_str(track.name)}' in Live or press Undo."
            )
        elif written:
            suffix = " The settings already changed were put back."
        else:
            suffix = " Nothing was changed."
        raise LiveOpsError(
            f"could not set the input of track '{_str(track.name)}': {exc}.{suffix}",
            getattr(exc, "hint", None),
        ) from exc
    return _track_input_payload(kind, index, track)


def select_track(song, params):
    """Select a track in Live's view (any track, including return and main).

    Changes only which track is selected, not the music. Uses
    ``Song.view.selected_track`` (Cycling '74 LOM docs, Song.View; used in a
    local Live run on 2026-12-03, not re-run for this change).
    """

    kind, index, track = resolve_track(song, _required(params, "track"))
    view = _get(song, "view")
    if view is None:
        raise NotSupported(
            "this version of Live does not expose Song.view to scripts",
            "Select the track in Live yourself.",
        )
    view.selected_track = track
    if not _is_selected(view, track):
        raise LiveOpsError(
            f"Live did not select track '{_str(track.name)}'",
            "Select the track in Live yourself.",
        )
    return {"track": _track_ref_payload(kind, index, track)}


TRANSPORT_ACTIONS = ("status", "play", "stop")
TRANSPORT_NOTE = (
    "Live applies transport changes on the next engine tick; call transport status to confirm."
)


def transport(song, params):
    """Read or control playback: "status", "play" or "stop".

    "status" reads only. "stop" stops playback and turns recording off. "play"
    starts playback, optionally from ``time_beats``; with ``record`` true it
    also turns on Live's record mode, which writes into the Live Set in real
    time, so it needs ``confirm`` true. Uses ``Song.is_playing``,
    ``record_mode``, ``current_song_time``, ``tempo``, ``start_playing`` and
    ``stop_playing`` (Cycling '74 LOM docs, Song; used in a local Live run on
    2026-12-03). Live 12.4.17 applies ``start_playing``, ``stop_playing`` and
    ``record_mode`` on the next engine tick, so reading ``is_playing`` or
    ``record_mode`` right after returns the state from before the call
    (2026-12-16 Live run). For "play" and "stop" the result carries a
    ``note`` saying so; "status" does not.
    """

    action = params.get("action", "status")
    if action not in TRANSPORT_ACTIONS:
        raise InvalidValue(
            f"transport action must be one of {', '.join(TRANSPORT_ACTIONS)}, got {action!r}"
        )
    confirm = params.get("confirm", False)
    if not isinstance(confirm, bool):
        raise InvalidValue("confirm must be true or false")
    record = params.get("record", False)
    if not isinstance(record, bool):
        raise InvalidValue("record must be true or false")
    if record and action != "play":
        raise InvalidValue("record can only be used with action 'play'")
    time_beats = params.get("time_beats")
    if time_beats is not None:
        if action != "play":
            raise InvalidValue("time_beats can only be used with action 'play'")
        time_beats = _number(time_beats, "time_beats", minimum=0.0)
    if action == "play" and record and not confirm:
        raise NeedsConfirmation(
            "playing with record on writes into the Live Set in real time. "
            "Nothing was changed.",
            "Show the user what would happen and ask them. Send confirm=true only if they agree.",
        )

    if action == "stop":
        stop = getattr(song, "stop_playing", None)
        if not callable(stop):
            raise NotSupported("Live does not let this script stop playback")
        stop()
        song.record_mode = False
    elif action == "play":
        start = getattr(song, "start_playing", None)
        if not callable(start):
            raise NotSupported("Live does not let this script start playback")
        if time_beats is not None:
            song.current_song_time = float(time_beats)
        song.record_mode = bool(record)
        start()
    result = {
        "action": action,
        "is_playing": bool(_get(song, "is_playing", False)),
        "record_mode": bool(_get(song, "record_mode", False)),
        "time_beats": float(_get(song, "current_song_time", 0.0)),
        "tempo": float(_get(song, "tempo", 0.0)),
    }
    if action != "status":
        result["note"] = TRANSPORT_NOTE
    return result


def set_device_sidechain(song, params):
    """Point a device's sidechain input at a source by display name. Transformative.

    ``from_track`` and ``channel`` are matched against the device's
    ``available_input_routing_types`` and ``available_input_routing_channels``
    the same way ``set_track_output_routing`` matches output names. Only the
    routing changes; "S/C On" is a normal parameter (set_device_parameter).
    """

    kind, index, track = resolve_track(song, _required(params, "track"))
    path, device_index, device, _owner = resolve_device_path(track, _required(params, "device"))
    before = _sidechain_payload(device)
    if before is None:
        raise NotSupported(
            f"device '{_str(device.name)}' on '{_str(track.name)}' has no sidechain input "
            "that Live's API exposes",
            "In Live 11 and later Compressor exposes its sidechain input. Use list_devices: "
            "devices with a 'sidechain' entry can be set.",
        )
    _apply_routing(
        device,
        "input",
        _required(params, "from_track"),
        params.get("channel"),
        ("sidechain source", "sidechain channel", "sidechain source"),
    )
    return {
        "track": _track_ref_payload(kind, index, track),
        "device": {"index": device_index, "name": _str(device.name), "path": path},
        "before": before,
        "after": _sidechain_payload(device),
    }


def list_clips(song, params):
    """List a track's Arrangement View clips. Read-only: never changes the Live Set.

    Uses ``Track.arrangement_clips`` (Live 11+), ``Clip.start_time``,
    ``end_time``, ``is_audio_clip``, ``muted``, and for audio clips ``gain``
    and ``gain_display_string`` (Cycling '74 LOM docs). Times are in beats
    (quarter notes); ``start_bar``/``end_bar`` are Live's bar.beat.sixteenth
    positions from the song's current time signature. Session View clips are
    not listed.
    """

    kind, index, track = resolve_track(song, _required(params, "track"))
    signature = _time_signature(song)
    return {
        "track": _track_ref_payload(kind, index, track),
        "time_signature": f"{signature[0]}/{signature[1]}" if signature else None,
        "clips": [
            _clip_payload(clip_index, clip, signature)
            for clip_index, clip in enumerate(_arrangement_clips(track, kind))
        ],
    }


def set_clip_gain(song, params):
    """Set an arrangement audio clip's gain in dB. Transformative.

    ``Clip.gain`` is normalized 0..1, not dB, and Live gives no function from
    one to the other: ``gain_display_string`` only shows the current gain.
    So the gain is found the way display text is matched for parameters
    (``_search_display``), except that each probe writes ``Clip.gain`` and
    reads ``gain_display_string`` back. All probes run inside this call's
    undo step; on any failure the original gain is put back.
    Guess, not checked in Live: that ``gain_display_string`` follows a write
    at once, within the same main-thread callback. ``_check_probe`` refuses
    if it does not.
    """

    kind, index, track = resolve_track(song, _required(params, "track"))
    clip_index, clip = resolve_clip(track, kind, _required(params, "clip"))
    if not bool(_get(clip, "is_audio_clip", False)):
        raise InvalidValue(
            f"clip '{_str(clip.name)}' on '{_str(track.name)}' is a MIDI clip; only audio "
            "clips have a gain",
            "Pick an audio clip from list_clips, or change the track volume instead.",
        )
    if _get(clip, "gain") is None:
        raise NotSupported(
            "this version of Live does not expose Clip.gain to scripts",
            "Set the clip gain in Live yourself.",
        )

    target, text = _gain_db_target(_required(params, "gain_db"))

    before = _clip_gain_payload(clip)
    original = float(clip.gain)
    probe = _ClipGainProbe(clip, track)
    try:
        _check_probe(probe)
        try:
            raw = _search_display(probe, probe.read, 0.0, 1.0, target, text)
        except InvalidValue as exc:
            # The parameter wording offers a raw value, which gain_db does not
            # take, so name the range in dB instead.
            raise InvalidValue(
                f"no gain of clip '{_str(clip.name)}' on '{_str(track.name)}' shows "
                f"'{text}'; it runs from '{probe.read(probe, 0.0)}' to "
                f"'{probe.read(probe, 1.0)}'",
                "Send a dB value inside that range, or '-inf dB' for silence.",
            ) from exc
        note = _clamp_note(f"the {probe.name}", text, probe.read(probe, raw), raw, 0.0, 1.0)
    except Exception as exc:
        try:
            clip.gain = original
        except Exception as restore_exc:
            raise LiveOpsError(
                f"{exc}. Putting the clip gain back then failed too ({restore_exc}), so "
                f"the gain of clip '{_str(clip.name)}' on '{_str(track.name)}' could NOT "
                f"be put back; it was '{before['gain_display']}' (raw {original}).",
                "Set the clip gain in Live yourself, or press Undo.",
            ) from exc
        if isinstance(exc, LiveOpsError):
            raise type(exc)(f"{exc}. The clip gain was put back.", exc.hint) from exc
        raise
    return {
        "track": _track_ref_payload(kind, index, track),
        "clip": {"index": clip_index, "name": _str(clip.name)},
        "before": before,
        "after": _clip_gain_payload(clip),
        **({"note": note} if note else {}),
    }


def set_clip_color(song, params):
    """Set the color of one arrangement clip, or all of a track's. Transformative.

    ``track`` is the usual track ref. Pick the clips with ``clip`` (an index
    from list_clips, ``"#3"`` or a unique name) or ``all: true``, and the color
    with exactly one of ``color`` ("#RRGGBB", which Live snaps to its palette),
    ``color_index`` (a palette slot) or ``match_track: true`` (the track's own
    ``color_index``). Uses ``Clip.color`` and ``Clip.color_index`` (Cycling '74
    LOM docs). Not checked in Live: that setting ``color_index`` on a clip
    inside an Arrangement track takes effect at once. Every clip is checked
    before any is written, and if a write fails the clips already written are
    put back.
    """

    kind, index, track = resolve_track(song, _required(params, "track"))
    every, rgb, color_index, match_track = _check_clip_color_params(params)
    if match_track:
        color_index = _get(track, "color_index")
        if color_index is None:
            raise NotSupported(
                f"track '{_str(track.name)}' reports no color_index to match",
                "Send color or color_index instead.",
            )
        color_index = int(color_index)

    if every:
        targets = list(enumerate(_arrangement_clips(track, kind)))
        if not targets:
            raise NotFound(f"track '{_str(track.name)}' has no arrangement clips", CLIP_HINT)
    else:
        targets = [resolve_clip(track, kind, params["clip"])]

    before = [_clip_color_payload(i, clip) for i, clip in targets]
    applied = []
    try:
        for (_i, clip), old in zip(targets, before, strict=True):
            if rgb is not None:
                clip.color = rgb
            else:
                clip.color_index = color_index
            applied.append((clip, old))
    except Exception as exc:
        failed = []
        for clip, old in reversed(applied):
            try:
                if old["color_index"] is not None:
                    clip.color_index = old["color_index"]
                elif old["color"] is not None:
                    clip.color = _parse_color(old["color"])
            except Exception:
                failed.append(old["name"])
        if failed:
            suffix = f" Putting the colors back failed for: {', '.join(failed)}; press Undo."
        elif applied:
            suffix = " The clips already changed were put back."
        else:
            suffix = " Nothing was changed."
        raise LiveOpsError(f"could not set the clip color: {exc}.{suffix}") from exc
    return {
        "track": _track_ref_payload(kind, index, track),
        "clips": [
            {
                "index": i,
                "name": _str(clip.name),
                "before": old,
                "after": _clip_color_payload(i, clip),
            }
            for (i, clip), old in zip(targets, before, strict=True)
        ],
    }


def _check_clip_color_params(params):
    """Validate ``set_clip_color`` arguments without touching Live objects."""

    every = params.get("all")
    if every is not None and not isinstance(every, bool):
        raise InvalidValue("'all' must be true or false")
    clip = params.get("clip")
    if clip is not None and (isinstance(clip, bool) or not isinstance(clip, (int, str))):
        raise InvalidValue("clip must be an index or a name", CLIP_HINT)
    if (clip is not None) == bool(every):
        raise InvalidValue(
            "send exactly one of 'clip' (one arrangement clip) or 'all': true (every clip "
            "on the track)",
            CLIP_HINT,
        )
    match_track = params.get("match_track")
    if match_track is not None and not isinstance(match_track, bool):
        raise InvalidValue("'match_track' must be true or false")
    color_index = params.get("color_index")
    if color_index is not None and (
        isinstance(color_index, bool) or not isinstance(color_index, int)
    ):
        raise InvalidValue(f"color_index must be a whole number, got '{color_index}'")
    chosen = [
        name
        for name, value in (
            ("color", params.get("color")),
            ("color_index", color_index),
            ("match_track", True if match_track else None),
        )
        if value is not None
    ]
    if len(chosen) != 1:
        raise InvalidValue(
            "send exactly one of 'color' (\"#RRGGBB\"), 'color_index' or 'match_track': true"
        )
    rgb = _parse_color(params["color"]) if chosen[0] == "color" else None
    return every, rgb, color_index, bool(match_track)


def _check_clip_name(params):
    name = params.get("name")
    if not isinstance(name, str):
        raise InvalidValue("'name' must be text")
    return name


def set_clip_name(song, params):
    """Rename one arrangement clip. Transformative.

    ``track`` is the usual track ref, ``clip`` an index from list_clips,
    ``"#3"`` or a unique name, and ``name`` the new name (may be empty). Uses
    ``Track.arrangement_clips`` (Live 11+) and ``Clip.name`` (Cycling '74
    LOM docs).
    """

    kind, index, track = resolve_track(song, _required(params, "track"))
    name = _check_clip_name(params)
    clip_index, clip = resolve_clip(track, kind, _required(params, "clip"))
    before = _str(clip.name)
    clip.name = name
    return {
        "track": _track_ref_payload(kind, index, track),
        "clip": {"index": clip_index, "before": before, "after": _str(clip.name)},
    }


def _clip_color_payload(index, clip):
    # "before" restores by color_index, which is lossy for a clip whose color
    # is not a palette color; the RGB is reported so the user can see it.
    return {
        "index": index,
        "name": _str(clip.name),
        "color_index": _get(clip, "color_index"),
        "color": _hex_color(_get(clip, "color")),
    }


_GAIN_DB = re.compile(r"^\s*(-inf|[-+]?(?:\d+\.?\d*|\.\d+))\s*(?:db)?\s*$", re.IGNORECASE)


def _gain_db_target(value):
    """``(dB number, text)`` for ``set_clip_gain``'s ``gain_db``. Needs no Live object.

    Only a number or a string is accepted: ``{"raw": 0.7}`` is refused rather
    than having a number read out of its text.
    """

    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise InvalidValue(
            f"gain_db {value!r} must be a number of dB or text such as '-3 dB'"
        )
    if isinstance(value, str):
        # Only a number with an optional "dB": parse_display_number would also
        # read "#0" (a clip reference) as 0 dB (Live 12.4.16, 2026-11-08).
        match = _GAIN_DB.match(value)
        if not match:
            raise InvalidValue(
                f"could not read a dB value from '{value}'",
                "Send a number of dB such as -3 or '-3 dB', or '-inf dB' for silence.",
            )
        number = match.group(1).lower()
        target = -math.inf if number == "-inf" else float(number)
        return target, value
    if not math.isfinite(value):
        raise InvalidValue(f"gain_db {value!r} must be a finite number, or the text '-inf dB'")
    return float(value), f"{value} dB"


def _check_mixer_values(params):
    """Shape-check ``set_mixer``'s values without a Live object."""

    for key in ("volume", "panning"):
        if params.get(key) is not None:
            check_value_shape(params[key], key)
    sends = params.get("sends")
    if sends is None:
        return
    if not isinstance(sends, dict):
        raise InvalidValue(
            "set_mixer 'sends' must be an object of return name to value, such as "
            '{"A-Reverb": "-12 dB"}'
        )
    for ref, value in sends.items():
        check_value_shape(value, f"send {ref}")


def set_track_properties(song, params):
    kind, index, track = resolve_track(song, _required(params, "track"))
    before = {"name": _str(track.name), "color_index": _get(track, "color_index")}
    if params.get("name") is not None:
        name = str(params["name"])
        if kind == "return":
            name = _without_return_prefix(name, index)
        track.name = name
    if params.get("color_index") is not None:
        track.color_index = int(params["color_index"])
    if params.get("color") is not None:
        track.color = _parse_color(params["color"])
    return {
        "track": _track_ref_payload(kind, index, track),
        "before": before,
        "after": {
            "name": _str(track.name),
            "color_index": _get(track, "color_index"),
            "color": _hex_color(_get(track, "color")),
        },
    }


def set_device_properties(song, params):
    """Rename a device, at the top of a track or inside a rack. Transformative.

    ``Device.name`` is read/write in the Live Object Model (Cycling '74 LOM
    docs, Device). Renaming can change this device's printed path and its
    siblings' (a now-unique name replaces an index), so the new path is
    worked out again after the rename.
    """

    kind, index, track = resolve_track(song, _required(params, "track"))
    name = _new_name(params, "device")
    path, device_index, device, _owner = resolve_device_path(track, _required(params, "device"))
    before = {"name": _str(device.name), "path": path}
    device.name = name
    after_path = _device_path_of(track, device)
    return {
        "track": _track_ref_payload(kind, index, track),
        "device": {
            "index": device_index,
            "name": _str(device.name),
            "path": after_path,
            "class_name": _str(_get(device, "class_name", "")),
        },
        "before": before,
        "after": {"name": _str(device.name), "path": after_path},
    }


def set_chain_properties(song, params):
    """Rename a rack chain. Transformative.

    ``chain`` is a path to a rack followed by a chain, as list_devices prints
    them: ``"Instrument Rack/Piano"``, ``"Drum Rack/returns/0"`` for a Drum
    Rack return chain, or ``"Rack/Chain/Inner Rack/Deep"`` for nested racks.
    ``Chain.name`` is read/write in the Live Object Model (Cycling '74 LOM
    docs, Chain).
    """

    kind, index, track = resolve_track(song, _required(params, "track"))
    name = _new_name(params, "chain")
    rack_path, rack, chains, chain_index, chain, returns = resolve_chain_path(
        track, _required(params, "chain")
    )
    before_path = _chain_path(rack_path, returns, chains, chain_index)
    before = {"name": _str(chain.name), "path": before_path}
    chain.name = name
    after_path = _chain_path(rack_path, returns, chains, chain_index)
    return {
        "track": _track_ref_payload(kind, index, track),
        "rack": {"name": _str(rack.name), "path": rack_path},
        "chain": {
            "index": chain_index,
            "name": _str(chain.name),
            "path": after_path,
            "is_return_chain": returns,
        },
        "before": before,
        "after": {"name": _str(chain.name), "path": after_path},
    }


def _new_name(params, label):
    name = _required(params, "name")
    if not isinstance(name, str) or not name.strip():
        raise InvalidValue(f"the new {label} name must be non-empty text")
    return name


def set_mixer(song, params):
    kind, index, track = resolve_track(song, _required(params, "track"))
    mixer = track.mixer_device
    return_names = [_str(t.name) for t in _tuple(song.return_tracks)]
    send_params = _tuple(_get(mixer, "sends", ()))

    # Work out every change before applying any, so a bad argument leaves the
    # track untouched.
    _check_mixer_values(params)
    planned = []
    for key in ("volume", "panning"):
        if params.get(key) is not None:
            parameter = getattr(mixer, key)
            planned.append((key, None, parameter, resolve_value(parameter, params[key])))
    for send_ref, value in (params.get("sends") or {}).items():
        send_index = _resolve_send(send_ref, return_names, len(send_params))
        parameter = send_params[send_index]
        reading = resolve_value(parameter, value)
        planned.append(("sends", return_names[send_index], parameter, reading))
    switches = []
    for key in ("mute", "solo"):
        if params.get(key) is not None:
            if kind == "master":
                raise LiveOpsError(f"the main track has no {key} switch")
            switches.append((key, bool(params[key])))
    if not planned and not switches:
        raise LiveOpsError("set_mixer needs at least one of volume, panning, sends, mute, solo")

    changed = {}
    for key, send_name, parameter, reading in planned:
        parameter.value = reading["raw"]
        payload = _param_payload(parameter)
        payload["read_as"] = reading["read_as"]
        if reading["note"]:
            payload["note"] = reading["note"]
        if key == "sends":
            changed.setdefault("sends", {})[send_name] = payload
        else:
            changed[key] = payload
    for key, value in switches:
        setattr(track, key, value)
        changed[key] = bool(getattr(track, key))
    return {"track": _track_ref_payload(kind, index, track), "changed": changed}


def insert_device(song, params):
    kind, index, track = resolve_track(song, _required(params, "track"))
    device_name = str(_required(params, "device_name"))
    new_name = _new_name(params, "device") if params.get("name") is not None else None
    # Check what can be checked without the device before inserting it, so a
    # malformed value changes nothing at all (issue #44).
    requested = _check_parameter_settings(params.get("parameters"))
    position = params.get("index")
    insert = getattr(track, "insert_device", None)
    if not callable(insert):
        raise NotSupported(
            "Track.insert_device is unavailable; it needs Live 12.3 or later",
            "Update Live to 12.3 or later, or add the device in Live yourself.",
        )
    devices_before = _tuple(track.devices)
    count_before = len(devices_before)
    if position is None:
        position = count_before
    position = int(position)
    if position < 0 or position > count_before:
        raise InvalidValue(
            f"device index {position} is out of range for '{_str(track.name)}' "
            f"(0..{count_before})",
            "Leave index out to add the device at the end of the chain.",
        )
    try:
        insert(device_name, position)
    except Exception as exc:
        raise NotFound(
            f"Live could not insert '{device_name}': {exc}",
            "Use the name of one of Live's own devices as its browser shows it, for example "
            "'EQ Eight' or 'Utility'. For presets, racks, samples and third-party plugins, "
            "find the item with browse_library and use load_browser_item.",
        ) from exc
    devices = _tuple(track.devices)
    if len(devices) != count_before + 1:
        raise LiveOpsError(f"Live did not report a new device after inserting '{device_name}'")
    # Live may place the device elsewhere (device order rules on MIDI tracks),
    # so find it by Live identity rather than trusting the requested position.
    new_positions = [
        i
        for i, device in enumerate(devices)
        if not any(_same(device, old) for old in devices_before)
    ]
    if len(new_positions) == 1:
        position = new_positions[0]
    device = devices[position]
    changed = []
    try:
        # Parameter names only exist on the inserted device. Resolve them all
        # before writing any value, so a wrong name fails before a parameter
        # changes. Values are resolved and set in the order given, since one
        # parameter's display can depend on another (a sync switch).
        targets = [(resolve_parameter(device, ref), value) for ref, value in requested]
        if new_name is not None:
            # Device.name is read/write (Cycling '74 LOM docs, Device).
            device.name = new_name
        for parameter, value in targets:
            reading = set_parameter_value(parameter, value)
            payload = _param_payload(parameter)
            payload["read_as"] = reading["read_as"]
            if reading["note"]:
                payload["note"] = reading["note"]
            changed.append(payload)
    except Exception as exc:
        # Leave the track as it was rather than with a half-configured device.
        # The Live API cannot drop an undo step (Song has begin_undo_step,
        # end_undo_step and undo, Cycling '74 LOM docs), and pressing undo
        # here could reach the musician's own edits, so the insert-and-delete
        # stays in Undo History as a step that changes nothing.
        delete = getattr(track, "delete_device", None)
        if callable(delete):
            try:
                delete(position)
            except Exception as delete_exc:
                raise LiveOpsError(
                    f"{exc}. Removing the new '{device_name}' then failed too "
                    f"({delete_exc}), so it was NOT removed: it is still on "
                    f"'{_str(track.name)}' at position {position}, possibly half set up.",
                    "Check the device in Live, and delete it or press Undo yourself.",
                ) from exc
            message = (
                f"{exc}. The new '{device_name}' was removed again; Live may still list "
                "this as an undo step that changes nothing."
            )
            if isinstance(exc, LiveOpsError):
                raise type(exc)(message, _insert_hint(exc)) from exc
            raise LiveOpsError(message) from exc
        raise
    return {
        "track": _track_ref_payload(kind, index, track),
        "device": _device_payload(device, position, False, track, position),
        "parameters_set": changed,
    }


def _check_parameter_settings(settings):
    """Check ``insert_device``'s ``parameters`` without a device; return its items."""

    if settings is None:
        return []
    if not isinstance(settings, dict):
        raise InvalidValue(
            "insert_device 'parameters' must be an object of parameter name to value, "
            'such as {"Gain": "-3 dB"}'
        )
    for ref, value in settings.items():
        if not isinstance(ref, (str, int)) or isinstance(ref, bool) or not str(ref).strip():
            raise InvalidValue(f"parameter name {ref!r} in 'parameters' is not a name or index")
        check_value_shape(value, str(ref))
    return list(settings.items())


def _insert_hint(exc):
    hint = getattr(exc, "hint", None)
    extra = (
        "Parameter names, options and display text can only be checked once the device "
        "is in the Set: insert it without parameters, read them with list_devices, then "
        "use set_device_parameter."
    )
    return f"{hint} {extra}" if hint else extra


def create_return_track(song, params):
    """Add a return track at the end (``Song.create_return_track``). Additive."""

    create = getattr(song, "create_return_track", None)
    if not callable(create):
        raise NotSupported(
            "this version of Live cannot create return tracks from a script",
            "Add the return track in Live yourself (Create > Insert Return Track).",
        )
    before = len(_tuple(song.return_tracks))
    create()
    returns = _tuple(song.return_tracks)
    if len(returns) != before + 1:
        raise LiveOpsError("Live did not add a return track")
    index = len(returns) - 1
    track = returns[index]
    if params.get("name") is not None:
        track.name = _without_return_prefix(str(params["name"]), index)
    if params.get("color") is not None:
        track.color = _parse_color(params["color"])
    return {
        "track": _track_ref_payload("return", index, track),
        "letter": chr(ord("A") + index) if index < 26 else None,
        "color": _hex_color(_get(track, "color")),
        "note": "Every track now has a send to this return; check send levels before playing.",
    }


TRACK_KINDS = {"midi": "create_midi_track", "audio": "create_audio_track"}


def create_track(song, params):
    """Add a MIDI or audio track. Additive.

    Uses ``Song.create_midi_track(index)`` / ``Song.create_audio_track(index)``
    (Cycling '74 LOM docs, Song: the index must be 0..len(song.tracks), and -1
    adds the track at the end). Group tracks are out of scope. If naming or
    colouring the new track fails, it is deleted again with
    ``Song.delete_track`` so the Set is left as it was.
    """

    kind = str(_required(params, "kind")).strip().lower()
    if kind not in TRACK_KINDS:
        raise InvalidValue(f"track kind must be 'midi' or 'audio', got '{params['kind']}'")
    name = _new_name(params, "track") if params.get("name") is not None else None
    color = _parse_color(params["color"]) if params.get("color") is not None else None
    color_index = params.get("color_index")
    if color_index is not None and (
        isinstance(color_index, bool) or not isinstance(color_index, int)
    ):
        raise InvalidValue(f"color_index must be a whole number, got '{color_index}'")
    create = getattr(song, TRACK_KINDS[kind], None)
    if not callable(create):
        raise NotSupported(
            f"this version of Live cannot create {kind} tracks from a script",
            "Add the track in Live yourself (Create > Insert MIDI Track or Insert Audio Track).",
        )
    tracks_before = _tuple(song.tracks)
    count_before = len(tracks_before)
    index = params.get("index")
    index = -1 if index is None else index
    if isinstance(index, bool) or not isinstance(index, int) or not -1 <= index <= count_before:
        raise InvalidValue(
            f"track index {index} is out of range (0..{count_before}, or -1 for the end)",
            "Leave index out to add the track after the last one.",
        )
    try:
        create(index)
    except Exception as exc:
        raise LiveOpsError(f"Live could not create a new {kind} track: {exc}") from exc
    tracks = _tuple(song.tracks)
    if len(tracks) != count_before + 1:
        raise LiveOpsError(f"Live did not report a new track after creating one ({kind})")
    # Find the new track by Live identity rather than trusting the index.
    new_positions = [
        i for i, track in enumerate(tracks) if not any(_same(track, old) for old in tracks_before)
    ]
    if len(new_positions) == 1:
        position = new_positions[0]
    else:
        position = count_before if index == -1 else index
    track = tracks[position]
    try:
        if name is not None:
            track.name = name
        if color_index is not None:
            track.color_index = color_index
        if color is not None:
            track.color = color
    except Exception as exc:
        # Leave the Set as it was rather than with a half-set-up track.
        delete = getattr(song, "delete_track", None)
        if callable(delete):
            delete(position)
            raise LiveOpsError(
                f"could not set up the new {kind} track: {exc}. It was removed again; Live "
                "may still list this as an undo step that changes nothing."
            ) from exc
        raise
    return_names = [_str(t.name) for t in _tuple(song.return_tracks)]
    result = {
        "track": _compact_track_payload(track, "track", position, return_names),
        "track_type": kind,
    }
    if position < len(tracks) - 1:
        result["note"] = (
            f"Tracks from index {position + 1} on moved down by one; use list_tracks "
            "before referring to them by index."
        )
    return result


def delete_device(song, params, target=None):
    """Delete a device. Destructive: without ``confirm=true`` it only previews.

    ``target`` is set by ``batch``: the device resolved before the batch ran,
    so earlier deletes in the same batch cannot shift which device an index
    or name points at.
    """

    if target is None:
        target = _resolve_delete_target(song, params)
    kind, index, track, path, device, owner = target
    device_index = _current_index(owner, device, path)
    preview = {
        "track": _track_ref_payload(kind, index, track),
        "device": {
            "index": device_index,
            "name": _str(device.name),
            "path": path,
            "class_name": _str(_get(device, "class_name", "")),
            "parameters": {
                _str(p.name): _shown(p) for p in _tuple(_get(device, "parameters", ()))
            },
        },
    }
    if params.get("confirm") is not True:
        return {
            "deleted": False,
            "would_delete": preview,
            "hint": "Nothing was changed. Call again with confirm=true to delete this device.",
        }
    remove = getattr(owner, "delete_device", None)
    if not callable(remove):
        raise NotSupported(
            f"Live cannot delete devices inside '{_str(owner.name)}' from a script",
            "Delete it in Live yourself, or turn it off with its Device On parameter.",
        )
    remove(device_index)
    return {"deleted": True, **preview, "undo": "Live's Undo restores the device and settings."}


def _resolve_delete_target(song, params):
    kind, index, track = resolve_track(song, _required(params, "track"))
    path, _device_index, device, owner = resolve_device_path(track, _required(params, "device"))
    return kind, index, track, path, device, owner


def _current_index(owner, device, path):
    for position, candidate in enumerate(_tuple(owner.devices)):
        if _same(candidate, device):
            return position
    raise NotFound(
        f"device '{path}' is no longer there (was it deleted earlier in this batch?)",
        DEVICE_HINT,
    )


def batch(song, params):
    """Run several operations. With ``atomic`` (default) they share one undo
    step. With ``atomic=false`` each gets its own step, but only when each
    runs in its own main-thread callback: in Live 12.4.16, parameter changes
    made in one callback merged into one undo step even across separate
    ``begin_undo_step``/``end_undo_step`` pairs (2026-11-03 run, issue #26).
    The bridge therefore runs a per-operation batch through ``prepare_batch``
    and ``run_batch_operation``, one callback each; this single-callback
    path is the fallback when no scheduler is available.
    """

    plan = prepare_batch(song, params)
    results = []
    if plan["atomic"]:
        grouped = plan["summary"]["grouped_undo"]
        if grouped:
            song.begin_undo_step()
        try:
            for position in range(len(plan["operations"])):
                try:
                    results.append(_run_planned(song, plan, position))
                except Exception as exc:
                    return batch_failure(plan, results, position, exc)
        finally:
            if grouped:
                song.end_undo_step()
        return batch_success(plan, results)

    for position in range(len(plan["operations"])):
        try:
            results.append(run_batch_operation(song, plan, position))
        except Exception as exc:
            return batch_failure(plan, results, position, exc)
    return batch_success(plan, results)


def prepare_batch(song, params):
    """Check a batch and pin its delete targets before anything changes.

    Returns a plan for ``run_batch_operation``. Raises ``LiveOpsError`` and
    changes nothing when the batch is malformed.
    """

    operations = _required(params, "operations")
    if not isinstance(operations, list) or not operations:
        raise InvalidValue("batch operations must be a non-empty list")
    for position, operation in enumerate(operations):
        method = operation.get("method") if isinstance(operation, dict) else None
        if method not in BATCHABLE_METHODS:
            raise LiveOpsError(
                f"operation {position} has unsupported method '{method}'; "
                f"allowed: {', '.join(BATCHABLE_METHODS)}"
            )

    # Value shapes need no Live object, so a malformed value rejects the whole
    # batch before anything changes.
    for position, operation in enumerate(operations):
        operation_params = operation.get("params", {})
        try:
            if not isinstance(operation_params, dict):
                continue
            if operation["method"] == "ableton.set_device_parameter":
                if "value" in operation_params:
                    label = str(operation_params.get("parameter"))
                    check_value_shape(operation_params["value"], label)
            elif operation["method"] == "ableton.insert_device":
                _check_parameter_settings(operation_params.get("parameters"))
            elif operation["method"] == "ableton.set_mixer":
                _check_mixer_values(operation_params)
            elif operation["method"] == "ableton.set_clip_gain":
                if "gain_db" in operation_params:
                    _gain_db_target(operation_params["gain_db"])
            elif operation["method"] == "ableton.set_clip_color":
                _check_clip_color_params(operation_params)
            elif operation["method"] == "ableton.set_clip_name":
                _check_clip_name(operation_params)
            elif operation["method"] == "ableton.create_midi_clip":
                clip_length = None
                if "start_beats" in operation_params:
                    _number(operation_params["start_beats"], "start_beats", minimum=0.0)
                if "length_beats" in operation_params:
                    clip_length = _number(
                        operation_params["length_beats"],
                        "length_beats",
                        above=0.0,
                        maximum=MAX_MIDI_CLIP_BEATS,
                    )
                if operation_params.get("notes") is not None:
                    _check_notes(operation_params["notes"], clip_length)
            elif operation["method"] == "ableton.set_track_input":
                _required(operation_params, "track")
                _check_track_input_params(operation_params)
            elif operation["method"] == "ableton.write_clip_notes":
                if "notes" in operation_params:
                    _check_notes(operation_params["notes"])
                if operation_params.get("mode", "add") not in ("add", "replace"):
                    raise InvalidValue(
                        f"mode must be 'add' or 'replace', got {operation_params['mode']!r}"
                    )
                if "confirm" in operation_params and not isinstance(
                    operation_params["confirm"], bool
                ):
                    raise InvalidValue("confirm must be true or false")
        except LiveOpsError as exc:
            raise type(exc)(f"operation {position}: {exc}; nothing was changed", exc.hint) from exc

    # Deletes are checked and resolved before anything runs: an unconfirmed
    # delete rejects the whole batch (rather than "completing" as a preview),
    # and each target is pinned to the device the caller saw, so deleting
    # index 0 does not make a later "index 1" point at a different device.
    delete_targets = {}
    for position, operation in enumerate(operations):
        if operation["method"] != "ableton.delete_device":
            continue
        operation_params = operation.get("params", {})
        if operation_params.get("confirm") is not True:
            raise NeedsConfirmation(
                f"operation {position} (ableton.delete_device) needs \"confirm\": true "
                "inside a batch; nothing was changed"
            )
        try:
            delete_targets[position] = _resolve_delete_target(song, operation_params)
        except LiveOpsError as exc:
            # Keep the kind and hint of the underlying error.
            wrapped = type(exc)(f"operation {position}: {exc}; nothing was changed", exc.hint)
            raise wrapped from exc

    # Arming a track starts recording if Live is already recording, and inside
    # a batch that state can change between operations, so every arm=true
    # carries its own confirm.
    for position, operation in enumerate(operations):
        operation_params = operation.get("params", {})
        if (
            operation["method"] == "ableton.set_track_input"
            and isinstance(operation_params, dict)
            and operation_params.get("arm") is True
            and operation_params.get("confirm") is not True
        ):
            raise NeedsConfirmation(
                f'operation {position} (ableton.set_track_input) with "arm": true needs '
                '"confirm": true inside a batch; nothing was changed'
            )

    # A replace removes notes the caller may not have seen, and inside a batch
    # there is no preview, so it must carry its own confirm like a delete.
    for position, operation in enumerate(operations):
        operation_params = operation.get("params", {})
        if (
            operation["method"] == "ableton.write_clip_notes"
            and isinstance(operation_params, dict)
            and operation_params.get("mode") == "replace"
            and operation_params.get("confirm") is not True
        ):
            raise NeedsConfirmation(
                f"operation {position} (ableton.write_clip_notes) with mode \"replace\" needs "
                "\"confirm\": true inside a batch; nothing was changed"
            )

    atomic = params.get("atomic", True)
    if not isinstance(atomic, bool):
        raise InvalidValue("batch 'atomic' must be true or false")
    grouped_undo = callable(getattr(song, "begin_undo_step", None)) and callable(
        getattr(song, "end_undo_step", None)
    )
    if not grouped_undo:
        undo_steps = "none"
    elif not atomic:
        undo_steps = "per_operation"
    else:
        # Live keeps parameter value changes as a separate undo step from other
        # changes, even inside one begin/end pair (Live 12.4.16 run on
        # 2026-11-03, issue #26; confirmed in 12.4.17 on 2026-12-16, where an
        # insert_device plus set_device_parameter batch needed two Undos). A
        # batch of only one kind is one step.
        has_parameter = any(_changes_parameter_values(op) for op in operations)
        has_other = any(not _is_parameter_only(op) for op in operations)
        undo_steps = "two" if has_parameter and has_other else "one"
    return {
        "operations": operations,
        "delete_targets": delete_targets,
        "atomic": atomic,
        "summary": {"grouped_undo": grouped_undo, "undo_steps": undo_steps},
    }


_PARAMETER_ONLY_METHODS = ("ableton.set_device_parameter", "ableton.set_mixer")


def _changes_parameter_values(operation):
    """True if the operation writes parameter values (a separate Live undo step)."""

    if operation["method"] in _PARAMETER_ONLY_METHODS:
        return True
    if operation["method"] == "ableton.insert_device":
        operation_params = operation.get("params", {})
        return isinstance(operation_params, dict) and bool(operation_params.get("parameters"))
    return False


def _is_parameter_only(operation):
    """True if the operation changes nothing but parameter values."""

    return operation["method"] in _PARAMETER_ONLY_METHODS


def run_batch_operation(song, plan, position):
    """Run one operation of a per-operation plan as its own undo step."""

    return _in_undo_step(song, lambda: _run_planned(song, plan, position))


def _run_planned(song, plan, position):
    operation = plan["operations"][position]
    operation_params = operation.get("params", {})
    if position in plan["delete_targets"]:
        return delete_device(song, operation_params, plan["delete_targets"][position])
    return _HANDLERS[operation["method"]](song, operation_params)


def batch_success(plan, results):
    return {"completed": results, "failed": None, **plan["summary"]}


def batch_failure(plan, results, position, exc):
    summary = plan["summary"]
    failure = {
        "completed": results,
        "failed": {
            "index": position,
            "operation": plan["operations"][position],
            "error": str(exc),
            **_error_fields(exc),
        },
        **summary,
    }
    if summary["undo_steps"] == "per_operation":
        failure["note"] = (
            "Each completed operation is one undo step. If the failed one had started "
            "changing the Set it was put back, but Live may still count it as a step."
        )
    return failure


def _error_fields(exc):
    fields = {"code": getattr(exc, "code", "live_error")}
    hint = getattr(exc, "hint", None)
    if hint:
        fields["hint"] = hint
    return fields


MAX_UNDO_COUNT = 20


def undo(song, params):
    """Run Live's Undo ``count`` times (default 1; above 1 needs ``confirm``).
    Stops early when Live has nothing left to undo, and reports how many
    steps were undone."""

    count = params.get("count", 1)
    if isinstance(count, bool) or not isinstance(count, int) or not 1 <= count <= MAX_UNDO_COUNT:
        raise InvalidValue(f"undo count must be an integer from 1 to {MAX_UNDO_COUNT}")
    if count > 1 and params.get("confirm") is not True:
        raise NeedsConfirmation(
            f"undoing {count} steps needs \"confirm\": true; Live's undo history also holds "
            "the user's own edits. Nothing was changed."
        )
    undone = 0
    while undone < count and bool(getattr(song, "can_undo", True)):
        song.undo()
        undone += 1
    if undone == 0:
        raise LiveOpsError("Live has nothing to undo")
    result = {"undone": True, "steps": undone}
    if undone < count:
        result["note"] = f"Live had only {undone} step(s) to undo."
    return result


# Meters (issue #45) ---------------------------------------------------------
#
# ableton.read_levels samples track output meters over a window of seconds.
# It is the first realtime read: it takes wall-clock time and its answer
# depends on what is playing, but it never changes the Set or the transport.
# The bridge (bridge_server._run_level_read) calls prepare_level_read once,
# then LevelWindow.sample on each of Live's timer ticks, all on the main
# thread. Nothing here sleeps or loops over time.
#
# Live Object Model properties used (Cycling '74 LOM docs, Track and Song;
# wording recalled from the docs, not re-checked against them for this change,
# and not yet run in Live):
# - Track.output_meter_left / output_meter_right: momentary peak of each
#   output channel, 0.0..1.0. Audio output only.
# - Track.output_meter_level: hold peak of the output meter, 0.0..1.0; for
#   audio, the louder channel. Also set for MIDI tracks (a MIDI meter).
# - Track.has_audio_output: whether the track outputs audio.
# - Song.is_playing: whether the transport runs.
# These are meter positions, not dBFS. How Live maps a position to dB is not
# documented, so no dB value is reported.

LEVEL_MIN_SECONDS = 0.5
LEVEL_MAX_SECONDS = 10.0
LEVEL_DEFAULT_SECONDS = 4.0
MAX_LEVEL_TRACKS = 16
# Upper bound on samples per window whatever Live's tick rate, so a read
# always ends. At the ~10 ticks a second Live is said to run (a guess: it is
# community knowledge, not in the LOM docs) a 10 s window takes ~100.
MAX_LEVEL_SAMPLES = 400
LEVEL_SCALE = "live_meter_position_0_to_1"
LEVEL_SCALE_NOTE = (
    "Values are Live meter positions from 0.0 (silence) to 1.0, read from "
    "Track.output_meter_left/right/level. They are not dBFS and the mapping to dB is "
    "not documented, so compare tracks with each other rather than reading them as dB."
)


class TransportStopped(LiveOpsError):
    code = "transport_stopped"
    hint = (
        "Start playback in Live (or ask the musician to), then read levels again. "
        "read_levels never starts or stops the transport."
    )


def prepare_level_read(song, params):
    """Check a read_levels request and pin its tracks. Changes nothing.

    Raises ``TransportStopped`` when the transport is not playing, so a read
    never returns a window of zeros as if the tracks were silent.
    """

    seconds = _level_seconds(params.get("seconds", LEVEL_DEFAULT_SECONDS))
    targets = _level_targets(song, params)
    if not bool(_get(song, "is_playing", False)):
        raise TransportStopped(
            "Live's transport is not playing, so the meters show no playback level; "
            "nothing was read"
        )
    return {"seconds": seconds, "targets": targets}


def _level_seconds(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise InvalidValue(f"seconds must be a number, got '{value}'")
    if not LEVEL_MIN_SECONDS <= value <= LEVEL_MAX_SECONDS:
        raise InvalidValue(
            f"seconds must be from {LEVEL_MIN_SECONDS} to {LEVEL_MAX_SECONDS}, got {value}"
        )
    return float(value)


def _flag(params, key):
    value = params.get(key, False)
    if not isinstance(value, bool):
        raise InvalidValue(f"'{key}' must be true or false")
    return value


def _level_targets(song, params):
    refs = params.get("tracks")
    if refs is None:
        targets = [("track", i, t) for i, t in enumerate(_tuple(song.tracks))]
    elif isinstance(refs, list):
        targets = [resolve_track(song, ref) for ref in refs]
    else:
        raise InvalidValue("tracks must be a list of track names or indexes")
    if _flag(params, "include_returns"):
        targets.extend(("return", i, t) for i, t in enumerate(_tuple(song.return_tracks)))
    if _flag(params, "include_main"):
        targets.append(("master", 0, song.master_track))
    unique = []
    seen = set()
    for kind, index, track in targets:
        if (kind, index) not in seen:
            seen.add((kind, index))
            unique.append((kind, index, track))
    if not unique:
        raise InvalidValue("no tracks to read", TRACK_HINT)
    if len(unique) > MAX_LEVEL_TRACKS:
        raise InvalidValue(
            f"read_levels reads at most {MAX_LEVEL_TRACKS} tracks at once, got {len(unique)}",
            "Name the tracks to read in 'tracks', or read them in groups.",
        )
    return unique


def _meter_value(track, name):
    value = _get(track, name)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    value = float(value)
    return value if math.isfinite(value) and value >= 0.0 else None


class _MeterStats:
    def __init__(self, kind, index, track):
        self.track = track
        self.ref = _track_ref_payload(kind, index, track)
        # Main and return tracks always output audio; MIDI tracks without an
        # instrument report has_audio_output False (LOM, recalled).
        self.audio = kind != "track" or bool(_get(track, "has_audio_output", True))
        self.samples = 0
        self.missing = 0
        self.peak = 0.0
        self.peak_left = None
        self.peak_right = None
        self.hold_peak = None
        self.sum_squares = 0.0

    def add(self):
        track = self.track
        left = _meter_value(track, "output_meter_left") if self.audio else None
        right = _meter_value(track, "output_meter_right") if self.audio else None
        level = _meter_value(track, "output_meter_level")
        channels = [value for value in (left, right) if value is not None]
        momentary = max(channels) if channels else level
        if momentary is None:
            # A track deleted mid-window, or a meter this Live does not have.
            self.missing += 1
            return
        self.samples += 1
        self.peak = max(self.peak, momentary)
        self.sum_squares += momentary * momentary
        if left is not None:
            self.peak_left = max(self.peak_left or 0.0, left)
        if right is not None:
            self.peak_right = max(self.peak_right or 0.0, right)
        if level is not None:
            self.hold_peak = max(self.hold_peak or 0.0, level)

    def payload(self):
        rms = math.sqrt(self.sum_squares / self.samples) if self.samples else None
        payload = {
            **self.ref,
            "meter": "audio" if self.audio else "midi",
            "peak": _round(self.peak) if self.samples else None,
            "rms_of_samples": _round(rms),
            "sample_count": self.samples,
        }
        if self.audio:
            payload["peak_left"] = _round(self.peak_left)
            payload["peak_right"] = _round(self.peak_right)
        payload["hold_peak"] = _round(self.hold_peak)
        if self.missing:
            payload["missing_samples"] = self.missing
        return payload


def _round(value):
    return None if value is None else round(value, 4)


class LevelWindow:
    """One read_levels window: meter samples taken on Live's timer ticks.

    ``sample`` runs on Live's main thread, once per tick, and returns True
    when the window is over: its time is up, the sample cap is reached, or
    the transport stopped. ``now`` is a monotonic clock reading in seconds.
    """

    def __init__(self, plan, now):
        self.seconds = plan["seconds"]
        self.started = now
        self.elapsed = 0.0
        self.samples = 0
        self.stopped_early = False
        self._stats = [_MeterStats(*target) for target in plan["targets"]]

    def sample(self, song, now):
        self.elapsed = max(0.0, now - self.started)
        if not bool(_get(song, "is_playing", False)):
            self.stopped_early = True
            return True
        for stats in self._stats:
            stats.add()
        self.samples += 1
        return self.elapsed >= self.seconds or self.samples >= MAX_LEVEL_SAMPLES

    def result(self, tick_delay=None):
        tracks = [stats.payload() for stats in self._stats]
        warnings = []
        if self.stopped_early:
            warnings.append(
                f"The transport stopped after {self.elapsed:.1f} s of the "
                f"{self.seconds:g} s window; values cover only the part that played."
            )
        elif self.samples < 2 * self.seconds:
            # Live's timer normally ticks several times a second; far fewer
            # samples means ticks stalled or were skipped (Live was busy).
            warnings.append(
                f"Only {self.samples} meter samples were taken in the {self.seconds:g} s "
                "window, so Live skipped ticks and short peaks may be missing. Read again "
                "if the values look low."
            )
        audio = [t for t in tracks if t["sample_count"] and t["meter"] != "midi"]
        silent = [t["name"] for t in tracks if t["sample_count"] and t["peak"] == 0.0
                  and t["hold_peak"] == 0.0]
        if silent:
            warnings.append(
                "Meters read 0.0 for the whole window on: " + ", ".join(silent)
                + ". They may be muted, have no clip playing here, or be routed elsewhere."
            )
        # A short hit can fall between ticks and show only in the hold meter
        # (a one-shot clap in Live 12.4.16, 2026-11-08).
        held_only = [t["name"] for t in audio if t["peak"] == 0.0 and t["hold_peak"] > 0.0]
        if held_only:
            warnings.append(
                "Only the hold meter (hold_peak) caught a level on: " + ", ".join(held_only)
                + ". Short sounds there fell between samples, so peak and rms_of_samples "
                "read 0.0; use hold_peak for them."
            )
        unreadable = [t["name"] for t in tracks if t["sample_count"] == 0]
        if unreadable:
            warnings.append("No meter values could be read for: " + ", ".join(unreadable))
        midi = [t["name"] for t in tracks if t["meter"] == "midi"]
        if midi:
            warnings.append(
                "These tracks have no audio output, so their meter shows MIDI activity, "
                "not audio level: " + ", ".join(midi)
            )
        window = {
            "requested_seconds": self.seconds,
            "elapsed_seconds": round(self.elapsed, 3),
            "samples": self.samples,
            "stopped_early": self.stopped_early,
        }
        if tick_delay is not None:
            window["tick_delay"] = tick_delay
        return {
            "scale": LEVEL_SCALE,
            "scale_note": LEVEL_SCALE_NOTE,
            "transport_playing": not self.stopped_early,
            "window": window,
            "tracks": tracks,
            "warnings": warnings,
        }


# Lookup -------------------------------------------------------------------


def resolve_track(song, ref):
    """Return ``(kind, index, track)`` for a track reference."""

    tracks = _tuple(song.tracks)
    returns = _tuple(song.return_tracks)
    if isinstance(ref, bool):
        raise LiveOpsError("track reference must be an index or a name")
    if isinstance(ref, int):
        if 0 <= ref < len(tracks):
            return ("track", ref, tracks[ref])
        raise NotFound(f"track index {ref} is out of range (0..{len(tracks) - 1})", TRACK_HINT)
    text = str(ref).strip()
    lowered = text.lower()
    candidates = _all_tracks(song)

    # A real track name wins over the shorthand forms below, so tracks named
    # "808" or "A" stay reachable.
    exact = [item for item in candidates if _str(item[2].name) == text]
    if len(exact) == 1:
        return exact[0]
    if lowered in ("master", "main"):
        return ("master", 0, song.master_track)
    if lowered.startswith("return:"):
        return_index = _int_or_error(text.split(":", 1)[1], "return index")
        if 0 <= return_index < len(returns):
            return ("return", return_index, returns[return_index])
        raise NotFound(f"return index {return_index} is out of range", TRACK_HINT)
    if len(text) == 1 and text.isalpha() and text.upper() < chr(ord("A") + len(returns)):
        return_index = ord(text.upper()) - ord("A")
        return ("return", return_index, returns[return_index])
    if text.isdigit():
        return resolve_track(song, int(text))

    for matcher in (lambda name: name == text, lambda name: name.lower() == lowered):
        matches = [item for item in candidates if matcher(_str(item[2].name))]
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            raise LiveOpsError(
                f"track name '{text}' is ambiguous; use an index: "
                + ", ".join(f"{kind}:{index}" for kind, index, _ in matches)
            )
    names = ", ".join(_str(item[2].name) for item in candidates)
    raise NotFound(f"no track named '{text}'. Tracks: {names}", TRACK_HINT)


def resolve_device(track, ref):
    devices = _tuple(track.devices)
    if isinstance(ref, int) and not isinstance(ref, bool):
        if 0 <= ref < len(devices):
            return ref, devices[ref]
        raise NotFound(
            f"device index {ref} is out of range on '{_str(track.name)}' ({len(devices)} devices)",
            DEVICE_HINT,
        )
    text = str(ref)
    # "#N" always means index N, even if a device is named "#N" (issue #24).
    if re.fullmatch(r"#\d+", text.strip()):
        return resolve_device(track, int(text.strip()[1:]))
    for matcher in (lambda d: _str(d.name) == text, lambda d: _str(d.name).lower() == text.lower()):
        matches = [(i, d) for i, d in enumerate(devices) if matcher(d)]
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            raise LiveOpsError(
                f"device name '{text}' is ambiguous on '{_str(track.name)}'; use an index: "
                + ", ".join(str(i) for i, _ in matches)
            )
    if text.strip().isdigit():
        return resolve_device(track, int(text))
    names = ", ".join(_str(d.name) for d in devices) or "(none)"
    raise NotFound(
        f"no device named '{text}' on '{_str(track.name)}'. Devices: {names}", DEVICE_HINT
    )


def resolve_device_path(track, ref, _render=True):
    """Resolve a device anywhere on a track. Returns ``(path, index, device, owner)``.

    ``ref`` is an index, a top-level device name, or a path through racks:
    ``"Instrument Rack/Piano/Reverb"`` (rack / chain / device, repeated for
    nested racks) or ``"Drum Rack/returns/0/Limiter"`` for a Drum Rack return
    chain. Names or indexes work for every segment. A top-level device whose
    whole name matches wins, so names containing "/" still work. ``owner`` is
    the track or chain holding the device; ``index`` is its position there.
    ``path`` is how list_devices would print it, or None if no printable
    path resolves back to this device (see ``_printable_path``).
    Uses RackDevice.chains, RackDevice.return_chains, and Chain.devices from
    the Live Object Model (issue #17; return chains confirmed in Live 12.4.16).
    """

    if isinstance(ref, int) or "/" not in str(ref) or _has_device_named(track, str(ref)):
        index, device = resolve_device(track, ref)
        path = _printable_path(track, index, [], device) if _render else None
        return path, index, device, track
    segments = [part.strip() for part in str(ref).split("/")]
    if any(not part for part in segments):
        raise InvalidValue(f"device path '{ref}' has an empty part", DEVICE_HINT)
    index, device = resolve_device(track, segments[0])
    top_index = index
    path = [_str(device.name)]  # for error messages only
    tail = []
    owner = track
    rest = segments[1:]
    while rest:
        if not bool(_get(device, "can_have_chains", False)):
            raise NotFound(
                f"'{'/'.join(path)}' is not a Rack, so it has no chain '{rest[0]}'", DEVICE_HINT
            )
        if rest[0].lower() == "returns":
            chains = _tuple(_get(device, "return_chains", ()))
            label = "return chain"
            path.append("returns")
            tail.append("returns")
            rest = rest[1:]
            if not rest:
                raise InvalidValue(
                    f"device path '{ref}' needs a return chain after 'returns'", DEVICE_HINT
                )
        else:
            chains = _tuple(_get(device, "chains", ()))
            label = "chain"
        chain_index, chain = _pick(chains, rest[0], label, "/".join(path))
        path.append(_str(chain.name))
        tail.append(_path_segment(chains, chain_index))
        if len(rest) < 2:
            raise InvalidValue(
                f"device path '{ref}' ends at a chain; add a device name", DEVICE_HINT
            )
        chain_devices = _tuple(chain.devices)
        index, device = _pick(chain_devices, rest[1], "device", "/".join(path))
        path.append(_str(device.name))
        tail.append(_path_segment(chain_devices, index))
        owner = chain
        rest = rest[2:]
    printed = _printable_path(track, top_index, tail, device) if _render else None
    return printed, index, device, owner


def _path_segment(items, position):
    """The text for one part of a device path that resolves back to ``items[position]``.

    The name is used when it picks this item unambiguously; otherwise the
    index is (issue #24: two Drum Rack chains both named "Guiro Short").
    Names that would be read as something else also get the index: digits
    (read as an index), "returns" (the return-chain marker), names with "/"
    (the separator), and names with surrounding spaces (segments are
    stripped).
    """

    name = _str(items[position].name)
    exact = sum(1 for item in items if _str(item.name) == name)
    if (
        exact == 1
        and name
        and name == name.strip()
        and not name.isdigit()
        and "/" not in name
        and name.lower() != "returns"
    ):
        return name
    return str(position)


def _printable_path(track, top_index, tail, device):
    """A path that resolves back to ``device``, or None if none does.

    ``tail`` holds the segments below the top-level device; ``_path_segment``
    makes those unambiguous on its own, because chain and chain-device
    lookups read digits as an index first. Top-level lookups try a whole
    device name before splitting on "/", then names, then digits, so the top
    segment is the device's name if that is unique, else ``N`` if no device
    is named "N", else ``#N``, which ``resolve_device`` always reads as an
    index. A candidate is skipped if the whole path equals some top-level
    device's name, since that lookup would win (issue #24). These rules are
    checked without re-resolving, because list_devices runs on Live's main
    thread; tests resolve every printed path to check them.
    """

    devices = _tuple(track.devices)
    name = _str(devices[top_index].name)
    unique = sum(1 for d in devices if _str(d.name) == name) == 1
    candidates = []
    if (
        unique
        and name
        and name == name.strip()
        and (not tail or "/" not in name)
        and not re.fullmatch(r"#\d+", name)
    ):
        candidates.append(name)
    index_text = str(top_index)
    if not any(_str(d.name).strip() == index_text for d in devices):
        candidates.append(index_text)
    candidates.append(f"#{top_index}")
    for top in candidates:
        text = "/".join([top, *tail])
        if tail and _has_device_named(track, text):
            continue
        return text
    return None


def _has_device_named(track, name):
    return any(_str(d.name).lower() == name.lower() for d in _tuple(track.devices))


def resolve_chain_path(track, ref):
    """Resolve a rack chain on a track from ``<rack path>/<chain>``.

    ``<rack path>`` is anything ``resolve_device_path`` accepts for the rack;
    ``<rack path>/returns/<chain>`` picks a Drum Rack return chain. The chain
    is a name or an index. Returns ``(rack_path, rack, chains, chain_index,
    chain, is_return_chain)``, where ``rack_path`` is the rack's printed path
    (None if none resolves back to it).

    "returns" before the last part is always the return-chain marker: chains
    and devices named "returns" are printed by index (``_path_segment``).
    """

    text = str(ref)
    if "/" not in text:
        raise InvalidValue(
            f"chain path '{ref}' needs a rack and a chain, such as 'Instrument Rack/Piano'",
            DEVICE_HINT,
        )
    head, chain_ref = text.rsplit("/", 1)
    returns = False
    if "/" in head and head.rsplit("/", 1)[1].strip().lower() == "returns":
        head = head.rsplit("/", 1)[0]
        returns = True
    if not head.strip() or not chain_ref.strip():
        raise InvalidValue(f"chain path '{ref}' has an empty part", DEVICE_HINT)
    rack_path, _index, rack, _owner = resolve_device_path(track, head)
    where = rack_path or _str(rack.name)
    if not bool(_get(rack, "can_have_chains", False)):
        raise NotFound(f"'{where}' is not a Rack, so it has no chains", DEVICE_HINT)
    chains = _tuple(_get(rack, "return_chains" if returns else "chains", ()))
    label = "return chain" if returns else "chain"
    chain_index, chain = _pick(chains, chain_ref, label, where)
    return rack_path, rack, chains, chain_index, chain, returns


def _chain_path(rack_path, returns, chains, chain_index):
    """How list_devices prints a chain's place: the rack's path plus the chain."""

    if rack_path is None:
        return None
    middle = "/returns" if returns else ""
    return f"{rack_path}{middle}/{_path_segment(chains, chain_index)}"


def _device_path_of(track, target):
    """The printed path of ``target`` on ``track`` as it is now, or None."""

    for top_index, device in enumerate(_tuple(track.devices)):
        if _same(device, target):
            return _printable_path(track, top_index, [], device)
        found, path = _find_in_chains(track, top_index, device, [], target)
        if found:
            return path
    return None


def _find_in_chains(track, top_index, rack, tail, target):
    if not bool(_get(rack, "can_have_chains", False)):
        return False, None
    for marker, attribute in (((), "chains"), (("returns",), "return_chains")):
        chains = _tuple(_get(rack, attribute, ()))
        for chain_index, chain in enumerate(chains):
            chain_tail = [*tail, *marker, _path_segment(chains, chain_index)]
            devices = _tuple(_get(chain, "devices", ()))
            for device_index, device in enumerate(devices):
                device_tail = [*chain_tail, _path_segment(devices, device_index)]
                if _same(device, target):
                    return True, _printable_path(track, top_index, device_tail, device)
                found, path = _find_in_chains(track, top_index, device, device_tail, target)
                if found:
                    return True, path
    return False, None


def _pick(items, ref, label, where):
    """Pick from a Live list by index or name (exact, then case-insensitive)."""

    text = str(ref).strip()
    if isinstance(ref, int) and not isinstance(ref, bool) or text.isdigit():
        position = int(text)
        if 0 <= position < len(items):
            return position, items[position]
    for matcher in (lambda n: n == text, lambda n: n.lower() == text.lower()):
        matches = [(i, item) for i, item in enumerate(items) if matcher(_str(item.name))]
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            raise LiveOpsError(
                f"{label} name '{text}' is ambiguous in '{where}'; use an index: "
                + ", ".join(str(i) for i, _ in matches)
            )
    names = ", ".join(f"{i}:{_str(item.name)}" for i, item in enumerate(items)) or "(none)"
    raise NotFound(f"no {label} '{text}' in '{where}'. Choices: {names}", DEVICE_HINT)


def resolve_clip(track, kind, ref):
    """Return ``(index, clip)`` for an arrangement clip on ``track``.

    ``ref`` is an index into list_clips (``3`` or ``"#3"``) or a clip name,
    exact first and then case-insensitive, which must be unique.
    """

    clips = _arrangement_clips(track, kind)
    where = _str(track.name)
    text = str(ref).strip()
    if re.fullmatch(r"#\d+", text):
        text = text[1:]
    if (isinstance(ref, int) and not isinstance(ref, bool)) or text.isdigit():
        position = int(text)
        if 0 <= position < len(clips):
            return position, clips[position]
        raise NotFound(
            f"clip index {position} is out of range on '{where}' ({len(clips)} clips)", CLIP_HINT
        )
    for matcher in (lambda n: n == text, lambda n: n.lower() == text.lower()):
        matches = [(i, clip) for i, clip in enumerate(clips) if matcher(_str(clip.name))]
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            raise LiveOpsError(
                f"clip name '{text}' is ambiguous on '{where}'; use an index: "
                + ", ".join(str(i) for i, _ in matches),
                CLIP_HINT,
            )
    names = ", ".join(f"{i}:{_str(clip.name)}" for i, clip in enumerate(clips)) or "(none)"
    raise NotFound(f"no arrangement clip '{text}' on '{where}'. Clips: {names}", CLIP_HINT)


def resolve_parameter(device, ref):
    parameters = _tuple(device.parameters)
    if isinstance(ref, int) and not isinstance(ref, bool):
        if 0 <= ref < len(parameters):
            return parameters[ref]
        raise NotFound(
            f"parameter index {ref} is out of range on '{_str(device.name)}'", DEVICE_HINT
        )
    lowered = str(ref).lower()
    aliases = PARAMETER_ALIASES.get(_str(_get(device, "class_name", "")), {})
    lowered = aliases.get(lowered, lowered).lower()
    for attribute in ("name", "original_name"):
        for parameter in parameters:
            if _str(_get(parameter, attribute, "")).lower() == lowered:
                return parameter
    if str(ref).strip().isdigit():
        return resolve_parameter(device, int(str(ref)))
    names = ", ".join(_str(p.name) for p in parameters)
    raise NotFound(
        f"no parameter '{ref}' on '{_str(device.name)}'. Parameters: {names}", DEVICE_HINT
    )


# Parameter values ---------------------------------------------------------
#
# What Live tells us about a parameter (Cycling '74 LOM docs, DeviceParameter):
# ``min``/``max``/``value`` are raw numbers, ``is_quantized`` marks stepped
# parameters, ``value_items`` lists their option names ("Only valid for
# quantized parameters"), and ``str_for_value(value)`` returns the display
# text for a raw value without setting it. Nothing in this section writes
# ``parameter.value``: a failed lookup changes nothing and leaves no undo step.
#
# Live 12.4.16 runs showed two gaps: some plugins' ``str_for_value`` returns
# the current value's text whatever it is given (issue #16), and some
# stepped native parameters (Glue Compressor Attack/Release/Ratio, Echo
# "L Synced") gave no options and failed display lookups (issue #44). Whether
# those report ``is_quantized`` and ``value_items`` is not known; the code
# below works either way, which is a guess until checked in Live.

# A quantized parameter without value_items lists the display text of each
# step as its options when it has at most this many steps.
MAX_LISTED_STEPS = 128
# A parameter that is not marked quantized but has a small integer raw range
# whose half steps show no new text is treated as stepped (a guess, issue #44).
MAX_GUESSED_STEPS = 64
# When looking for display text, every integer step of a range up to this
# size is sampled, along with EVEN_SAMPLES evenly spaced points.
MAX_SAMPLED_STEPS = 256
EVEN_SAMPLES = 33
# Lists of display texts in error messages are cut to this many entries.
MAX_LISTED_TEXTS = 24

RAW_VALUE_HINT = 'Send {"raw": <number>} to set a raw value exactly.'


def set_parameter_value(parameter, value):
    """Set ``value`` as ``resolve_value`` reads it and return that reading."""

    reading = resolve_value(parameter, value)
    parameter.value = reading["raw"]
    return reading


def check_value_shape(value, label):
    """Refuse a value that is not a number, a string or ``{"raw": number}``.

    Needs no Live object, so callers can check before changing anything.
    """

    if isinstance(value, dict):
        raw = value.get("raw")
        if (
            set(value) == {"raw"}
            and isinstance(raw, (int, float))
            and not isinstance(raw, bool)
            and math.isfinite(raw)
        ):
            return
        raise InvalidValue(
            f"value {value!r} for '{label}' is not understood; an object value must be "
            '{"raw": <number>}',
            RAW_VALUE_HINT,
        )
    if isinstance(value, bool) or isinstance(value, str):
        return
    if isinstance(value, (int, float)) and math.isfinite(value):
        return
    raise InvalidValue(
        f"value {value!r} for '{label}' must be a number, display text, or "
        '{"raw": <number>}',
        VALUE_HINT,
    )


def resolve_value(parameter, value, allow_clamp=True):
    """Work out the raw value that ``value`` means for ``parameter``.

    - ``{"raw": n}`` is the raw value ``n``.
    - A string is display text or an option name: ``"-6 dB"``, ``"1.00"``,
      ``"Auto"``, ``"1/8"``.
    - A bare number is read by ``_resolve_number`` (issue #43).

    Returns ``{"raw": float, "read_as": "raw" | "display", "note": str | None}``.
    Never writes the parameter.
    """

    name = _str(parameter.name)
    if not bool(_get(parameter, "is_enabled", True)):
        raise LiveOpsError(
            f"parameter '{name}' is not editable right now "
            "(it may be controlled by a macro or modulation)"
        )
    check_value_shape(value, name)
    low, high = float(parameter.min), float(parameter.max)
    if isinstance(value, dict):
        raw = float(value["raw"])
        _check_range(parameter, raw, low, high)
        return {"raw": raw, "read_as": "raw", "note": None}
    if isinstance(value, bool):
        value = float(value)
    if isinstance(value, (int, float)):
        return _resolve_number(parameter, float(value), low, high, allow_clamp=allow_clamp)
    text = str(value)
    raw = value_for_display(parameter, text, allow_clamp=allow_clamp)
    _check_range(parameter, raw, low, high)
    note = (
        _clamp_note(f"'{name}'", text, _display(parameter, raw), raw, low, high)
        if allow_clamp
        else None
    )
    return {"raw": raw, "read_as": "display", "note": note}


def _check_range(parameter, raw, low, high, hint=VALUE_HINT):
    if raw < low or raw > high:
        raise InvalidValue(
            f"value {raw} is outside '{_str(parameter.name)}' range {low}..{high}", hint
        )


def _resolve_number(parameter, number, low, high, allow_clamp=True):
    """Read a bare JSON number (issue #43).

    A bare number is the raw value, except where that would surprise:

    - If Live shows the raw value as that same number (a 0..127 parameter
      showing "64" at raw 64), raw and display agree and it is set.
    - If the parameter shows plain numbers with no unit (EQ Eight Q), or is
      stepped with numeric steps (Glue Compressor Attack), and the number is
      also a display value at a different raw value, it is refused as
      ambiguous; the error names both readings.
    - Outside the raw range, such a parameter reads it as display text.
    - A parameter that shows units ("dB", "Hz") or option names keeps the
      documented raw reading (Track Volume 0.85); the result's note says what
      Live shows for it.
    """

    name = _str(parameter.name)
    text = _format_number(number)
    in_range = low <= number <= high
    shown = _display(parameter, number) if in_range else None
    if shown is not None and _number_agrees(shown, number):
        return {"raw": number, "read_as": "raw", "note": None}

    steps = _steps(parameter)
    unitless = steps is None and _shows_plain_numbers(parameter, low, high)
    display_raw = None
    if steps is not None:
        index = _match_step_number(text, steps)
        if index is not None:
            display_raw = low + index
    elif unitless:
        display_raw = _display_lookup(parameter, text, allow_clamp=allow_clamp)

    if in_range:
        if display_raw is not None and _display(parameter, display_raw) != shown:
            raise InvalidValue(
                f"{text} is ambiguous for '{name}': as a raw value it shows as '{shown}', "
                f"but '{_display(parameter, display_raw)}' is raw {_format_number(display_raw)}",
                f'Send the text "{text}" (a string) to set what Live shows, or '
                f'{{"raw": {text}}} to set the raw value.',
            )
        if steps is not None and _plain_number(shown) is None:
            # An option name ("On", "Bell"): the step number is the usual reading.
            return {"raw": number, "read_as": "raw", "note": None}
        return {
            "raw": number,
            "read_as": "raw",
            "note": (
                f"{text} was read as a raw value, which Live shows as '{shown}'. To set "
                "what Live shows, send display text as a string, written the way Live "
                f'shows it (for example "{shown}"), or {{"raw": {text}}} to keep this '
                "reading."
            ),
        }
    if display_raw is not None:
        return {
            "raw": display_raw,
            "read_as": "display",
            "note": (
                f"{text} is outside the raw range {low}..{high}, so it was read as display "
                f"text; Live shows '{_display(parameter, display_raw)}' at raw "
                f"{_format_number(display_raw)}."
            ),
        }
    hint = VALUE_HINT
    if steps is None and not unitless:
        # Name the display reading too, so the caller can see what they meant.
        candidate = _display_lookup(parameter, text)
        if candidate is not None:
            hint = (
                f"{VALUE_HINT} Live shows '{_display(parameter, candidate)}' at raw "
                f"{_format_number(candidate)}; to set that, send the display text as a "
                f'string, such as "{text}" with its unit.'
            )
    raise InvalidValue(f"value {number} is outside '{name}' range {low}..{high}", hint)


def _display_lookup(parameter, text, allow_clamp=True):
    try:
        return value_for_display(parameter, text, allow_clamp=allow_clamp)
    except LiveOpsError:
        return None


def _format_number(number):
    return f"{number:g}"


def value_for_display(parameter, text, allow_clamp=True):
    """Find the raw value whose display matches ``text``. Never writes."""

    name = _str(parameter.name)
    low, high = float(parameter.min), float(parameter.max)
    steps = _steps(parameter)
    if steps is not None:
        index = _match_step(text, steps)
        if index is not None:
            return low + index
        raise InvalidValue(
            f"'{text}' is not an option for '{name}'. "
            f"Options: {_list_texts(_option_names(steps))}",
            "Use one of the options listed, spelled as shown, or "
            '{"raw": <step>} with the step number (the first option is '
            f"{_format_number(low)}).",
        )

    target = parse_display_number(text)
    if target is not None:
        low_number = parse_display_number(_display(parameter, low))
        high_number = parse_display_number(_display(parameter, high))
        if None not in (low_number, high_number) and low_number != high_number:
            return _search_display(
                parameter, _display, low, high, target, text, allow_clamp=allow_clamp
            )

    # The ends do not show distinct numbers: the display is text ("1/8"), or
    # Live gives the same text for every value. Look at what Live shows
    # across the range and match the text against that.
    samples = _sample_displays(parameter, low, high)
    index = _match_step(text, [(None, shown) for _raw, shown in samples])
    if index is not None:
        return samples[index][0]
    if target is not None and None in (low_number, high_number):
        # Plugin knobs often show "Off" at the minimum and numbers above it
        # (issue #16). Search only the part of the range that shows numbers.
        span = _numeric_span(parameter, samples)
        if span is not None:
            return _search_display(
                parameter,
                _display,
                span[0],
                span[1],
                target,
                text,
                bounds=(low, high),
                allow_clamp=allow_clamp,
            )
    raise _no_display_match(parameter, text, target, samples, low, high)


NUMERIC_EDGE_STEPS = 40


def _numeric_span(parameter, samples):
    """``(low, high)`` raw values bounding the part of the range whose display
    reads as a number, or None when fewer than two distinct numbers show.

    ``samples`` comes from ``_sample_displays``. An end that shows text ("Off")
    is narrowed by bisecting between the last text sample and the first number
    sample, assuming the display switches to numbers once. Reads
    ``str_for_value`` only.
    """

    numeric = [
        index
        for index, (_raw, shown) in enumerate(samples)
        if parse_display_number(shown) is not None
    ]
    if len(numeric) < 2:
        return None
    first, last = numeric[0], numeric[-1]
    num_low, num_high = samples[first][0], samples[last][0]
    if first > 0:
        text_raw = samples[first - 1][0]
        for _ in range(NUMERIC_EDGE_STEPS):
            middle = (text_raw + num_low) / 2.0
            if parse_display_number(_display(parameter, middle)) is None:
                text_raw = middle
            else:
                num_low = middle
    if last < len(samples) - 1:
        text_raw = samples[last + 1][0]
        for _ in range(NUMERIC_EDGE_STEPS):
            middle = (num_high + text_raw) / 2.0
            if parse_display_number(_display(parameter, middle)) is None:
                text_raw = middle
            else:
                num_high = middle
    low_number = parse_display_number(_display(parameter, num_low))
    high_number = parse_display_number(_display(parameter, num_high))
    if low_number is None or high_number is None or low_number == high_number:
        return None
    return num_low, num_high


def _no_display_match(parameter, text, target, samples, low, high):
    name = _str(parameter.name)
    seen = [shown for _raw, shown in samples]
    lead = "" if target is not None else f"could not read a number from '{text}' for '{name}'. "
    if len(seen) == 1:
        return InvalidValue(
            f"{lead}'{name}' shows '{seen[0]}' for every value Live was asked about "
            f"(raw {low} to {high}), so display text cannot be matched. Live's "
            "str_for_value may only format the current value (as some plugins do), or "
            "the display may depend on another parameter such as a sync or mode switch. "
            f"Use a raw value between {low} and {high} instead.",
            RAW_VALUE_HINT,
        )
    return InvalidValue(
        f"{lead}no value of '{name}' shows '{text}'. Its range is "
        f"'{_display(parameter, low)}' to '{_display(parameter, high)}'. Across raw "
        f"{low} to {high} it shows: {_list_texts(seen)}. Send one of those, or a raw "
        f"value between {low} and {high}.",
        RAW_VALUE_HINT,
    )


def _steps(parameter):
    """``(option name, display text)`` per step of a stepped parameter, or None.

    Step ``i`` is raw ``min + i``. Option names come from ``value_items``
    when Live gives them; display text from ``str_for_value``. Returns None
    when the steps cannot be named, for example when ``str_for_value`` shows
    the same text for every step.
    """

    low, high = float(parameter.min), float(parameter.max)
    items = [str(item) for item in _tuple(_get(parameter, "value_items", ()))]
    quantized = bool(_get(parameter, "is_quantized", False))
    if quantized and items:
        return [(item, _display(parameter, low + i)) for i, item in enumerate(items)]
    if not (low.is_integer() and high.is_integer() and high > low):
        return None
    span = int(high - low)
    if quantized:
        if span > MAX_LISTED_STEPS:
            return None
    else:
        # A guess (issue #44): a small integer range whose half step shows the
        # text of a neighbouring step behaves like a chooser.
        if span < 2 or span > MAX_GUESSED_STEPS:
            return None
        half = _display(parameter, low + 0.5)
        if half not in (_display(parameter, low), _display(parameter, low + 1)):
            return None
    shown = [_display(parameter, low + i) for i in range(span + 1)]
    if len(set(shown)) < 2:
        return None
    return [(None, text) for text in shown]


def _option_names(steps):
    return [item if item is not None else shown for item, shown in steps]


# Words for the abbreviations Live shows on stepped parameters, lowercased:
# Glue Compressor Release shows its Auto setting as "A" (Live 12.4.16, issue
# #44). Only these whole words are read as the abbreviation; "Attack" or
# "Au" are not.
STEP_ALIASES = {"auto": "a"}


def _match_step(text, steps):
    """Index of the step ``text`` names: exact text, then a listed alias
    (``STEP_ALIASES``), then number, then a unique prefix."""

    wanted = text.strip().lower()
    if not wanted:
        return None
    for candidate in (wanted, STEP_ALIASES.get(wanted)):
        if candidate is None:
            continue
        for index, names in enumerate(steps):
            if any(name is not None and name.strip().lower() == candidate for name in names):
                return index
    if _plain_number(text) is not None:
        return _match_step_number(text, steps)
    # "Sp" for "Sparse": only a prefix of a step's text, and only when exactly
    # one step fits.
    found = {
        index
        for index, names in enumerate(steps)
        for name in names
        if name is not None and name.strip() and name.strip().lower().startswith(wanted)
    }
    return found.pop() if len(found) == 1 else None


def _match_step_number(text, steps):
    wanted = _plain_number(text)
    if wanted is None:
        return None
    for index, names in enumerate(steps):
        for name in names:
            shown = _plain_number(name) if name is not None else None
            if shown is not None and _numbers_match(wanted, shown):
                return index
    return None


_PLAIN = re.compile(
    r"^\s*([-+]?(?:\d{1,3}(?:,\d{3})+(?:\.\d*)?|\d+\.?\d*|\.\d+))\s*([a-z%]*)\s*$",
    re.IGNORECASE,
)


def _plain_number(text):
    """``(number, decimals, unit)`` when ``text`` is one number with an optional
    unit ("1.00", ".1", "10 ms", "50 %"), else None. "1/8" is not one."""

    match = _PLAIN.match(str(text))
    if not match:
        return None
    digits = match.group(1).replace(",", "")
    decimals = len(digits.split(".")[1]) if "." in digits else 0
    return float(digits), decimals, match.group(2).lower()


def _numbers_match(wanted, shown):
    """Whether a typed number names a displayed one, at the display's resolution."""

    number, _decimals, unit = wanted
    shown_number, decimals, shown_unit = shown
    tolerance = 0.5 * 10 ** -decimals + 1e-9
    if unit and shown_unit and unit != shown_unit:
        if unit not in _UNIT_SCALE or shown_unit not in _UNIT_SCALE:
            return False
        scale = _UNIT_SCALE[shown_unit]
        return abs(number * _UNIT_SCALE[unit] - shown_number * scale) <= tolerance * scale
    return abs(number - shown_number) <= tolerance


def _number_agrees(shown, number):
    """Whether Live's text for raw ``number`` reads as that same number."""

    plain = _plain_number(shown)
    return plain is not None and _numbers_match((number, 0, ""), plain)


def _shows_plain_numbers(parameter, low, high):
    """Whether the display is a bare number with no unit at both ends."""

    for raw in (low, high):
        plain = _plain_number(_display(parameter, raw))
        if plain is None or plain[2]:
            return False
    return True


def _sample_displays(parameter, low, high):
    """Distinct display texts across the range, as ``(raw, text)`` in raw order.

    Samples every integer step when the range is integer and at most
    MAX_SAMPLED_STEPS wide, plus EVEN_SAMPLES evenly spaced points. Reads
    ``str_for_value`` only.
    """

    points = {low, high}
    if low.is_integer() and high.is_integer() and 0 < high - low <= MAX_SAMPLED_STEPS:
        points.update(low + i for i in range(int(high - low) + 1))
    if high > low:
        points.update(low + (high - low) * i / (EVEN_SAMPLES - 1) for i in range(EVEN_SAMPLES))
    seen = {}
    for raw in sorted(points):
        seen.setdefault(_display(parameter, raw), raw)
    return [(raw, text) for text, raw in seen.items()]


def _list_texts(texts):
    texts = list(texts)
    if len(texts) <= MAX_LISTED_TEXTS:
        return ", ".join(texts)
    head = ", ".join(texts[: MAX_LISTED_TEXTS - 1])
    return f"{head}, ... {texts[-1]} ({len(texts)} in all)"


def _search_display(parameter, reader, low, high, target, text, bounds=None, allow_clamp=True):
    """Bisect for the raw value whose number display is ``target``.

    The caller has checked that both ends show distinct numbers. ``bounds`` is
    the parameter's full ``(min, max)`` when ``low`` and ``high`` are only the
    part of it that shows numbers; errors name the display at the full ends.
    """

    def number(value):
        return parse_display_number(reader(parameter, value))

    full_low, full_high = bounds if bounds is not None else (low, high)
    low_number, high_number = number(low), number(high)
    rising = high_number >= low_number
    bottom, top = (low_number, high_number) if rising else (high_number, low_number)
    if target <= bottom or target >= top:
        edge = (low if rising else high) if target <= bottom else (high if rising else low)
        _check_display_match(parameter, reader, edge, target, text, full_low, full_high)
        if not allow_clamp:
            edge_text = reader(parameter, edge)
            edge_shown = parse_display_number(edge_text)
            clamped = edge_shown is not None and edge_shown != target and (
                math.isinf(edge_shown)
                or math.isinf(target)
                or abs(edge_shown - target) > _display_resolution(edge_text)
            )
            if clamped:
                raise InvalidValue(
                    f"value '{text}' is outside '{_str(parameter.name)}' range "
                    f"'{reader(parameter, full_low)}' to '{reader(parameter, full_high)}'",
                    VALUE_HINT,
                )
        return edge
    # Displays are rounded, so many raw values show the same number. Find the
    # span of raw values that display the target and aim for its middle.
    start = _first_raw_where(number, low, high, rising, lambda n: n >= target)
    stop = _first_raw_where(number, low, high, rising, lambda n: n > target)
    if number(start) == target and stop > start:
        result = (start + stop) / 2.0
    else:
        result = start
    if bool(_get(parameter, "is_quantized", False)):
        result = float(round(result))
    _check_display_match(parameter, reader, result, target, text, full_low, full_high)
    return result


def _check_display_match(parameter, reader, raw, target, text, low, high):
    # Guards against displays the bisection cannot follow, such as a parameter
    # whose numbers are not monotonic.
    shown = parse_display_number(reader(parameter, raw))
    if shown is None or math.isinf(target) or math.isinf(shown):
        return
    tolerance = max(abs(target) * 0.05, 0.051)
    if abs(shown - target) > tolerance:
        raise InvalidValue(
            f"could not find a value of '{_str(parameter.name)}' that shows '{text}'; "
            f"closest was '{reader(parameter, raw)}' (range '{reader(parameter, low)}' to "
            f"'{reader(parameter, high)}'). Use a raw value between {low} and {high} instead."
        )


def _clamp_note(what, text, shown_text, raw, low, high):
    """A note when ``text`` was past an end of the range and set to that end.

    ``_search_display`` sets a target just beyond either end to the end
    itself (within ``_check_display_match``'s tolerance), so "36 dB" on a
    knob that stops at 35 dB sets 35 dB. Returns None when nothing was
    clamped.
    """

    target = parse_display_number(text)
    shown = parse_display_number(shown_text)
    if raw not in (low, high) or target is None or shown is None or shown == target:
        return None
    if not (math.isinf(shown) or math.isinf(target)):
        if abs(shown - target) <= _display_resolution(shown_text):
            return None
    return (
        f"'{text}' is past the end of the range of {what}, so it was set to the "
        f"nearest end, which Live shows as '{shown_text}'."
    )


def _display_resolution(text):
    """Half the last digit of the number in ``text``, in base units."""

    digits = re.search(r"[\d,]*\.\d+|\d+", text)
    decimals = len(digits.group(0).split(".")[1]) if digits and "." in digits.group(0) else 0
    unit = _NUMBER.search(text.strip())
    scale = _UNIT_SCALE.get((unit.group(2) or "").lower(), 1.0) if unit else 1.0
    return 0.5 * 10**-decimals * scale + 1e-9


def _first_raw_where(number, low, high, rising, predicate, steps=60):
    """Bisect for the first raw value whose display number satisfies predicate.

    ``rising`` says whether display numbers grow with the raw value; for a
    falling parameter the search runs from the high end.
    """

    for _ in range(steps):
        middle = (low + high) / 2.0
        shown = number(middle)
        if shown is None:
            break
        if predicate(shown) == rising:
            high = middle
        else:
            low = middle
    return high if rising else low


# A number is plain ("400", ".5"), or has thousands separators ("1,200",
# "20,000.5"; groups of exactly three digits). The unit may follow with no
# space ("1.5kHz"). Plugins spell time as "msec" and "sec" (issue #16).
_NUMBER = re.compile(
    r"(-?inf|[-+]?(?:\d{1,3}(?:,\d{3})+(?!\d)(?:\.\d+)?|\d*\.?\d+))"
    r"\s*(khz|hz|msec|ms|sec|s|k)?(?![a-z])",
    re.IGNORECASE,
)
# Scale to a base unit so displays that switch unit ("850 ms" to "1.00 s",
# "999 Hz" to "1.00 kHz") still compare in order.
_UNIT_SCALE = {
    "k": 1000.0,
    "khz": 1000.0,
    "hz": 1.0,
    "ms": 0.001,
    "msec": 0.001,
    "s": 1.0,
    "sec": 1.0,
}
_PAN = re.compile(r"^\s*(\d*\.?\d+)\s*([LR])\s*$", re.IGNORECASE)


def parse_display_number(text):
    """Read a number from Live display text: ``-6.0 dB``, ``2.5 kHz``, ``850 ms``, ``25L``."""

    text = text.strip()
    if text.upper() == "C":
        return 0.0
    pan = _PAN.match(text)
    if pan:
        amount = float(pan.group(1))
        return -amount if pan.group(2).upper() == "L" else amount
    match = _NUMBER.search(text)
    if not match:
        return None
    raw = match.group(1).lower().replace(",", "")
    if raw == "-inf":
        return -math.inf
    if raw == "inf":
        return math.inf
    number = float(raw)
    if match.group(2):
        number *= _UNIT_SCALE[match.group(2).lower()]
    return number


def _shown(parameter):
    return _display(parameter, float(parameter.value))


def _display(parameter, value):
    str_for_value = getattr(parameter, "str_for_value", None)
    if callable(str_for_value):
        try:
            return str(str_for_value(value))
        except Exception:
            pass
    return str(value)


# Payloads -----------------------------------------------------------------


def _track_payload(track, kind, index, return_names):
    mixer = track.mixer_device
    group = _get(track, "group_track")
    payload = {
        **_track_ref_payload(kind, index, track),
        "color_index": _get(track, "color_index"),
        "color": _hex_color(_get(track, "color")),
        "is_group": bool(_get(track, "is_foldable", False)),
        "group": _str(group.name) if group is not None else None,
        "routing": _routing_payload(track),
        "volume": _param_payload(mixer.volume, compact=True),
        "panning": _param_payload(mixer.panning, compact=True),
        "sends": [
            {"return": return_names[i] if i < len(return_names) else str(i),
             **_param_payload(send, compact=True)}
            for i, send in enumerate(_tuple(_get(mixer, "sends", ())))
        ],
        "devices": [_str(device.name) for device in _tuple(track.devices)],
    }
    if kind != "master":
        payload["mute"] = bool(_get(track, "mute", False))
        payload["solo"] = bool(_get(track, "solo", False))
    return payload


def _compact_track_payload(track, kind, index, return_names):
    mixer = track.mixer_device
    group = _get(track, "group_track")
    routing = _get(track, "output_routing_type")
    payload = {
        **_track_ref_payload(kind, index, track),
        "color": _hex_color(_get(track, "color")),
        "group": _str(group.name) if group is not None else None,
        "output": _str(_get(routing, "display_name", "")) if routing is not None else None,
        "volume": _shown(mixer.volume),
        "pan": _shown(mixer.panning),
        "sends": {
            (return_names[i] if i < len(return_names) else str(i)): _shown(send)
            for i, send in enumerate(_tuple(_get(mixer, "sends", ())))
        },
        "devices": [_str(device.name) for device in _tuple(track.devices)],
    }
    if bool(_get(track, "is_foldable", False)):
        payload["is_group"] = True
    if kind != "master":
        if bool(_get(track, "mute", False)):
            payload["mute"] = True
        if bool(_get(track, "solo", False)):
            payload["solo"] = True
    return payload


def _track_ref_payload(kind, index, track):
    return {"kind": kind, "index": index, "name": _str(track.name)}


def _routing_payload(track):
    payload = {}
    for key in ("output_routing_type", "output_routing_channel"):
        value = _get(track, key)
        payload[key] = _str(_get(value, "display_name", "")) if value is not None else None
    available = _get(track, "available_output_routing_types", ())
    payload["available_output_routing_types"] = [
        _str(_get(item, "display_name", "")) for item in _tuple(available)
    ]
    return payload


def _device_payload(
    device, index, include_parameters, track, top_index, tail=(), depth=0, max_depth=MAX_RACK_DEPTH
):
    """``track``/``top_index``/``tail`` locate the device so its printed
    ``path`` can be checked to resolve back to it (None if it cannot)."""

    payload = _device_summary(
        device, index, _printable_path(track, top_index, list(tail), device)
    )
    if bool(_get(device, "can_have_chains", False)):
        context = (include_parameters, track, top_index, depth, max_depth)
        payload["chains"] = _chains_payload(_get(device, "chains", ()), tail, *context)
        return_chains = _tuple(_get(device, "return_chains", ()))
        if return_chains:
            payload["return_chains"] = _chains_payload(
                return_chains, (*tail, "returns"), *context
            )
    sidechain = _sidechain_payload(device)
    if sidechain is not None:
        payload["sidechain"] = sidechain
    if include_parameters:
        payload["parameters"] = [
            {"index": i, **_param_payload(parameter)}
            for i, parameter in enumerate(_tuple(device.parameters))
        ]
    return payload


# Compressor's sidechain switch. A DeviceParameter name seen in Max for Live
# parameter listings of Compressor; not yet checked in a dated Live run.
SIDECHAIN_ON_PARAMETER = "s/c on"


def _sidechain_payload(device):
    """The device's sidechain input, or None if Live's API does not expose one.

    Live 11 added ``Live.CompressorDevice.CompressorDevice`` with
    ``available_input_routing_types``, ``available_input_routing_channels``,
    ``input_routing_type`` and ``input_routing_channel`` (Cycling '74 LOM
    docs). Detected by attribute, not class name. Guess, not checked in
    Live: Glue Compressor and Gate may or may not expose the same
    properties; this shows whatever the device has. ``on`` is the "S/C On"
    parameter, or None when the device has no parameter by that name.
    """

    if _get(device, "available_input_routing_types") is None:
        return None
    payload = {"on": None}
    for parameter in _tuple(_get(device, "parameters", ())):
        names = (_str(_get(parameter, "name", "")), _str(_get(parameter, "original_name", "")))
        if SIDECHAIN_ON_PARAMETER in (name.lower() for name in names):
            try:
                payload["on"] = float(parameter.value) > float(parameter.min)
            except (TypeError, ValueError):
                payload["on"] = None
            break
    for key, attribute in (("from", "input_routing_type"), ("channel", "input_routing_channel")):
        value = _get(device, attribute)
        payload[key] = _str(_get(value, "display_name", "")) if value is not None else None
    return payload


def _device_summary(device, index, path):
    return {
        "index": index,
        "name": _str(device.name),
        "path": path,
        "class_name": _str(_get(device, "class_name", "")),
        "class_display_name": _str(_get(device, "class_display_name", "")),
        "is_active": bool(_get(device, "is_active", True)),
    }


def _chain_summaries(chains):
    """Chains by index, name and device count, without their devices."""

    return [
        {
            "index": i,
            "name": _str(chain.name),
            "device_count": len(_tuple(_get(chain, "devices", ()))),
            "truncated": True,
        }
        for i, chain in enumerate(_tuple(chains))
    ]


def _chains_payload(chains, tail, include_parameters, track, top_index, depth, max_depth):
    chains = _tuple(chains)
    if depth >= max_depth:
        return _chain_summaries(chains)
    result = []
    for chain_index, chain in enumerate(chains):
        chain_tail = (*tail, _path_segment(chains, chain_index))
        devices = _tuple(chain.devices)
        result.append(
            {
                "index": chain_index,
                "name": _str(chain.name),
                "device_count": len(devices),
                "devices": [
                    _device_payload(
                        device,
                        i,
                        include_parameters,
                        track,
                        top_index,
                        (*chain_tail, _path_segment(devices, i)),
                        depth + 1,
                        max_depth,
                    )
                    for i, device in enumerate(devices)
                ],
            }
        )
    return result


def _param_payload(parameter, compact=False, original_name=False):
    value = float(parameter.value)
    payload = {"value": value, "display": _display(parameter, value)}
    if compact:
        return payload
    payload = {"name": _str(parameter.name), **payload}
    if original_name:
        payload["original_name"] = _str(_get(parameter, "original_name", parameter.name))
    payload["min"] = float(parameter.min)
    payload["max"] = float(parameter.max)
    steps = _steps(parameter)
    if steps is not None:
        # Option names, or each step's display text when Live lists none
        # (Glue Compressor Release, issue #44).
        payload["options"] = _option_names(steps)
    elif bool(_get(parameter, "is_quantized", False)):
        payload["options"] = [str(item) for item in _tuple(_get(parameter, "value_items", ()))]
    return payload


def _arrangement_clips(track, kind):
    clips = _get(track, "arrangement_clips")
    if clips is None:
        # Return, main and group tracks hold no clips; reading the property
        # there may fail (guess), so they list none instead of an error.
        if kind == "track" and not bool(_get(track, "is_foldable", False)):
            raise NotSupported(
                f"Live does not list arrangement clips for '{_str(track.name)}'; "
                "Track.arrangement_clips needs Live 11 or later",
                "Update Live to 11 or later.",
            )
        return ()
    return _tuple(clips)


def _clip_payload(index, clip, signature):
    start = float(clip.start_time)
    end = float(clip.end_time)
    payload = {
        "index": index,
        "name": _str(clip.name),
        "start_beats": start,
        "end_beats": end,
        "length_beats": end - start,
        "start_bar": _bar_position(start, signature),
        "end_bar": _bar_position(end, signature),
        "is_audio": bool(_get(clip, "is_audio_clip", False)),
    }
    if _is_midi(clip):
        payload["is_midi"] = True
    if bool(_get(clip, "muted", False)):
        payload["muted"] = True
    if payload["is_audio"]:
        payload.update(_clip_gain_payload(clip))
    return payload


def _clip_gain_payload(clip):
    gain = _get(clip, "gain")
    display = _get(clip, "gain_display_string")
    return {
        "gain": None if gain is None else float(gain),
        "gain_display": None if display is None else _str(display),
    }


def _time_signature(song):
    numerator = _get(song, "signature_numerator")
    denominator = _get(song, "signature_denominator")
    try:
        numerator, denominator = int(numerator), int(denominator)
    except (TypeError, ValueError):
        return None
    if numerator < 1 or denominator < 1:
        return None
    return numerator, denominator


def _bar_position(beats, signature):
    """``beats`` (quarter notes from the start) as Live's "bar.beat.sixteenth".

    Uses one time signature for the whole song, so it is off after a time
    signature change in the arrangement. Returns None without a signature.
    """

    if signature is None or beats < 0:
        return None
    numerator, denominator = signature
    beat_length = 4.0 / denominator
    bar_length = numerator * beat_length
    beats = round(beats, 6)
    bar = int(beats // bar_length)
    rest = round(beats - bar * bar_length, 6)
    beat = int(rest // beat_length)
    sixteenth = int(round(rest - beat * beat_length, 6) // 0.25)
    return f"{bar + 1}.{beat + 1}.{sixteenth + 1}"


class _ClipGainProbe:
    """Lets ``_search_display`` treat a clip's gain like a parameter.

    ``read`` writes ``Clip.gain`` and returns ``gain_display_string``.
    """

    def __init__(self, clip, track):
        self.clip = clip
        self.name = f"gain of clip '{_str(clip.name)}' on '{_str(track.name)}'"

    def read(self, _probe, value):
        self.clip.gain = value
        return _str(_get(self.clip, "gain_display_string", ""))


def _check_probe(probe):
    # If the display lags a write, or never changes, bisection would find a
    # wrong gain. Write 0, 1, 1, 0: a display that lags by one write shows a
    # different text for the two writes of 1 (or the two of 0), whatever the
    # original gain was. 0, 1, 0, 1 would pass a lag when the gain was 1.
    shown = [probe.read(probe, value) for value in (0.0, 1.0, 1.0, 0.0)]
    if shown[1] != shown[2] or shown[0] != shown[3] or shown[0] == shown[1]:
        raise LiveOpsError(
            f"Live's gain display for the {probe.name} did not follow the value, so a dB "
            f"value cannot be matched (read {', '.join(repr(text) for text in shown)})",
            "Set the clip gain in Live yourself.",
        )


# Browser (RFC 0005, issue #51) ----------------------------------------------
#
# ableton.browse_library reads Live's browser tree. ableton.load_browser_item
# loads one item onto a track. Live Object Model properties used (Cycling '74
# LOM docs, Application.browser and BrowserItem; wording recalled, not
# checked against them for this change, and NOT YET RUN IN LIVE):
# - Application.browser: the Browser object.
# - Browser.instruments, sounds, drums, audio_effects, midi_effects,
#   max_for_live, plugins, clips, samples, packs, user_library,
#   current_project: root BrowserItems. Browser.user_folders: a list of them.
# - BrowserItem.name, uri, is_folder, is_device, is_loadable, children.
#   ``iter_children`` is used only when ``children`` is missing.
# - Browser.load_item(item): loads onto Song.view.selected_track.
# - Song.view.selected_track: read and write.

BROWSER_ROOTS = (
    "instruments",
    "sounds",
    "drums",
    "audio_effects",
    "midi_effects",
    "max_for_live",
    "plugins",
    "clips",
    "samples",
    "packs",
    "user_library",
    "current_project",
)
USER_FOLDERS_ROOT = "user_folders"
# Loading from these roots never replaces an instrument, so it needs no confirm.
EFFECT_ROOTS = ("audio_effects", "midi_effects")
# Items outside these roots (samples, clips, packs, user_library, current_project,
# user_folders) may load or replace clips even on a track with no devices. Unless
# the item has is_device=True, they need confirm=True until clip loading is
# checked in Live.
DEVICE_ROOTS = (
    "audio_effects",
    "midi_effects",
    "instruments",
    "sounds",
    "drums",
    "max_for_live",
    "plugins",
)
BROWSE_DEFAULT_LIMIT = 50
BROWSE_MAX_LIMIT = 200
# A search stops after this many items or seconds, so it cannot hold Live's
# main thread for long (a guess at safe numbers; not measured in Live).
BROWSE_MAX_VISITS = 5000
BROWSE_MAX_SECONDS = 2.0
MAX_LISTED_CHOICES = 40
BROWSER_HINT = (
    "Use browse_library to list a folder (or search by name), then pass an item's "
    "'path' exactly as shown."
)

# Tests replace these. The provider returns Live's Application object.
_application_provider = None
_browse_clock = None


def _application():
    """Live's Application object; ``import Live`` happens here, not at module load."""

    if _application_provider is not None:
        return _application_provider()
    try:
        import Live  # only exists inside Live

        return Live.Application.get_application()
    except Exception as exc:
        raise NotSupported(
            f"the Live application object is not available to this script ({exc})",
            "Reinstall the Remote Script and restart Live.",
        ) from exc


def _browser():
    browser = _get(_application(), "browser")
    if browser is None:
        raise NotSupported(
            "this version of Live does not expose its browser to scripts",
            "Load the item in Live yourself.",
        )
    return browser


class _UserFolders:
    """A stand-in folder holding ``Browser.user_folders``, which is a plain list."""

    name = "User Folders"
    uri = None
    is_folder = True
    is_device = False
    is_loadable = False

    def __init__(self, folders):
        self.children = tuple(folders)


def _root_items(browser):
    """``[(key, item)]`` for the roots this Live exposes, in a fixed order."""

    roots = []
    for key in BROWSER_ROOTS:
        item = _get(browser, key)
        if item is not None:
            roots.append((key, item))
    folders = _tuple(_get(browser, USER_FOLDERS_ROOT))
    if folders:
        roots.append((USER_FOLDERS_ROOT, _UserFolders(folders)))
    return roots


def _item_children(item):
    children = _get(item, "children")
    if children is None:
        iterate = _get(item, "iter_children")
        if iterate is not None:
            try:
                children = iterate() if callable(iterate) else iterate
            except Exception:
                children = None
    return _tuple(children)


def _escape_segment(name):
    return name.replace("\\", "\\\\").replace("/", "\\/")


def _split_path(path):
    """Split a browser path on "/", where ``\\/`` is a "/" inside a name."""

    segments = []
    current = []
    chars = iter(path)
    for char in chars:
        if char == "\\":
            current.append(next(chars, "\\"))
        elif char == "/":
            segments.append("".join(current))
            current = []
        else:
            current.append(char)
    segments.append("".join(current))
    return [segment.strip() for segment in segments if segment.strip()]


def _join_path(names):
    return "/".join(_escape_segment(name) for name in names)


def _root_key(text):
    return re.sub(r"[\s\-]+", "_", text.strip().lower())


def _some(names):
    names = [name for name in names]
    shown = ", ".join(names[:MAX_LISTED_CHOICES]) or "(none)"
    if len(names) > MAX_LISTED_CHOICES:
        shown += f", and {len(names) - MAX_LISTED_CHOICES} more"
    return shown


def _resolve_browser_path(browser, path):
    """Return ``(key, item, names)`` for a path; ``names`` are the child names after the root."""

    segments = _split_path(path)
    if not segments:
        raise InvalidValue("the browser path is empty", BROWSER_HINT)
    roots = _root_items(browser)
    wanted = _root_key(segments[0])
    match = next((root for root in roots if root[0] == wanted), None)
    if match is None:
        match = next(
            (root for root in roots if _str(_get(root[1], "name")).lower() == segments[0].lower()),
            None,
        )
    if match is None:
        raise NotFound(
            f"no browser root '{segments[0]}'. Roots: {_some(key for key, _ in roots)}",
            BROWSER_HINT,
        )
    key, item = match
    names = []
    for segment in segments[1:]:
        children = _item_children(item)
        found = [c for c in children if _str(_get(c, "name")) == segment]
        if not found:
            found = [c for c in children if _str(_get(c, "name")).lower() == segment.lower()]
        if not found:
            where = _join_path([key, *names])
            raise NotFound(
                f"no item '{segment}' in '{where}'. Choices: "
                f"{_some(_str(_get(c, 'name')) for c in children)}",
                BROWSER_HINT,
            )
        # Duplicate names in one folder cannot be told apart by a path; the
        # first one is taken.
        item = found[0]
        names.append(_str(_get(item, "name")))
    return key, item, names


def _browser_item_payload(item, names):
    uri = _get(item, "uri")
    return {
        "name": _str(_get(item, "name")),
        "path": _join_path(names),
        "is_folder": bool(_get(item, "is_folder", False)),
        "is_loadable": bool(_get(item, "is_loadable", False)),
        "is_device": bool(_get(item, "is_device", False)),
        "uri": None if uri is None else _str(uri),
    }


def _browse_limit(params):
    limit = params.get("limit")
    if limit is None:
        return BROWSE_DEFAULT_LIMIT
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= BROWSE_MAX_LIMIT:
        raise InvalidValue(f"limit must be a whole number from 1 to {BROWSE_MAX_LIMIT}")
    return limit


def _optional_text(params, key):
    value = params.get(key)
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise InvalidValue(f"{key} must be non-empty text")
    return value.strip()


def browse_library(song, params):
    """List or search Live's browser. Read-only: never changes the Set or the selection.

    ``path`` is a root key (``instruments``, ``sounds``, ``drums``,
    ``audio_effects``, ``midi_effects``, ``max_for_live``, ``plugins``,
    ``clips``, ``samples``, ``packs``, ``user_library``, ``current_project``,
    ``user_folders``) followed by child names, joined with "/". Without
    ``query`` it lists the direct children of the path, or the roots. With
    ``query`` it searches item names (case-insensitive substring) under the
    path, or under every root, breadth first, and stops after
    ``BROWSE_MAX_VISITS`` items or ``BROWSE_MAX_SECONDS`` seconds.
    Reads Application.browser, the root items above, and
    BrowserItem.name/uri/is_folder/is_device/is_loadable/children. Not yet
    run in Live.
    """

    limit = _browse_limit(params)
    path = _optional_text(params, "path")
    query = _optional_text(params, "query")
    browser = _browser()
    if path is None:
        start_key, start, start_names = None, None, []
    else:
        start_key, start, start_names = _resolve_browser_path(browser, path)
        start_names = [start_key, *start_names]
    if query is None:
        return _list_browser(browser, start, start_names, limit)
    return _search_browser(browser, start, start_names, query, limit)


def _list_browser(browser, start, start_names, limit):
    if start is None:
        entries = [(key, item, [key]) for key, item in _root_items(browser)]
    else:
        entries = [
            (None, child, [*start_names, _str(_get(child, "name"))])
            for child in _item_children(start)
        ]
    result = {
        "path": _join_path(start_names),
        "items": [_browser_item_payload(item, names) for _key, item, names in entries[:limit]],
        "count": min(len(entries), limit),
        "total_count": len(entries),
        "truncated": len(entries) > limit,
    }
    if start is not None:
        result["item"] = _browser_item_payload(start, start_names)
        if not entries:
            result["note"] = "This item has no children."
    if result["truncated"]:
        result["note"] = (
            f"Showing {limit} of {len(entries)} items. Search with query, or raise limit "
            f"(at most {BROWSE_MAX_LIMIT})."
        )
    return result


def _search_browser(browser, start, start_names, query, limit):
    clock = _browse_clock or time.monotonic
    deadline = clock() + BROWSE_MAX_SECONDS
    needle = query.lower()
    if start is None:
        queue = deque((item, [key]) for key, item in _root_items(browser))
        scope = "every browser root"
    else:
        queue = deque([(start, start_names)])
        scope = f"'{_join_path(start_names)}'"
    depth = len(start_names) if start is not None else 1
    found = []
    visits = 0
    stopped = None
    while queue:
        if visits >= BROWSE_MAX_VISITS:
            stopped = "visits"
            break
        if clock() >= deadline:
            stopped = "time"
            break
        item, names = queue.popleft()
        visits += 1
        # The roots and the start item are containers, not matches.
        if len(names) > depth and needle in _str(_get(item, "name")).lower():
            found.append(_browser_item_payload(item, names))
        # Live 12.4.17 sets is_folder=False on most roots (e.g. audio_effects,
        # instruments) and on devices with presets (e.g. Auto Filter), yet both
        # expose children; leaf items return an empty tuple.
        for child in _item_children(item):
            queue.append((child, [*names, _str(_get(child, "name"))]))
        if len(found) >= limit:
            stopped = "limit" if queue else None
            break
    result = {
        "query": query,
        "path": _join_path(start_names),
        "items": found,
        "count": len(found),
        "visited": visits,
        "truncated": stopped is not None,
    }
    if stopped == "limit":
        result["note"] = (
            f"Stopped at {limit} matches in {scope}. Give a narrower path, a more specific "
            f"query, or raise limit (at most {BROWSE_MAX_LIMIT})."
        )
    elif stopped is not None:
        reason = (
            f"{BROWSE_MAX_VISITS} items"
            if stopped == "visits"
            else f"{BROWSE_MAX_SECONDS:g} seconds"
        )
        result["note"] = (
            f"The search of {scope} stopped after {reason} to keep Live responsive, so "
            "there may be more matches. Narrow it by giving a path such as "
            "'user_library' or 'sounds/Brass'."
        )
    return result


def load_browser_item(song, params):
    """Load a browser item onto a track. Transformative: one undo step, not batchable.

    ``item`` is a ``path`` from browse_library. The item must be loadable. If
    it is not under ``audio_effects`` or ``midi_effects`` and the track
    already has devices, ``confirm`` must be true, because loading an
    instrument or sound replaces the current instrument. An item outside
    ``DEVICE_ROOTS`` (samples, clips, packs, user_library, current_project,
    user_folders) that is not marked ``is_device`` also needs ``confirm``, even
    on a track with no devices, because it may add or replace clips; this is
    unverified in Live. The call selects the
    track (``Song.view.selected_track`` is writable), calls
    ``Browser.load_item``, and puts the earlier selection back in a
    ``finally``. All of that is unverified: not yet run in Live.

    Drum pad targeting (RFC 0005, issue #51; partly checked in Live 12.4.17 on
    2026-12-16). With ``drum_pad`` (a MIDI note 0..127 or a name such as "C1"),
    the item is loaded onto that pad of a Drum Rack instead of replacing the
    track's instrument. ``device`` names the Drum Rack (index, name or path);
    when it is omitted the track's only ``DrumGroupDevice`` is used. A pad that
    has no chains loads without ``confirm``; a pad that already has chains, or
    whose chains cannot be read, needs ``confirm`` because the load may replace
    them. The track-level "track already has devices" guard does not apply. The
    clip guard applies unless the item is under ``samples`` or a device root.
    The call selects the rack and the pad, refuses to load if the rack did not
    become the selected device, and puts the earlier pad, device and track back
    (only when they changed) in a ``finally``.
    Shown in Live on 2026-12-16: occupied pads refuse with confirmation_required;
    empty pads load a sample and their chain count goes 0 -> 1; one undo step
    per load; errors for an unknown device and a bad pitch; the selection is
    unchanged afterwards. Not shown: that a confirmed load replaces an occupied
    pad's chain (the run reported 1 -> 1 and the name stayed Bassdrum).
    Live Object Model properties used (Cycling '74 LOM docs):
    ``DrumGroupDevice.drum_pads``, ``DrumGroupDevice.view.selected_drum_pad``
    (writable), ``DrumPad.note``, ``DrumPad.name`` and ``DrumPad.chains``.
    Guesses, not checked in Live: that ``Track.view.selected_device`` can be
    written (read-only in some versions; ``Song.view.select_device`` is tried
    when it cannot) and that ``DrumPad.note`` uses the same numbering as
    ``_pitch_name`` (60 is C3).
    """

    kind, index, track = resolve_track(song, _required(params, "track"))
    item_path = _required(params, "item")
    if not isinstance(item_path, str):
        raise InvalidValue("item must be a path from browse_library", BROWSER_HINT)
    confirm = params.get("confirm", False)
    if not isinstance(confirm, bool):
        raise InvalidValue("confirm must be true or false")
    pad_ref = params.get("drum_pad")
    device_ref = params.get("device")
    if pad_ref is None and device_ref is not None:
        raise InvalidValue(
            "device is only used together with drum_pad",
            "Pass drum_pad (a MIDI note or a name like 'C1') to load onto a Drum Rack pad.",
        )
    note = None
    if pad_ref is not None:
        if isinstance(pad_ref, bool) or not isinstance(pad_ref, (int, str)):
            raise InvalidValue(
                "drum_pad must be a MIDI note 0..127 or a note name like 'C1'", DRUM_PAD_HINT
            )
        if device_ref is not None and (
            isinstance(device_ref, bool) or not isinstance(device_ref, (int, str))
        ):
            raise InvalidValue("device must be an index, name or path", DEVICE_HINT)
        note = _parse_pitch(pad_ref)
    browser = _browser()
    root, item, names = _resolve_browser_path(browser, item_path)
    names = [root, *names]
    shown = _join_path(names)
    if not names[1:]:
        raise InvalidValue(
            f"'{shown}' is a browser root, not an item that can be loaded",
            "Browse into it with browse_library and pick an item with is_loadable true.",
        )
    if not bool(_get(item, "is_loadable", False)):
        children = [_str(_get(child, "name")) for child in _item_children(item)]
        if children:
            raise InvalidValue(
                f"'{shown}' cannot be loaded itself; it holds: {_some(children)}",
                BROWSER_HINT,
            )
        raise InvalidValue(f"'{shown}' cannot be loaded onto a track", BROWSER_HINT)

    before = _device_names(track)
    pad_target = None
    chains_before = 0
    # With drum_pad only a sample or a device root skips the clip guard below:
    # the Drum Rack is the target, so the track-has-devices guard does not apply.
    pad_item_is_sound = note is not None and (root == "samples" or root in DEVICE_ROOTS)
    if note is not None:
        rack, rack_name, pad = _resolve_drum_pad(track, device_ref, note)
        pad_target = (rack, rack_name, pad)
        # Read the chains directly, not through _get: a read that fails must
        # not look like an empty pad. Fail closed: an unreadable pad counts
        # as occupied and needs confirm.
        pad_chains = _read_pad_chains(pad)
        pad_label = (
            f"pad {note} ({_pitch_name(note)}, '{_str(_get(pad, 'name'))}') of Drum Rack "
            f"'{rack_name}' on '{_str(track.name)}'"
        )
        if pad_chains is None:
            if not confirm:
                raise NeedsConfirmation(
                    f"Live would not say whether {pad_label} already has chains, so it is "
                    f"treated as occupied. Loading '{_str(_get(item, 'name'))}' may replace "
                    "them. Nothing was changed."
                )
            chains_before = None
        else:
            chains_before = len(pad_chains)
            if chains_before and not confirm:
                chain_names = _some(_str(_get(chain, "name")) for chain in pad_chains)
                raise NeedsConfirmation(
                    f"{pad_label} already has {chains_before} chain(s): {chain_names}. "
                    f"Loading '{_str(_get(item, 'name'))}' may replace them. "
                    "Nothing was changed."
                )
    if note is None:
        if root not in EFFECT_ROOTS and before and not confirm:
            listing = ", ".join(entry["name"] for entry in before)
            raise NeedsConfirmation(
                f"track '{_str(track.name)}' already has devices ({listing}). Loading "
                f"'{_str(_get(item, 'name'))}' replaces the track's current instrument if it "
                "is an instrument or a sound. Nothing was changed."
            )
    if not pad_item_is_sound:
        if root not in DEVICE_ROOTS and not bool(_get(item, "is_device", False)) and not confirm:
            raise NeedsConfirmation(
                f"'{shown}' is under '{root}' and is not marked as a device; loading it onto "
                f"'{_str(track.name)}' may add or replace clips or instruments (unverified in "
                "Live). Nothing was changed."
            )

    view = _get(song, "view")
    if view is None:
        raise NotSupported(
            "this version of Live does not expose the song view, which loading needs",
            "Load the item in Live yourself.",
        )
    previous = _get(view, "selected_track")
    previous_device = previous_pad = None
    track_view = _get(track, "view")
    if pad_target is not None:
        previous_device = _get(track_view, "selected_device")
        previous_pad = _get(_get(pad_target[0], "view"), "selected_drum_pad")
    load_error = None
    try:
        view.selected_track = track
        if not _is_selected(view, track):
            raise LiveOpsError(
                f"Live did not select track '{_str(track.name)}', so nothing was loaded"
            )
        if pad_target is not None:
            rack, rack_name, pad = pad_target
            _select_device(view, track_view, rack)
            try:
                selected_device = track_view.selected_device
            except Exception:  # noqa: BLE001 - treated as unreadable below
                selected_device = None
            if selected_device is None or not _same(selected_device, rack):
                raise LiveOpsError(
                    f"Live did not make Drum Rack '{rack_name}' the selected device of "
                    f"'{_str(track.name)}' (or would not say which device is selected), so "
                    "nothing was loaded"
                )
            rack_view = _get(rack, "view")
            if rack_view is None:
                raise LiveOpsError(
                    f"Drum Rack '{rack_name}' exposes no view, so its pad cannot be selected "
                    "and nothing was loaded"
                )
            rack_view.selected_drum_pad = pad
            if not _is_pad_selected(rack_view, pad):
                raise LiveOpsError(
                    f"Live did not select pad {note} ({_pitch_name(note)}) of Drum Rack "
                    f"'{rack_name}', so nothing was loaded"
                )
        browser.load_item(item)
    except Exception as exc:
        load_error = exc
    finally:
        restore_errors = []
        if pad_target is not None:
            restore_errors.append(
                _restore_pad(_get(pad_target[0], "view"), previous_pad, pad_target[2])
            )
            # Compare with what is selected now, not with the rack: a load makes Live select
            # the new chain's device (seen in Live 12.4.17 on 2026-12-16).
            if previous_device is not None and not _same(
                previous_device, _get(track_view, "selected_device")
            ):
                restore_errors.append(_restore_device(view, track_view, previous_device))
        restore_errors.append(_restore_selection(view, previous))
        restore_error = " ".join(error for error in restore_errors if error) or None
    if load_error is not None:
        message = f"Live could not load '{shown}' onto '{_str(track.name)}': {load_error}"
        if restore_error:
            message += f". {restore_error}"
        raise LiveOpsError(
            message, "Check the track in Live, or load the item there yourself."
        ) from load_error

    after = _device_names(track)
    result = {
        "track": _track_ref_payload(kind, index, track),
        "item": {"name": _str(_get(item, "name")), "path": shown},
        "devices_before": before,
        "devices_after": after,
        "note": (
            "Live may finish loading a moment later. Call list_devices on this track to "
            "confirm what is there."
        ),
    }
    if pad_target is not None:
        rack, rack_name, pad = pad_target
        after_chains = _read_pad_chains(pad)
        chains_after = None if after_chains is None else len(after_chains)
        result["drum_pad"] = {
            "device": rack_name,
            "note": note,
            "pitch_name": _pitch_name(note),
            "name": _str(_get(pad, "name")),
            "chains_before": chains_before,
            "chains_after": chains_after,
        }
        if chains_before is None or chains_after is None:
            result["warning"] = (
                "Live would not report the pad's chains, so whether the load worked is "
                "unknown. Check the pad with list_devices."
            )
        elif chains_before == chains_after:
            result["warning"] = (
                f"The pad's chain count did not change ({chains_after}). The load may still "
                "be in progress, may have replaced the pad's existing chain, or Live may "
                "have loaded nothing. Check the pad with list_devices."
            )
    elif [(d["name"], d["class_name"]) for d in before] == [
        (d["name"], d["class_name"]) for d in after
    ]:
        result["warning"] = (
            "No visible change to the track's devices yet. The load may still be in "
            "progress, or Live may have loaded nothing (for example an instrument on an "
            "audio track). Check with list_devices."
        )
    if restore_error:
        result["warning_selection"] = restore_error
    return result


DRUM_PAD_HINT = (
    "Pass the pad's MIDI note (0..127) or a name like 'C1' (MIDI 60 is C3), and optionally "
    "device (the Drum Rack's index, name or path from list_devices)."
)


def _read_pad_chains(pad):
    """The pad's chains as a tuple, or None when they cannot be read."""

    try:
        chains = pad.chains
    except Exception:  # noqa: BLE001 - the caller fails closed
        return None
    if chains is None:
        return None
    try:
        return tuple(chains)
    except Exception:  # noqa: BLE001
        return None


def _resolve_drum_pad(track, device_ref, note):
    """Find the Drum Rack and the pad for ``note``. Returns ``(rack, rack_name, pad)``."""

    track_name = _str(track.name)
    if device_ref is None:
        racks = [
            (i, d)
            for i, d in enumerate(_tuple(_get(track, "devices", ())))
            if _str(_get(d, "class_name")) == "DrumGroupDevice"
        ]
        if not racks:
            raise NotFound(
                f"track '{track_name}' has no Drum Rack, so drum_pad {note} cannot be loaded",
                "Insert a Drum Rack on the track first, or load onto a track that has one.",
            )
        if len(racks) > 1:
            listing = ", ".join(f"{i}: {_str(_get(d, 'name'))}" for i, d in racks)
            raise InvalidValue(
                f"track '{track_name}' has several Drum Racks ({listing}); say which one",
                "Pass device as the Drum Rack's index, name or path.",
            )
        rack = racks[0][1]
    else:
        _path, _idx, rack, _owner = resolve_device_path(track, device_ref)
        if _str(_get(rack, "class_name")) != "DrumGroupDevice":
            raise InvalidValue(
                f"device '{_str(_get(rack, 'name'))}' on '{track_name}' is not a Drum Rack "
                f"(it is {_str(_get(rack, 'class_name')) or 'unknown'})",
                DEVICE_HINT,
            )
    rack_name = _str(_get(rack, "name"))
    pads = _tuple(_get(rack, "drum_pads", ()))
    for pad in pads:
        if _get(pad, "note") == note:
            return rack, rack_name, pad
    notes = sorted(
        _get(p, "note") for p in pads if isinstance(_get(p, "note"), int)
    )
    raise NotFound(
        f"Drum Rack '{rack_name}' on '{track_name}' has no pad for note {note} "
        f"({_pitch_name(note)}); it has {len(pads)} pads"
        + (f" from note {notes[0]} to {notes[-1]}" if notes else ""),
        DRUM_PAD_HINT,
    )


def _is_pad_selected(rack_view, pad):
    selected = _get(rack_view, "selected_drum_pad")
    if selected is None:
        return False
    if _same(selected, pad):
        return True
    if _get(selected, "_live_ptr") is not None and _get(pad, "_live_ptr") is not None:
        return False
    return _get(selected, "note") == _get(pad, "note")


def _select_device(song_view, track_view, device):
    """Best effort: make ``device`` the track's selected device. Never raises.

    ``Track.View.selected_device`` is writable in the spec for this change; if
    Live refuses, ``Song.View.select_device`` is tried. Unverified in Live.
    """

    try:
        track_view.selected_device = device
        return
    except Exception:  # noqa: BLE001 - fall through to the song view
        pass
    try:
        song_view.select_device(device)
    except Exception:  # noqa: BLE001 - the pad check decides whether this mattered
        pass


def _restore_device(song_view, track_view, previous):
    try:
        track_view.selected_device = previous
        return None
    except Exception:  # noqa: BLE001
        pass
    try:
        song_view.select_device(previous)
        return None
    except Exception as exc:  # noqa: BLE001
        return (
            f"Putting the earlier device selection back failed ({exc}), so the device "
            "selected in Live may have changed."
        )


def _restore_pad(rack_view, previous, current):
    if previous is None or rack_view is None or _same(previous, current):
        return None
    try:
        rack_view.selected_drum_pad = previous
    except Exception as exc:  # noqa: BLE001
        return (
            f"Putting the earlier Drum Rack pad selection back failed ({exc}), so the pad "
            "selected in Live may have changed."
        )
    return None


def _device_names(track):
    return [
        {
            "index": i,
            "name": _str(_get(device, "name")),
            "class_name": _str(_get(device, "class_name", "")),
        }
        for i, device in enumerate(_tuple(_get(track, "devices", ())))
    ]


def _is_selected(view, track):
    """Whether ``view.selected_track`` is ``track``.

    Compares Live identity. If Live gives no identity on either side, falls
    back to the track name, which is a weaker check.
    """

    selected = _get(view, "selected_track")
    if selected is None:
        return False
    if _same(selected, track):
        return True
    if _get(selected, "_live_ptr") is not None and _get(track, "_live_ptr") is not None:
        return False
    return _str(_get(selected, "name")) == _str(_get(track, "name"))


def _restore_selection(view, previous):
    """Put the earlier selection back. Returns a message if that failed, else None."""

    if previous is None:
        return None
    try:
        view.selected_track = previous
    except Exception as exc:
        return (
            f"Putting the earlier track selection back failed ({exc}), so the track "
            "selected in Live may have changed."
        )
    return None


# MIDI clips and notes (RFC 0006, issue #48) ---------------------------------
#
# Live Object Model properties used (Cycling '74 LOM docs, Track and Clip;
# checked in Live 12.4.17 on 2026-12-15):
# - Track.has_midi_input, Track.arrangement_clips, Track.create_midi_clip
#   (start_time, length) on newer Live 12 versions only, Track.delete_clip.
# - Clip.is_midi_clip, Clip.is_audio_clip, Clip.name (read/write),
#   Clip.start_time, Clip.end_time, Clip.length.
# - Clip.get_notes_extended(from_pitch, pitch_span, from_time, time_span):
#   note objects with pitch, start_time, duration, velocity, mute.
# - Clip.add_new_notes(tuple of Live.Clip.MidiNoteSpecification).
# - Clip.remove_notes_extended(from_pitch, pitch_span, from_time, time_span).
# Note times are beats (quarter notes) from the clip start. Pitches use Live's
# naming, where MIDI 60 is C3.

MAX_MIDI_CLIP_BEATS = 4096.0
MAX_NOTES_WRITTEN = 2000
MAX_NOTES_READ = 1000
DEFAULT_NOTE_VELOCITY = 100
# Reading or removing "every note" uses a time span far longer than any clip,
# since notes outside the clip's loop would otherwise be missed (a guess that
# Live accepts a span this large).
ALL_BEATS = 1000000.0
NOTE_FIELDS = ("pitch", "start_beats", "duration_beats", "velocity", "mute")
NOTES_HINT = (
    'Each note is {"pitch": 60 or "C3", "start_beats": 0, "duration_beats": 1, '
    '"velocity": 100, "mute": false}. Beats are quarter notes from the clip start.'
)
NOTE_NAMES = ("C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B")
_NOTE_LETTERS = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}
_NOTE_NAME = re.compile(r"^\s*([A-Ga-g])\s*([#b]?)\s*(-?\d+)\s*$")


def _pitch_name(pitch):
    """Live's name for a MIDI pitch: 60 is "C3", 0 is "C-2", 127 is "G8"."""

    return f"{NOTE_NAMES[pitch % 12]}{pitch // 12 - 2}"


def _parse_pitch(value):
    """A pitch from a whole number 0..127 or a note name such as "C3", "F#1", "Bb2"."""

    if isinstance(value, bool):
        raise InvalidValue("pitch must be a whole number from 0 to 127 or a note name like 'C3'")
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    if isinstance(value, int):
        pitch = value
    elif isinstance(value, str):
        match = _NOTE_NAME.match(value)
        if match is None:
            raise InvalidValue(
                f"pitch '{value}' is not a note name like 'C3' or 'F#1' (MIDI 60 is C3)"
            )
        letter, accidental, octave = match.groups()
        pitch = (int(octave) + 2) * 12 + _NOTE_LETTERS[letter.upper()]
        pitch += {"#": 1, "b": -1, "": 0}[accidental]
    else:
        raise InvalidValue("pitch must be a whole number from 0 to 127 or a note name like 'C3'")
    if not 0 <= pitch <= 127:
        raise InvalidValue(f"pitch {value!r} is outside 0..127 (C-2 to G8)")
    return pitch


def _number(value, label, minimum=None, above=None, maximum=None):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise InvalidValue(f"{label} must be a number, got {value!r}")
    if minimum is not None and value < minimum:
        raise InvalidValue(f"{label} must be at least {minimum:g}, got {value:g}")
    if above is not None and value <= above:
        raise InvalidValue(f"{label} must be greater than {above:g}, got {value:g}")
    if maximum is not None and value > maximum:
        raise InvalidValue(f"{label} must be at most {maximum:g}, got {value:g}")
    return float(value)


def _check_notes(notes, length=None):
    """Validate a ``notes`` list completely and return normalised notes.

    Raises ``InvalidValue`` naming the index of the first bad note, before
    anything is written. With ``length`` (the clip length in beats), a note
    that starts at or after it is refused.
    """

    if not isinstance(notes, (list, tuple)) or not notes:
        raise InvalidValue("notes must be a non-empty list of notes", NOTES_HINT)
    if len(notes) > MAX_NOTES_WRITTEN:
        raise InvalidValue(
            f"at most {MAX_NOTES_WRITTEN} notes can be written in one call, got {len(notes)}",
            "Write the notes in several calls with mode 'add'.",
        )
    checked = []
    for position, note in enumerate(notes):
        try:
            checked.append(_check_note(note, length))
        except InvalidValue as exc:
            raise InvalidValue(f"note {position}: {exc}", exc.hint or NOTES_HINT) from exc
    return checked


def _check_note(note, length):
    if not isinstance(note, dict):
        raise InvalidValue("a note must be an object")
    unknown = [key for key in note if key not in NOTE_FIELDS]
    if unknown:
        raise InvalidValue(
            f"unknown field {unknown[0]!r}; the fields are {', '.join(NOTE_FIELDS)}"
        )
    if "pitch" not in note:
        raise InvalidValue("missing 'pitch'")
    pitch = _parse_pitch(note["pitch"])
    if "start_beats" not in note:
        raise InvalidValue("missing 'start_beats'")
    if "duration_beats" not in note:
        raise InvalidValue("missing 'duration_beats'")
    start = _number(note["start_beats"], "start_beats", minimum=0.0)
    duration = _number(note["duration_beats"], "duration_beats", above=0.0)
    velocity = note.get("velocity", DEFAULT_NOTE_VELOCITY)
    if isinstance(velocity, float) and velocity.is_integer():
        velocity = int(velocity)
    if isinstance(velocity, bool) or not isinstance(velocity, int) or not 1 <= velocity <= 127:
        raise InvalidValue(f"velocity must be a whole number from 1 to 127, got {velocity!r}")
    mute = note.get("mute", False)
    if not isinstance(mute, bool):
        raise InvalidValue(f"mute must be true or false, got {mute!r}")
    if length is not None and start >= length:
        raise InvalidValue(
            f"starts at beat {start:g}, at or after the end of the clip (length {length:g} "
            "beats), so it would never play",
            "Start notes inside the clip, or make the clip longer.",
        )
    return {
        "pitch": pitch,
        "start_beats": start,
        "duration_beats": duration,
        "velocity": velocity,
        "mute": mute,
    }


def _note_spec(pitch, start_time, duration, velocity, mute):
    """Build one ``Live.Clip.MidiNoteSpecification``. Replaced by tests."""

    try:
        import Live  # only exists inside Live

        return Live.Clip.MidiNoteSpecification(
            pitch=pitch,
            start_time=start_time,
            duration=duration,
            velocity=velocity,
            mute=mute,
        )
    except Exception as exc:
        raise NotSupported(
            f"this version of Live cannot build note specifications from a script ({exc})",
            "Write the notes in Live yourself.",
        ) from exc


def _is_midi(clip):
    value = _get(clip, "is_midi_clip")
    if value is None:
        return not bool(_get(clip, "is_audio_clip", False))
    return bool(value)


def _clip_length(clip):
    length = _get(clip, "length")
    if isinstance(length, (int, float)) and not isinstance(length, bool) and length > 0:
        return float(length)
    return float(clip.end_time) - float(clip.start_time)


def _require_midi_clip(clip, track):
    if not _is_midi(clip):
        raise InvalidValue(
            f"clip '{_str(clip.name)}' on '{_str(track.name)}' is an audio clip; only MIDI "
            "clips have notes",
            "Pick a MIDI clip from list_clips (is_midi is true).",
        )


def _read_notes(clip, from_pitch, pitch_span, from_time, time_span):
    read = getattr(clip, "get_notes_extended", None)
    if not callable(read):
        raise NotSupported(
            "this version of Live cannot read MIDI notes from a script "
            "(Clip.get_notes_extended is missing)",
            "Update Live, or read the notes in Live yourself.",
        )
    notes = []
    for note in _tuple(read(from_pitch, pitch_span, from_time, time_span)):
        pitch = _get(note, "pitch")
        if pitch is None:
            raise LiveOpsError("Live returned a note without a pitch")
        velocity = float(_get(note, "velocity", DEFAULT_NOTE_VELOCITY))
        notes.append(
            {
                "pitch": int(pitch),
                "start_beats": round(float(_get(note, "start_time", 0.0)), 6),
                "duration_beats": round(float(_get(note, "duration", 0.0)), 6),
                "velocity": int(velocity) if velocity == int(velocity) else round(velocity, 3),
                "mute": bool(_get(note, "mute", False)),
            }
        )
    notes.sort(key=lambda n: (n["start_beats"], n["pitch"]))
    return notes


def _all_notes(clip):
    return _read_notes(clip, 0, 128, 0.0, ALL_BEATS)


def _add_notes(clip, notes):
    add = getattr(clip, "add_new_notes", None)
    if not callable(add):
        raise NotSupported(
            "this version of Live cannot add MIDI notes from a script "
            "(Clip.add_new_notes is missing)",
            "Update Live, or write the notes in Live yourself.",
        )
    specs = tuple(
        _note_spec(
            pitch=note["pitch"],
            start_time=note["start_beats"],
            duration=note["duration_beats"],
            velocity=note["velocity"],
            mute=note["mute"],
        )
        for note in notes
    )
    add(specs)


def _notes_past_end(notes, length):
    return sum(1 for note in notes if note["start_beats"] + note["duration_beats"] > length)


def get_clip_notes(song, params):
    """Read the notes of an arrangement MIDI clip. Read-only: never changes the Set.

    Uses ``Clip.get_notes_extended(0, 128, from, span)`` for the range
    ``from_beats`` to ``to_beats`` (default the whole clip, ``Clip.length``).
    Notes come back sorted by start then pitch, at most ``MAX_NOTES_READ``;
    ``note_count`` is the number in the range. Guess, not checked in Live:
    that the time range selects notes by their start time, and that times
    are relative to the clip start. Not yet run in Live.
    """

    kind, index, track = resolve_track(song, _required(params, "track"))
    clip_index, clip = resolve_clip(track, kind, _required(params, "clip"))
    _require_midi_clip(clip, track)
    length = _clip_length(clip)
    start = 0.0
    end = length
    if params.get("from_beats") is not None:
        start = _number(params["from_beats"], "from_beats", minimum=0.0)
    if params.get("to_beats") is not None:
        end = _number(params["to_beats"], "to_beats")
    if end <= start:
        raise InvalidValue(
            f"to_beats ({end:g}) must be greater than from_beats ({start:g})",
            "Leave both out to read the whole clip.",
        )
    notes = _read_notes(clip, 0, 128, start, end - start)
    total = len(notes)
    shown = notes[:MAX_NOTES_READ]
    result = {
        "track": _track_ref_payload(kind, index, track),
        "clip": {"index": clip_index, "name": _str(clip.name), "length_beats": length},
        "from_beats": start,
        "to_beats": end,
        "note_count": total,
        "truncated": total > len(shown),
        "notes": [{"name": _pitch_name(n["pitch"]), **n} for n in shown],
    }
    if result["truncated"]:
        result["note"] = (
            f"Showing the first {len(shown)} of {total} notes. Read a smaller range with "
            "from_beats and to_beats to see the rest."
        )
    return result


def write_clip_notes(song, params):
    """Add notes to, or replace the notes of, an arrangement MIDI clip. Transformative.

    ``notes`` are checked completely before anything is written. ``mode``
    "add" (default) keeps the existing notes. "replace" removes every note
    first with ``Clip.remove_notes_extended``, and needs ``confirm=true`` if
    the clip has any. If adding fails after a removal, the removed notes are
    put back. Not yet run in Live.
    """

    kind, index, track = resolve_track(song, _required(params, "track"))
    clip_index, clip = resolve_clip(track, kind, _required(params, "clip"))
    _require_midi_clip(clip, track)
    mode = params.get("mode", "add")
    if mode not in ("add", "replace"):
        raise InvalidValue(f"mode must be 'add' or 'replace', got {mode!r}")
    confirm = params.get("confirm", False)
    if not isinstance(confirm, bool):
        raise InvalidValue("confirm must be true or false")
    length = _clip_length(clip)
    notes = _check_notes(_required(params, "notes"), length)

    existing = _all_notes(clip) if mode == "replace" else []
    if existing and not confirm:
        raise NeedsConfirmation(
            f"mode 'replace' would remove the {len(existing)} existing notes of clip "
            f"'{_str(clip.name)}' on '{_str(track.name)}' before writing {len(notes)}. "
            "Nothing was changed."
        )
    removed = _replace_or_add(clip, notes, existing, track)
    after = len(_all_notes(clip))
    result = {
        "track": _track_ref_payload(kind, index, track),
        "clip": _clip_payload(clip_index, clip, _time_signature(song)),
        "mode": mode,
        "notes_written": len(notes),
        "notes_removed": removed,
        "note_count": after,
    }
    past = _notes_past_end(notes, length)
    if past:
        result["warning"] = (
            f"{past} note(s) end after the clip's end ({length:g} beats) and will be cut off "
            "when played."
        )
    return result


def _replace_or_add(clip, notes, existing, track):
    """Remove ``existing`` (a replace) then add ``notes``. Returns how many were removed."""

    removed = 0
    if existing:
        remove = getattr(clip, "remove_notes_extended", None)
        if not callable(remove):
            raise NotSupported(
                "this version of Live cannot remove MIDI notes from a script "
                "(Clip.remove_notes_extended is missing)",
                "Use mode 'add', or clear the clip in Live yourself.",
            )
        remove(0, 128, 0.0, ALL_BEATS)
        removed = len(existing)
    try:
        _add_notes(clip, notes)
    except Exception as exc:
        if not removed:
            raise
        # Fail closed: put the removed notes back rather than leave a clip
        # that lost its notes and gained none.
        try:
            _add_notes(clip, existing)
        except Exception as restore_exc:
            raise LiveOpsError(
                f"{exc}. Putting the {removed} removed notes back then failed too "
                f"({restore_exc}), so clip '{_str(clip.name)}' on '{_str(track.name)}' may be "
                "empty.",
                "Press Undo in Live to get the old notes back.",
            ) from exc
        message = f"{exc}. The {removed} removed notes were put back."
        if isinstance(exc, LiveOpsError):
            raise type(exc)(message, exc.hint) from exc
        raise LiveOpsError(message) from exc
    return removed


def create_midi_clip(song, params):
    """Create an arrangement MIDI clip, optionally named and filled. Additive.

    Uses ``Track.create_midi_clip(start_time, length)``, which only newer
    Live 12 versions have. The new clip is found by comparing
    ``Track.arrangement_clips`` before and after. If naming or writing notes
    fails, the clip is deleted again with ``Track.delete_clip`` when that
    exists. Not yet run in Live.
    """

    kind, index, track = resolve_track(song, _required(params, "track"))
    start = _number(_required(params, "start_beats"), "start_beats", minimum=0.0)
    length = _number(
        _required(params, "length_beats"),
        "length_beats",
        above=0.0,
        maximum=MAX_MIDI_CLIP_BEATS,
    )
    name = _new_name(params, "clip") if params.get("name") is not None else None
    notes = _check_notes(params["notes"], length) if params.get("notes") is not None else []
    if kind != "track" or not bool(_get(track, "has_midi_input", False)):
        raise InvalidValue(
            f"track '{_str(track.name)}' is not a MIDI track, so it cannot hold a MIDI clip",
            "Use a MIDI track, or create one with create_track.",
        )
    create = getattr(track, "create_midi_clip", None)
    if not callable(create):
        raise NotSupported(
            "this version of Live cannot create arrangement MIDI clips from a script "
            "(Track.create_midi_clip is missing)",
            "Update Live to a newer 12.x version, or draw the clip in Live yourself.",
        )
    before = _arrangement_clips(track, kind)
    end = start + length
    for existing in before:
        existing_start = float(existing.start_time)
        existing_end = float(existing.end_time)
        if existing_start < end and start < existing_end:
            raise InvalidValue(
                f"track '{_str(track.name)}' already has clip '{_str(existing.name)}' "
                f"from beat {existing_start:g} to {existing_end:g}, which overlaps "
                f"{start:g}..{end:g}",
                "Pick a free beat range from list_clips, or use write_clip_notes on the "
                "existing clip.",
            )
    try:
        create(start, length)
    except Exception as exc:
        raise LiveOpsError(
            f"Live could not create a MIDI clip on '{_str(track.name)}' at beat {start:g}: {exc}",
            "The spot may already hold a clip. Check list_clips.",
        ) from exc
    after = _arrangement_clips(track, kind)
    new_positions = [
        i for i, clip in enumerate(after) if not any(_same(clip, old) for old in before)
    ]
    if len(new_positions) != 1:
        raise LiveOpsError(
            f"Live did not report exactly one new clip on '{_str(track.name)}' after creating "
            f"one ({len(new_positions)} new)",
            CLIP_HINT,
        )
    position = new_positions[0]
    clip = after[position]
    try:
        if name is not None:
            clip.name = name
        if notes:
            _add_notes(clip, notes)
    except Exception as exc:
        _remove_new_clip(track, clip, exc)
    result = {
        "track": _track_ref_payload(kind, index, track),
        "clip": _clip_payload(position, clip, _time_signature(song)),
        "notes_written": len(notes),
    }
    if position < len(after) - 1:
        result["note"] = (
            f"Clips from index {position + 1} on moved down by one; use list_clips before "
            "referring to them by index."
        )
    return result


def _remove_new_clip(track, clip, exc):
    """Delete a clip that could not be set up, then raise ``exc`` with that said."""

    delete = getattr(track, "delete_clip", None)
    if not callable(delete):
        raise LiveOpsError(
            f"could not set up the new clip: {exc}. Track.delete_clip is missing, so the empty "
            f"clip '{_str(_get(clip, 'name'))}' is still on '{_str(track.name)}'.",
            "Delete the clip in Live, or press Undo.",
        ) from exc
    try:
        delete(clip)
    except Exception as delete_exc:
        raise LiveOpsError(
            f"could not set up the new clip: {exc}. Removing it then failed too "
            f"({delete_exc}), so it was NOT removed: it is still on '{_str(track.name)}'.",
            "Delete the clip in Live, or press Undo.",
        ) from exc
    message = (
        f"could not set up the new clip: {exc}. It was removed again; Live may still list "
        "this as an undo step that changes nothing."
    )
    if isinstance(exc, LiveOpsError):
        raise type(exc)(message, exc.hint) from exc
    raise LiveOpsError(message) from exc


# Helpers ------------------------------------------------------------------


def _without_return_prefix(name, return_index):
    """Drop a leading "A-" from a name for return A.

    Live shows a return's letter in front of its name, so storing "A-Room" on
    return A shows "A-A-Room" (seen in Live 12.4.16, issue #15). A different
    letter ("B-Room" on return A) is kept as the user typed it.
    """

    letter = chr(ord("A") + return_index) if return_index < 26 else None
    if letter and len(name) > 2 and name[:2].upper() == f"{letter}-":
        return name[2:].lstrip() or name
    return name


def _locate_track(song, target):
    if target is None:
        raise NotFound("no track is selected", SELECTION_HINT)
    for kind, index, track in _all_tracks(song):
        if _same(track, target):
            return kind, index, track
    raise NotFound(f"selected track '{_str(_get(target, 'name'))}' was not found", SELECTION_HINT)


def _is_rack(device):
    return bool(_get(device, "can_have_chains", False)) and _str(
        _get(device, "class_name", "")
    ).endswith("GroupDevice")


def _selected_or_first_rack(track, devices):
    selected = _get(_get(track, "view"), "selected_device")
    for device_index, device in enumerate(devices):
        if _same(device, selected) and _is_rack(device):
            return device_index, device, "selected_device"
    for device_index, device in enumerate(devices):
        if _is_rack(device):
            return device_index, device, "first_rack_on_track"
    raise NotFound(f"track '{_str(track.name)}' has no Rack", SELECTION_HINT)


def _macro_parameters(device):
    # parameters[0] is "Device On"; the macros follow in order. Live 11+ reports
    # one macros_mapped entry per macro, which tells how many there are.
    parameters = _tuple(device.parameters)[1:]
    mapped = _tuple(_get(device, "macros_mapped", None))
    if mapped:
        return parameters[: len(mapped)]
    return parameters[:MAX_RACK_MACROS]


def _all_tracks(song):
    items = [("track", i, t) for i, t in enumerate(_tuple(song.tracks))]
    items.extend(("return", i, t) for i, t in enumerate(_tuple(song.return_tracks)))
    items.append(("master", 0, song.master_track))
    return items


def _apply_routing(target, direction, wanted_type, wanted_channel, labels):
    """Set ``target.<direction>_routing_type`` (and channel) by display name.

    ``direction`` is "output" (a track) or "input" (a sidechain). ``labels``
    is (type label, channel label, what to call the type when it is put back).
    """

    type_label, channel_label, type_noun = labels
    if direction == "input":
        # list_devices shows only the current sidechain source, not the choices.
        hint = (
            "Use one of the names listed: they are every source Live offers this device "
            "right now."
        )
    else:
        hint = "Use one of the names listed, or list_tracks with detail 'full' for every choice."
    previous_type = getattr(target, f"{direction}_routing_type")
    setattr(
        target,
        f"{direction}_routing_type",
        _match_routing(
            getattr(target, f"available_{direction}_routing_types"),
            wanted_type,
            type_label,
            hint,
        ),
    )
    if wanted_channel is not None:
        # Channel options depend on the type, so match after setting it and
        # put the old type back if the channel does not exist.
        try:
            channel = _match_routing(
                getattr(target, f"available_{direction}_routing_channels"),
                wanted_channel,
                channel_label,
                hint,
            )
        except LiveOpsError as exc:
            setattr(target, f"{direction}_routing_type", previous_type)
            raise LiveOpsError(
                f"{exc}. The {type_noun} was put back; Live may still list this as an "
                "undo step that changes nothing.",
                exc.hint,
            ) from exc
        setattr(target, f"{direction}_routing_channel", channel)


def _match_routing(available, wanted, label, hint):
    options = _tuple(available)
    wanted_text = str(wanted).strip().lower()
    for option in options:
        if _str(_get(option, "display_name", "")).lower() == wanted_text:
            return option
    # Sidechain sources show a track number in front ("2-32 Pad Kit Jazz"),
    # so a bare track name also matches when exactly one option has it.
    numbered = [
        option
        for option in options
        if re.sub(r"^\d+-", "", _str(_get(option, "display_name", ""))).lower() == wanted_text
    ]
    if len(numbered) == 1:
        return numbered[0]
    names = ", ".join(_str(_get(option, "display_name", "")) for option in options)
    raise NotFound(f"no {label} '{wanted}'. Available: {names}", hint)


def _resolve_send(ref, return_names, send_count):
    if isinstance(ref, int) or (isinstance(ref, str) and ref.isdigit()):
        send_index = int(ref)
    elif isinstance(ref, str) and len(ref) == 1 and ref.isalpha():
        send_index = ord(ref.upper()) - ord("A")
    else:
        lowered = str(ref).lower()
        matches = [i for i, name in enumerate(return_names) if name.lower() == lowered]
        if not matches:
            raise NotFound(
                f"no return track '{ref}'. Returns: {', '.join(return_names)}", TRACK_HINT
            )
        send_index = matches[0]
    if not 0 <= send_index < send_count:
        raise NotFound(f"send {ref} is out of range ({send_count} sends)", TRACK_HINT)
    return send_index


def _parse_color(value):
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    text = str(value).strip().lstrip("#")
    if not re.fullmatch(r"[0-9a-fA-F]{6}", text):
        raise InvalidValue(f"color must be an RGB integer or '#RRGGBB', got '{value}'")
    return int(text, 16)


def _hex_color(value):
    if value is None:
        return None
    try:
        return f"#{int(value):06X}"
    except (TypeError, ValueError):
        return None


def _required(params, key):
    if params.get(key) is None:
        raise InvalidValue(f"missing required parameter '{key}'")
    return params[key]


def _int_or_error(text, label):
    try:
        return int(text)
    except (TypeError, ValueError) as exc:
        raise InvalidValue(f"{label} must be an integer, got '{text}'") from exc


def _get(target, name, default=None):
    try:
        return getattr(target, name, default)
    except Exception:
        return default


def _str(value):
    return "" if value is None else str(value)


def _same(a, b):
    """Whether two LOM references are the same Live object.

    Live hands out a new Python wrapper each time a property is read, so two
    reads of one device are not ``is``-identical; ``_live_ptr`` names the
    object underneath.
    """

    if a is b:
        return True
    pointer = _get(a, "_live_ptr")
    return pointer is not None and pointer == _get(b, "_live_ptr")


def _tuple(value):
    if value is None:
        return ()
    if isinstance(value, tuple):
        return value
    try:
        return tuple(value)
    except TypeError:
        return (value,)


_HANDLERS = {
    "ableton.list_tracks": list_tracks,
    "ableton.list_devices": list_devices,
    "ableton.get_device": get_device,
    "ableton.get_selected_rack_macros": get_selected_rack_macros,
    "ableton.set_rack_macro_value": set_rack_macro_value,
    "ableton.set_device_parameter": set_device_parameter,
    "ableton.set_track_output_routing": set_track_output_routing,
    "ableton.set_track_properties": set_track_properties,
    "ableton.set_device_properties": set_device_properties,
    "ableton.set_chain_properties": set_chain_properties,
    "ableton.set_mixer": set_mixer,
    "ableton.insert_device": insert_device,
    "ableton.create_return_track": create_return_track,
    "ableton.create_track": create_track,
    "ableton.delete_device": delete_device,
    "ableton.set_device_sidechain": set_device_sidechain,
    "ableton.list_clips": list_clips,
    "ableton.set_clip_gain": set_clip_gain,
    "ableton.set_clip_color": set_clip_color,
    "ableton.set_clip_name": set_clip_name,
    "ableton.create_midi_clip": create_midi_clip,
    "ableton.get_clip_notes": get_clip_notes,
    "ableton.write_clip_notes": write_clip_notes,
    "ableton.set_track_input": set_track_input,
    "ableton.select_track": select_track,
    "ableton.transport": transport,
    "ableton.browse_library": browse_library,
    "ableton.load_browser_item": load_browser_item,
    "ableton.batch": batch,
    "ableton.undo": undo,
}
