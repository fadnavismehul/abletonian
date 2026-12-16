"""The DawAdapter interface between the MCP tools and a DAW (RFC 0003).

The MCP tools build the request objects below and hand them to an adapter.
An adapter translates them to its own transport: the Remote Script adapter
sends ``ableton.*`` bridge methods, the fake adapter changes in-memory state.
Request field names match today's MCP tool parameters and bridge params, so
moving a tool onto this interface does not change what reaches Live.

Results stay JSON objects for now (RFC 0003, "Results stay JSON objects").
Anything an adapter returns came from outside this process and must be
validated before the server builds on it.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping
from dataclasses import dataclass, field, fields
from typing import Any, ClassVar, Protocol, runtime_checkable

TrackRef = int | str
DeviceRef = int | str
# A raw number, display text ("-3 dB", "Auto"), or {"raw": number} for an
# explicit raw value. The Remote Script decides how a bare number is read.
ParameterValue = float | str | Mapping[str, float]


class AdapterError(RuntimeError):
    """Base class for errors raised by a DawAdapter."""


class AdapterUnavailable(AdapterError):
    """The DAW could not be reached, or did not answer in time."""


class AdapterRefused(AdapterError):
    """The DAW answered and refused the request."""

    def __init__(
        self,
        message: str,
        code: str = "adapter_error",
        hint: str | None = None,
        text: str | None = None,
    ):
        super().__init__(message)
        self.code = code
        self.hint = hint
        # The exact text to show, when the transport already formatted one.
        self.text = text

    def __str__(self) -> str:
        if self.text is not None:
            return self.text
        text = f"{self.code}: {super().__str__()}"
        return f"{text} Hint: {self.hint}" if self.hint else text


class UnsupportedOperation(AdapterError):
    """The adapter does not advertise the capability an operation needs."""

    def __init__(self, operation: str):
        super().__init__(f"this DAW adapter cannot {operation.replace('_', ' ')}")
        self.operation = operation


class AdapterResponseError(AdapterError):
    """The adapter returned data the server cannot trust or use."""


class _Request:
    """Shared behaviour for request objects: one dataclass per operation."""

    OPERATION: ClassVar[str]

    def params(self) -> dict[str, Any]:
        """Return the non-None fields as JSON-ready params."""

        out: dict[str, Any] = {}
        for item in fields(self):  # type: ignore[arg-type]
            value = getattr(self, item.name)
            if value is None:
                continue
            if isinstance(value, Mapping):
                value = dict(value)
            out[item.name] = value
        return out


# Read-only requests.


@dataclass(frozen=True)
class TrackQuery(_Request):
    OPERATION: ClassVar[str] = "list_tracks"

    include_returns: bool = True
    include_master: bool = True
    detail: str = "compact"
    name: str | None = None


@dataclass(frozen=True)
class DeviceQuery(_Request):
    OPERATION: ClassVar[str] = "list_devices"

    track: TrackRef | None = None
    # True lists every parameter ("full"); the MCP tool sends False by default.
    include_parameters: bool = True
    max_depth: int | None = None


@dataclass(frozen=True)
class DeviceRead(_Request):
    OPERATION: ClassVar[str] = "get_device"

    track: TrackRef
    device: DeviceRef
    # A name or substring, or a list of them; None returns every parameter.
    parameters: str | tuple[str, ...] | None = None

    def params(self) -> dict[str, Any]:
        out = super().params()
        if isinstance(self.parameters, tuple):
            out["parameters"] = list(self.parameters)
        return out


@dataclass(frozen=True)
class RackRef(_Request):
    OPERATION: ClassVar[str] = "get_selected_rack_macros"

    track: TrackRef | None = None
    device: DeviceRef | None = None


@dataclass(frozen=True)
class ClipQuery(_Request):
    """A track's Arrangement View clips."""

    OPERATION: ClassVar[str] = "list_clips"

    track: TrackRef


@dataclass(frozen=True)
class BrowseQuery(_Request):
    """List or search Live's browser (RFC 0005). Read-only.

    ``path`` is a root key such as "drums" or "sounds/Brass"; ``query`` is a
    name to search for under it. Limits match BROWSE_MAX_LIMIT in the Remote
    Script's live_ops.py, which checks them again.
    """

    OPERATION: ClassVar[str] = "browse_library"
    MAX_LIMIT: ClassVar[int] = 200

    path: str | None = None
    query: str | None = None
    limit: int = 50

    def __post_init__(self) -> None:
        if isinstance(self.limit, bool) or not isinstance(self.limit, int):
            raise ValueError("limit must be a whole number")
        if not 1 <= self.limit <= self.MAX_LIMIT:
            raise ValueError(f"limit must be from 1 to {self.MAX_LIMIT}, got {self.limit}")


@dataclass(frozen=True)
class ClipNotesQuery(_Request):
    """The notes of an arrangement MIDI clip, optionally within a range of beats."""

    OPERATION: ClassVar[str] = "get_clip_notes"

    track: TrackRef
    clip: int | str
    from_beats: float | None = None
    to_beats: float | None = None

    def __post_init__(self) -> None:
        if isinstance(self.clip, bool) or not isinstance(self.clip, (int, str)):
            raise ValueError("clip must be a clip index or name")
        if self.from_beats is not None and (
            isinstance(self.from_beats, bool)
            or not isinstance(self.from_beats, (int, float))
            or not math.isfinite(self.from_beats)
            or self.from_beats < 0
        ):
            raise ValueError("from_beats must be 0 or greater")
        if self.to_beats is not None and (
            isinstance(self.to_beats, bool)
            or not isinstance(self.to_beats, (int, float))
            or not math.isfinite(self.to_beats)
        ):
            raise ValueError("to_beats must be a number")
        if (
            self.from_beats is not None
            and self.to_beats is not None
            and self.to_beats <= self.from_beats
        ):
            raise ValueError("to_beats must be greater than from_beats")


# Realtime reads: they take wall-clock time and depend on playback, but do
# not change the Set or the transport.


@dataclass(frozen=True)
class LevelRead(_Request):
    """Sample track output meters for ``seconds`` while Live plays (issue #45).

    Values are Live meter positions 0..1, not dBFS. Limits match
    LEVEL_MIN_SECONDS, LEVEL_MAX_SECONDS and MAX_LEVEL_TRACKS in the Remote
    Script's live_ops.py, which checks them again.
    """

    OPERATION: ClassVar[str] = "read_levels"
    MIN_SECONDS: ClassVar[float] = 0.5
    MAX_SECONDS: ClassVar[float] = 10.0
    MAX_TRACKS: ClassVar[int] = 16

    tracks: tuple[TrackRef, ...] | None = None
    seconds: float = 4.0
    include_returns: bool = False
    include_main: bool = False

    def __post_init__(self) -> None:
        if self.tracks is not None:
            object.__setattr__(self, "tracks", tuple(self.tracks))
            if not self.tracks:
                raise ValueError("tracks must name at least one track, or be left out")
            if len(self.tracks) > self.MAX_TRACKS:
                raise ValueError(
                    f"read at most {self.MAX_TRACKS} tracks at once, got {len(self.tracks)}"
                )
        seconds = self.seconds
        if isinstance(seconds, bool) or not isinstance(seconds, (int, float)):
            raise ValueError("seconds must be a number")
        if not self.MIN_SECONDS <= seconds <= self.MAX_SECONDS:
            raise ValueError(
                f"seconds must be from {self.MIN_SECONDS} to {self.MAX_SECONDS}, got {seconds}"
            )

    def params(self) -> dict[str, Any]:
        out = super().params()
        if self.tracks is not None:
            out["tracks"] = list(self.tracks)
        return out


# Requests that change the Set. These are the ones a Batch may hold.


@dataclass(frozen=True)
class ParameterChange(_Request):
    OPERATION: ClassVar[str] = "set_device_parameter"

    track: TrackRef
    device: DeviceRef
    parameter: int | str
    value: ParameterValue


@dataclass(frozen=True)
class RoutingChange(_Request):
    OPERATION: ClassVar[str] = "set_track_output_routing"

    track: TrackRef
    routing_type: str
    routing_channel: str | None = None


@dataclass(frozen=True)
class SidechainChange(_Request):
    """Point a device's sidechain input at a source, by display name."""

    OPERATION: ClassVar[str] = "set_device_sidechain"

    track: TrackRef
    device: DeviceRef
    from_track: str
    channel: str | None = None


@dataclass(frozen=True)
class ClipGainChange(_Request):
    """Set an arrangement audio clip's gain, in dB ("-3 dB" or -3)."""

    OPERATION: ClassVar[str] = "set_clip_gain"

    track: TrackRef
    clip: int | str
    gain_db: float | str

    def __post_init__(self) -> None:
        # Not ParameterValue: a clip gain has no raw form, and {"raw": 0.7}
        # would otherwise be read as text and set 0.7 dB.
        value = self.gain_db
        if isinstance(value, bool) or not isinstance(value, (int, float, str)):
            raise ValueError("gain_db must be a number of dB or text such as '-3 dB'")


def _check_note_list(notes: Any) -> tuple[Mapping[str, Any], ...]:
    """Shape check for a ``notes`` argument; the Remote Script checks each note."""

    if isinstance(notes, (str, bytes)) or not isinstance(notes, (list, tuple)) or not notes:
        raise ValueError("notes must be a non-empty list of notes")
    if len(notes) > MAX_NOTES_PER_CALL:
        raise ValueError(
            f"at most {MAX_NOTES_PER_CALL} notes can be written in one call, got {len(notes)}"
        )
    for position, note in enumerate(notes):
        if not isinstance(note, Mapping):
            raise ValueError(f"note {position} must be an object")
    return tuple(notes)


# Matches MAX_NOTES_WRITTEN / MAX_MIDI_CLIP_BEATS in live_ops.py, which checks again.
MAX_NOTES_PER_CALL = 2000
MAX_MIDI_CLIP_BEATS = 4096.0


@dataclass(frozen=True)
class MidiClipCreate(_Request):
    """Create an arrangement MIDI clip, optionally named and filled with notes."""

    OPERATION: ClassVar[str] = "create_midi_clip"

    track: TrackRef
    start_beats: float
    length_beats: float
    name: str | None = None
    notes: tuple[Mapping[str, Any], ...] | None = None

    def __post_init__(self) -> None:
        if (
            isinstance(self.start_beats, bool)
            or not isinstance(self.start_beats, (int, float))
            or not math.isfinite(self.start_beats)
            or self.start_beats < 0
        ):
            raise ValueError("start_beats must be 0 or greater")
        if (
            isinstance(self.length_beats, bool)
            or not isinstance(self.length_beats, (int, float))
            or not math.isfinite(self.length_beats)
            or not 0 < self.length_beats <= MAX_MIDI_CLIP_BEATS
        ):
            raise ValueError(f"length_beats must be above 0 and at most {MAX_MIDI_CLIP_BEATS:g}")
        if self.name is not None and not isinstance(self.name, str):
            raise ValueError("name must be text")
        if self.notes is not None:
            object.__setattr__(self, "notes", _check_note_list(self.notes))

    def params(self) -> dict[str, Any]:
        out = super().params()
        if self.notes is not None:
            out["notes"] = [dict(note) for note in self.notes]
        return out


@dataclass(frozen=True)
class ClipNotesWrite(_Request):
    """Add notes to a MIDI clip, or replace its notes (mode "replace" needs confirm)."""

    OPERATION: ClassVar[str] = "write_clip_notes"

    track: TrackRef
    clip: int | str
    notes: tuple[Mapping[str, Any], ...]
    mode: str = "add"
    confirm: bool = False

    def __post_init__(self) -> None:
        if isinstance(self.clip, bool) or not isinstance(self.clip, (int, str)):
            raise ValueError("clip must be a clip index or name")
        object.__setattr__(self, "notes", _check_note_list(self.notes))
        if self.mode not in ("add", "replace"):
            raise ValueError(f"mode must be 'add' or 'replace', got {self.mode!r}")
        if not isinstance(self.confirm, bool):
            raise ValueError("confirm must be true or false")

    def params(self) -> dict[str, Any]:
        # Send confirm explicitly, as DeviceDelete does, so the request says
        # what it means.
        return {
            "track": self.track,
            "clip": self.clip,
            "notes": [dict(note) for note in self.notes],
            "mode": self.mode,
            "confirm": self.confirm is True,
        }


@dataclass(frozen=True)
class ClipColorChange(_Request):
    """Color one arrangement clip (``clip``) or every clip on a track (``all``).

    The color is exactly one of ``color`` ("#RRGGBB"), ``color_index`` or
    ``match_track`` (copy the track's own color_index).
    """

    OPERATION: ClassVar[str] = "set_clip_color"

    track: TrackRef
    clip: int | str | None = None
    all: bool | None = None
    color: str | None = None
    color_index: int | None = None
    match_track: bool | None = None

    def __post_init__(self) -> None:
        if self.clip is not None and (
            isinstance(self.clip, bool) or not isinstance(self.clip, (int, str))
        ):
            raise ValueError("clip must be an index or a name")
        if (self.clip is not None) == bool(self.all):
            raise ValueError("send exactly one of clip or all=true")
        if self.all is not None and not isinstance(self.all, bool):
            raise ValueError("all must be true or false")
        if self.match_track is not None and not isinstance(self.match_track, bool):
            raise ValueError("match_track must be true or false")
        if self.color_index is not None and (
            isinstance(self.color_index, bool) or not isinstance(self.color_index, int)
        ):
            raise ValueError("color_index must be a whole number")
        if self.color is not None and (
            not isinstance(self.color, str) or not re.fullmatch(r"#[0-9a-fA-F]{6}", self.color)
        ):
            raise ValueError("color must be '#RRGGBB'")
        chosen = [self.color, self.color_index, True if self.match_track else None]
        if sum(value is not None for value in chosen) != 1:
            raise ValueError("send exactly one of color, color_index or match_track=true")


@dataclass(frozen=True)
class ClipNameChange(_Request):
    """Rename one arrangement clip (``clip`` is an index, ``"#N"``, or unique name)."""

    OPERATION: ClassVar[str] = "set_clip_name"

    track: TrackRef
    clip: int | str
    name: str

    def __post_init__(self) -> None:
        if isinstance(self.clip, bool) or not isinstance(self.clip, (int, str)):
            raise ValueError("clip must be an index or a name")
        if not isinstance(self.name, str):
            raise ValueError("name must be text")


@dataclass(frozen=True)
class TrackPropertiesChange(_Request):
    OPERATION: ClassVar[str] = "set_track_properties"

    track: TrackRef
    name: str | None = None
    color: str | None = None
    color_index: int | None = None


@dataclass(frozen=True)
class TrackInputChange(_Request):
    """Set a regular track's input routing type, monitoring state and/or arm.

    At least one of ``routing_type``, ``monitoring`` (0..2 or "in"/"auto"/
    "off") and ``arm`` is required. ``confirm`` is needed to arm a track while
    Live is playing with recording on (the Remote Script checks that; in a
    batch every ``arm`` true needs it). The Remote Script's ``set_track_input``
    in live_ops.py checks the same rules again.
    """

    OPERATION: ClassVar[str] = "set_track_input"
    MONITORING_NAMES: ClassVar[tuple[str, ...]] = ("in", "auto", "off")

    track: TrackRef
    routing_type: str | None = None
    monitoring: int | str | None = None
    arm: bool | None = None
    confirm: bool = False

    def __post_init__(self) -> None:
        if isinstance(self.track, bool):
            raise ValueError("track must be an index or a name")
        if not isinstance(self.confirm, bool):
            raise ValueError("confirm must be true or false")
        if self.routing_type is not None and (
            not isinstance(self.routing_type, str) or not self.routing_type.strip()
        ):
            raise ValueError("routing_type must be non-empty text")
        monitoring = self.monitoring
        if monitoring is not None:
            if isinstance(monitoring, bool):
                valid = False
            elif isinstance(monitoring, int):
                valid = monitoring in (0, 1, 2)
            else:
                valid = (
                    isinstance(monitoring, str)
                    and monitoring.strip().lower() in self.MONITORING_NAMES
                )
            if not valid:
                raise ValueError("monitoring must be 0, 1, 2, 'in', 'auto' or 'off'")
        if self.arm is not None and not isinstance(self.arm, bool):
            raise ValueError("arm must be true or false")
        if self.routing_type is None and monitoring is None and self.arm is None:
            raise ValueError("send at least one of routing_type, monitoring, arm")

    def params(self) -> dict[str, Any]:
        out = super().params()
        # Send confirm only when true, so ordinary requests are unchanged.
        if self.confirm is True:
            out["confirm"] = True
        else:
            out.pop("confirm", None)
        return out


@dataclass(frozen=True)
class DevicePropertiesChange(_Request):
    """Rename a device; ``device`` may be a path inside racks."""

    OPERATION: ClassVar[str] = "set_device_properties"

    track: TrackRef
    device: DeviceRef
    name: str


@dataclass(frozen=True)
class ChainPropertiesChange(_Request):
    """Rename a rack chain; ``chain`` is a rack path plus a chain, "Rack/Piano"."""

    OPERATION: ClassVar[str] = "set_chain_properties"

    track: TrackRef
    chain: str
    name: str


@dataclass(frozen=True)
class MixerChange(_Request):
    OPERATION: ClassVar[str] = "set_mixer"

    track: TrackRef
    volume: ParameterValue | None = None
    panning: ParameterValue | None = None
    sends: Mapping[str, ParameterValue] | None = None
    mute: bool | None = None
    solo: bool | None = None


@dataclass(frozen=True)
class DeviceInsert(_Request):
    OPERATION: ClassVar[str] = "insert_device"

    track: TrackRef
    device_name: str
    index: int | None = None
    parameters: Mapping[str, ParameterValue] | None = None
    name: str | None = None


@dataclass(frozen=True)
class ReturnTrackCreate(_Request):
    OPERATION: ClassVar[str] = "create_return_track"

    name: str | None = None
    color: str | None = None


@dataclass(frozen=True)
class TrackCreate(_Request):
    """Add a MIDI or audio track. index None (or -1) appends after the last track."""

    OPERATION: ClassVar[str] = "create_track"

    kind: str
    name: str | None = None
    index: int | None = None
    color_index: int | None = None
    color: str | None = None


@dataclass(frozen=True)
class DeviceDelete(_Request):
    """Delete a device. Without confirm it is a preview and changes nothing."""

    OPERATION: ClassVar[str] = "delete_device"

    track: TrackRef
    device: DeviceRef
    confirm: bool = False

    def params(self) -> dict[str, Any]:
        # The bridge reads a missing confirm as a preview; send it explicitly
        # so the request says what it means.
        return {"track": self.track, "device": self.device, "confirm": self.confirm is True}


@dataclass(frozen=True)
class BrowserLoad(_Request):
    """Load a browser item onto a track (RFC 0005).

    ``item`` is a ``path`` from browse_library. Without ``confirm`` the Remote
    Script refuses when the load would replace the track's instrument. Not a
    Change: it is not batchable.

    ``drum_pad`` (a MIDI note 0..127 or a name such as "C1") loads onto that
    pad of a Drum Rack; ``device`` names the rack (index, name or path) and may
    be omitted when the track has exactly one. A pad that already has chains,
    or whose chains cannot be read, needs ``confirm``. The Remote Script must
    advertise ``load_browser_item_drum_pad``. Checked in Live 12.4.17 on
    2026-12-16 for empty and occupied pads (refusal, 0 -> 1 chains, one undo
    step); not shown: that a confirmed load replaces an occupied pad's chain.
    """

    OPERATION: ClassVar[str] = "load_browser_item"

    track: TrackRef
    item: str
    confirm: bool = False
    drum_pad: int | str | None = None
    device: int | str | None = None

    def __post_init__(self) -> None:
        if self.drum_pad is not None:
            pad = self.drum_pad
            if isinstance(pad, bool) or not isinstance(pad, (int, str)):
                raise ValueError("drum_pad must be a MIDI note 0..127 or a note name like 'C1'")
            if isinstance(pad, int) and not 0 <= pad <= 127:
                raise ValueError("drum_pad must be a MIDI note from 0 to 127")
            if isinstance(pad, str) and not pad.strip():
                raise ValueError("drum_pad must not be empty")
        if self.device is not None:
            device = self.device
            if isinstance(device, bool) or not isinstance(device, (int, str)):
                raise ValueError("device must be an index, name, or path")
            if isinstance(device, str) and not device.strip():
                raise ValueError("device must not be empty")
            if self.drum_pad is None:
                raise ValueError("device is only used together with drum_pad")

    def params(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "track": self.track,
            "item": self.item,
            "confirm": self.confirm is True,
        }
        if self.drum_pad is not None:
            pad = self.drum_pad
            out["drum_pad"] = pad.strip() if isinstance(pad, str) else pad
        if self.device is not None:
            device = self.device
            out["device"] = device.strip() if isinstance(device, str) else device
        return out


@dataclass(frozen=True)
class RackMacroValueSet(_Request):
    """Move one macro of a Rack, verified against the cockpit fingerprint."""

    OPERATION: ClassVar[str] = "set_rack_macro_value"
    MAX_MACROS: ClassVar[int] = 16

    track: TrackRef
    device: DeviceRef
    macro: int
    value: ParameterValue
    fingerprint: str

    def __post_init__(self) -> None:
        if isinstance(self.track, bool) or not isinstance(self.track, (int, str)):
            raise ValueError("track must be an index or name")
        if isinstance(self.device, bool) or not isinstance(self.device, (int, str)):
            raise ValueError("device must be an index, name, or path")
        if (
            isinstance(self.macro, bool)
            or not isinstance(self.macro, int)
            or not 1 <= self.macro <= self.MAX_MACROS
        ):
            raise ValueError(f"macro must be an integer from 1 to {self.MAX_MACROS}")
        if not isinstance(self.fingerprint, str) or not self.fingerprint.strip():
            raise ValueError("fingerprint must be a non-empty string")
        val = self.value
        if isinstance(val, bool):
            raise ValueError("value must be a number, display text, or {'raw': number}")
        if isinstance(val, (int, float)):
            if not math.isfinite(val):
                raise ValueError("value must be finite")
        elif isinstance(val, str):
            if not val.strip():
                raise ValueError("value text cannot be empty")
        elif isinstance(val, Mapping):
            if set(val.keys()) != {"raw"}:
                raise ValueError("value object must be {'raw': number}")
            raw = val["raw"]
            if isinstance(raw, bool) or not isinstance(raw, (int, float)) or not math.isfinite(raw):
                raise ValueError("raw value must be a finite number")
        else:
            raise ValueError("value must be a number, display text, or {'raw': number}")


@dataclass(frozen=True)
class TrackSelect(_Request):
    """Select a track (any kind) in Live's view. Not a Change: not batchable."""

    OPERATION: ClassVar[str] = "select_track"

    track: TrackRef

    def __post_init__(self) -> None:
        if isinstance(self.track, bool):
            raise ValueError("track must be an index or a name")


@dataclass(frozen=True)
class TransportRequest(_Request):
    """Read or control playback: ``action`` is "status", "play" or "stop".

    ``record`` (play only) turns on Live's record mode and needs
    ``confirm=True``, because it writes into the Live Set in real time.
    ``time_beats`` (play only) is where playback starts. Not a Change.
    """

    OPERATION: ClassVar[str] = "transport"
    ACTIONS: ClassVar[tuple[str, ...]] = ("status", "play", "stop")

    action: str = "status"
    time_beats: float | None = None
    record: bool = False
    confirm: bool = False

    def __post_init__(self) -> None:
        if self.action not in self.ACTIONS:
            raise ValueError(f"action must be one of {', '.join(self.ACTIONS)}")
        if not isinstance(self.confirm, bool):
            raise ValueError("confirm must be true or false")
        if not isinstance(self.record, bool):
            raise ValueError("record must be true or false")
        if self.record and self.action != "play":
            raise ValueError("record can only be used with action 'play'")
        if self.time_beats is not None:
            if self.action != "play":
                raise ValueError("time_beats can only be used with action 'play'")
            if (
                isinstance(self.time_beats, bool)
                or not isinstance(self.time_beats, (int, float))
                or not math.isfinite(self.time_beats)
                or self.time_beats < 0
            ):
                raise ValueError("time_beats must be a number of beats, 0 or more")

    def params(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "action": self.action,
            "record": self.record,
            "confirm": self.confirm,
        }
        if self.time_beats is not None:
            out["time_beats"] = float(self.time_beats)
        return out


Change = (
    ParameterChange
    | RoutingChange
    | TrackInputChange
    | TrackPropertiesChange
    | DevicePropertiesChange
    | ChainPropertiesChange
    | MixerChange
    | DeviceInsert
    | ReturnTrackCreate
    | TrackCreate
    | DeviceDelete
    | SidechainChange
    | ClipGainChange
    | ClipColorChange
    | ClipNameChange
    | MidiClipCreate
    | ClipNotesWrite
)

CHANGE_TYPES: tuple[type[_Request], ...] = (
    ParameterChange,
    RoutingChange,
    TrackInputChange,
    TrackPropertiesChange,
    DevicePropertiesChange,
    ChainPropertiesChange,
    MixerChange,
    DeviceInsert,
    ReturnTrackCreate,
    TrackCreate,
    DeviceDelete,
    SidechainChange,
    ClipGainChange,
    ClipColorChange,
    ClipNameChange,
    MidiClipCreate,
    ClipNotesWrite,
)


@dataclass(frozen=True)
class Batch:
    """Several changes. atomic=True asks for one undo step for the whole batch."""

    OPERATION: ClassVar[str] = "batch"

    operations: tuple[Change, ...]
    atomic: bool = True

    def __post_init__(self) -> None:
        # Store a tuple even when given a list, so the batch cannot change later.
        object.__setattr__(self, "operations", tuple(self.operations))
        if not self.operations:
            raise ValueError("a batch needs at least one operation")
        for operation in self.operations:
            if not isinstance(operation, CHANGE_TYPES):
                raise TypeError(f"a batch cannot hold {type(operation).__name__}")


@dataclass(frozen=True)
class UndoRequest(_Request):
    OPERATION: ClassVar[str] = "undo"
    MAX_COUNT: ClassVar[int] = 20

    count: int = 1
    confirm: bool = False

    def __post_init__(self) -> None:
        # Fail closed: a bad count must never reach Live as a plain Undo.
        if isinstance(self.count, bool) or not isinstance(self.count, int):
            raise ValueError("undo count must be a whole number")
        if not 1 <= self.count <= self.MAX_COUNT:
            raise ValueError(f"undo count must be from 1 to {self.MAX_COUNT}")


# Health.


@dataclass(frozen=True)
class AdapterHealth:
    """What an adapter says about itself, validated from its health answer."""

    target_daw: str
    adapter_type: str
    adapter_version: str
    protocol_version: str
    capabilities: frozenset[str]
    unsupported_capabilities: frozenset[str] = frozenset()
    daw_version: str | None = None
    raw: Mapping[str, Any] = field(default_factory=dict, compare=False)

    @classmethod
    def from_wire(cls, payload: Any) -> AdapterHealth:
        """Validate a ``daw.health`` result. Raises AdapterResponseError."""

        if not isinstance(payload, Mapping):
            raise AdapterResponseError("health answer must be a JSON object")
        text = {}
        for key in ("target_daw", "adapter_type", "adapter_version", "protocol_version"):
            value = payload.get(key)
            if not isinstance(value, str) or not value:
                raise AdapterResponseError(f"health answer has no valid {key!r}")
            text[key] = value
        daw_version = payload.get("live_version", payload.get("daw_version"))
        if daw_version is not None and not isinstance(daw_version, str):
            raise AdapterResponseError("health answer has a non-text DAW version")
        return cls(
            **text,
            capabilities=_names(payload.get("capabilities"), "capabilities"),
            unsupported_capabilities=_names(
                payload.get("unsupported_capabilities", []), "unsupported_capabilities"
            ),
            daw_version=daw_version,
            raw=dict(payload),
        )


def _names(value: Any, key: str) -> frozenset[str]:
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise AdapterResponseError(f"health answer {key!r} must be a list of names")
    return frozenset(value)


# The interface.


@runtime_checkable
class DawAdapter(Protocol):
    """One DAW connection. See docs/rfcs/0003-daw-adapter-and-safety-policy.md.

    Methods return the adapter's JSON result as a dict. They raise
    AdapterUnavailable, AdapterRefused, UnsupportedOperation, or
    AdapterResponseError; they never return an error as a result.
    """

    def health(self) -> AdapterHealth: ...

    def reload_remote_script(self) -> dict[str, Any]:
        """Reload the adapter's DAW-side code; the Set is not changed."""
        ...

    def capabilities(self) -> frozenset[str]: ...

    # Read-only: must not change the Set.
    def list_tracks(self, query: TrackQuery) -> dict[str, Any]: ...

    def list_devices(self, query: DeviceQuery) -> dict[str, Any]: ...

    def get_device(self, request: DeviceRead) -> dict[str, Any]: ...

    def get_selected_rack_macros(self, ref: RackRef) -> dict[str, Any]: ...

    def list_clips(self, query: ClipQuery) -> dict[str, Any]: ...

    def browse_library(self, query: BrowseQuery) -> dict[str, Any]: ...

    def get_clip_notes(self, query: ClipNotesQuery) -> dict[str, Any]: ...

    def plan_drum_rack_extraction(self) -> dict[str, Any]: ...

    # Realtime read: samples meters over time; must not change the Set or transport.
    def read_levels(self, request: LevelRead) -> dict[str, Any]: ...

    # Change the Set (DeviceDelete without confirm is a read-only preview).
    def set_device_parameter(self, change: ParameterChange) -> dict[str, Any]: ...

    def set_track_output_routing(self, change: RoutingChange) -> dict[str, Any]: ...

    def set_track_input(self, change: TrackInputChange) -> dict[str, Any]: ...

    def set_track_properties(self, change: TrackPropertiesChange) -> dict[str, Any]: ...

    def set_device_properties(self, change: DevicePropertiesChange) -> dict[str, Any]: ...

    def set_chain_properties(self, change: ChainPropertiesChange) -> dict[str, Any]: ...

    def set_mixer(self, change: MixerChange) -> dict[str, Any]: ...

    def insert_device(self, change: DeviceInsert) -> dict[str, Any]: ...

    def create_return_track(self, change: ReturnTrackCreate) -> dict[str, Any]: ...

    def create_track(self, change: TrackCreate) -> dict[str, Any]: ...

    def delete_device(self, change: DeviceDelete) -> dict[str, Any]: ...

    def set_device_sidechain(self, change: SidechainChange) -> dict[str, Any]: ...

    def set_clip_gain(self, change: ClipGainChange) -> dict[str, Any]: ...

    def set_clip_color(self, change: ClipColorChange) -> dict[str, Any]: ...

    def set_clip_name(self, change: ClipNameChange) -> dict[str, Any]: ...

    def load_browser_item(self, change: BrowserLoad) -> dict[str, Any]: ...

    def select_track(self, request: TrackSelect) -> dict[str, Any]: ...

    def set_rack_macro_value(self, request: RackMacroValueSet) -> dict[str, Any]: ...

    def transport(self, request: TransportRequest) -> dict[str, Any]: ...

    def create_midi_clip(self, change: MidiClipCreate) -> dict[str, Any]: ...

    def write_clip_notes(self, change: ClipNotesWrite) -> dict[str, Any]: ...

    def apply_batch(self, batch: Batch) -> dict[str, Any]: ...

    def undo(self, request: UndoRequest) -> dict[str, Any]: ...

    def execute_drum_rack_extraction(self) -> dict[str, Any]: ...
