"""MCP server construction for abletonian."""

from __future__ import annotations

import json
import webbrowser
from typing import Any, Literal

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations
from pydantic import StrictBool, StrictFloat, StrictInt, StrictStr

from abletonian.adapters.base import (
    AdapterError,
    AdapterResponseError,
    Batch,
    BrowseQuery,
    BrowserLoad,
    ChainPropertiesChange,
    ClipColorChange,
    ClipGainChange,
    ClipNameChange,
    ClipNotesQuery,
    ClipNotesWrite,
    ClipQuery,
    DawAdapter,
    DeviceDelete,
    DeviceInsert,
    DevicePropertiesChange,
    DeviceQuery,
    DeviceRead,
    LevelRead,
    MidiClipCreate,
    MixerChange,
    ParameterChange,
    RackMacroValueSet,
    RackRef,
    ReturnTrackCreate,
    RoutingChange,
    SidechainChange,
    TrackCreate,
    TrackInputChange,
    TrackPropertiesChange,
    TrackQuery,
    TrackSelect,
    TransportRequest,
    UndoRequest,
    UnsupportedOperation,
)
from abletonian.adapters.remote_script import RemoteScriptAdapter
from abletonian.bridge.client import BridgeClient
from abletonian.cockpit import CockpitError, MacroCockpitSpec, rack_fingerprint, render_cockpit_text
from abletonian.cockpit import generate_macro_cockpit as build_macro_cockpit
from abletonian.cockpit_html import render_cockpit_html
from abletonian.cockpit_store import CockpitStore, CockpitStoreError, write_text_atomic
from abletonian.config import AbletonianConfig
from abletonian.daws import get_daw_profile, list_daw_profiles
from abletonian.manual import list_manual_editions, lookup_manual, search_manual
from abletonian.mixing import MixingError
from abletonian.mixing import level_match_device as run_level_match_device
from abletonian.mixing import (
    set_threshold_for_gain_reduction as run_set_threshold_for_gain_reduction,
)
from abletonian.policy import OPERATIONS, PolicyRefused, SafetyPolicy


def _annotations(read_only: bool, destructive: bool, idempotent: bool) -> ToolAnnotations:
    return ToolAnnotations(
        read_only_hint=read_only,
        destructive_hint=destructive,
        idempotent_hint=idempotent,
        open_world_hint=False,
    )


# MCP tool annotations, so clients can tell reads from changes (for example
# to auto-approve reads). They are hints for the client; the confirm and undo
# rules are enforced by SafetyPolicy. Tools that reach the DAW take theirs
# from the operation table in policy.py; these two cover the rest.
# Read-only: never changes the Live Set or any file.
READ_ONLY = _annotations(read_only=True, destructive=False, idempotent=True)
# Writes a file outside the Live Set (cockpit JSON or HTML); the Set is untouched.
LOCAL_FILE = _annotations(read_only=False, destructive=False, idempotent=True)


def _op(name: str) -> ToolAnnotations:
    return OPERATIONS[name].annotations()


_BATCH_TYPES = {
    f"ableton.{kind.OPERATION}": kind
    for kind in (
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
}


def parse_batch(operations: list[dict[str, Any]]) -> tuple[Any, ...]:
    """Turn apply_batch's {"method", "params"} dicts into typed changes.

    Raises ValueError or TypeError with the position of the bad operation.
    """

    if not operations:
        raise ValueError("batch operations must be a non-empty list")
    parsed = []
    for position, operation in enumerate(operations):
        method = operation.get("method") if isinstance(operation, dict) else None
        kind = _BATCH_TYPES.get(method) if isinstance(method, str) else None
        if kind is None:
            raise ValueError(
                f"operation {position} has unsupported method {method!r}; "
                f"allowed: {', '.join(_BATCH_TYPES)}"
            )
        params = operation.get("params") or {}
        if not isinstance(params, dict):
            raise ValueError(f"operation {position}: params must be an object")
        try:
            parsed.append(kind(**{k: v for k, v in params.items() if v is not None}))
        except (TypeError, ValueError) as exc:
            raise ValueError(f"operation {position} ({method}): {exc}") from exc
    return tuple(parsed)


def build_mcp(
    config: AbletonianConfig,
    bridge: Any | None = None,
    cockpit_store: CockpitStore | None = None,
    open_url: Any = webbrowser.open,
    adapter: DawAdapter | None = None,
) -> MCPServer:
    """Build an MCP server named after the configured agent.

    adapter is the DAW connection. bridge is kept for one release: when given
    (and adapter is not), it is wrapped in a RemoteScriptAdapter.
    """

    mcp = MCPServer(config.agent_name)
    if adapter is None:
        bridge_client = bridge or BridgeClient(
            host=config.bridge_host,
            port=config.bridge_port,
            timeout=config.bridge_timeout,
        )
        adapter = RemoteScriptAdapter(bridge_client, target_daw=config.target_daw)
    daw: DawAdapter = adapter
    policy = SafetyPolicy(daw)
    target_profile = get_daw_profile(config.target_daw)
    store = cockpit_store or CockpitStore(config.resolved_cockpit_dir)
    # Cockpits generated in this session, so the user can choose to save one.
    recent_cockpits: dict[str, MacroCockpitSpec] = {}

    @mcp.tool(annotations=READ_ONLY)
    def get_agent_profile() -> str:
        """Return the configured abletonian agent profile."""

        profile: dict[str, Any] = {
            "agent_name": config.agent_name,
            "default_agent_name": "abletonian",
            "target_daw": target_profile.to_wire(),
            "bridge": {
                "host": config.bridge_host,
                "port": config.bridge_port,
                "timeout": config.bridge_timeout,
            },
            "stance": "safe, musician-facing DAW automation",
        }
        return json.dumps(profile, indent=2)

    @mcp.tool(annotations=READ_ONLY)
    def list_supported_daws() -> str:
        """List DAW targets known by abletonian and their adapter strategies."""

        return json.dumps([profile.to_wire() for profile in list_daw_profiles()], indent=2)

    @mcp.tool(annotations=READ_ONLY)
    def get_target_daw_profile() -> str:
        """Return the configured target DAW profile."""

        return json.dumps(target_profile.to_wire(), indent=2)

    @mcp.tool(annotations=READ_ONLY)
    def check_bridge_health() -> str:
        """Check whether the configured DAW bridge responds."""

        try:
            health = daw.health()
        except AdapterResponseError as exc:
            return f"Bridge answered, but its health report is not usable: {exc}"
        except AdapterError as exc:
            return f"Bridge unavailable: {exc}"
        return json.dumps(dict(health.raw), indent=2)

    @mcp.tool(annotations=_op("reload_remote_script"))
    def reload_remote_script() -> str:
        """Reload the Remote Script's live_ops.py inside Live, without the
        Control Surface None-and-back switch. The Set is not changed.

        The bridge also reloads live_ops.py by itself on the next request
        after the file changes, so this is for checking the reload worked
        (it lists the methods now loaded). bridge_server.py changes still
        need the manual switch; the result says when that is the case.
        """

        return run(
            "reload_remote_script",
            None,
            daw.reload_remote_script,
            prefix="Could not reload the Remote Script",
        )

    @mcp.tool(annotations=READ_ONLY)
    def lookup_ableton_manual(query: str, live_version: str = "12") -> str:
        """Return cited Ableton manual context for an indexed workflow query."""

        return json.dumps(lookup_manual(query, live_version), indent=2)

    @mcp.tool(annotations=READ_ONLY)
    def search_ableton_manual(
        query: str,
        live_version: str = "12",
        edition: str | None = None,
        limit: int = 5,
    ) -> str:
        """Search the locally fetched Ableton Live Reference Manual.

        Returns ranked sections with snippets and ableton.com citation links.
        edition pins a manual edition date (see list_ableton_manual_editions);
        the newest local edition is used by default.
        """

        return json.dumps(search_manual(query, live_version, edition, limit), indent=2)

    @mcp.tool(annotations=READ_ONLY)
    def list_ableton_manual_editions() -> str:
        """List the Ableton manual editions fetched into this checkout."""

        return json.dumps(list_manual_editions(), indent=2)

    @mcp.tool(annotations=_op("plan_drum_rack_extraction"))
    def plan_drum_rack_extraction() -> str:
        """Return a dry-run Drum Rack extraction plan from the configured bridge."""

        return run(
            "plan_drum_rack_extraction",
            None,
            daw.plan_drum_rack_extraction,
            prefix="Bridge unavailable",
        )

    @mcp.tool(annotations=_op("execute_drum_rack_extraction"))
    def execute_drum_rack_extraction(confirm: StrictBool = False) -> str:
        """Execute Drum Rack extraction after explicit confirmation."""

        return run(
            "execute_drum_rack_extraction",
            confirm,
            daw.execute_drum_rack_extraction,
            prefix="Bridge unavailable",
        )

    def run(name: str, request: Any, call: Any, prefix: str = "Bridge error") -> str:
        """Run one DAW operation through the policy and format the result."""

        try:
            result = policy.run(name, request, call)
        except PolicyRefused as exc:
            return str(exc)
        except UnsupportedOperation as exc:
            return (
                f"Not supported: {exc}, according to its last health report. Nothing was "
                "sent. If the Remote Script in Live was updated since, run "
                "check_bridge_health and try again."
            )
        except AdapterError as exc:
            return f"{prefix}: {exc}"
        return json.dumps(result, indent=2)

    def send(name: str, request: Any) -> str:
        return run(name, request, lambda: getattr(daw, name)(request))

    @mcp.tool(annotations=_op("list_tracks"))
    def list_tracks(
        include_returns: bool = True,
        include_master: bool = True,
        detail: str = "compact",
        name: str | None = None,
    ) -> str:
        """List tracks in the open Live Set: names, groups, colours, output routing,
        volume, pan, sends, mute/solo, and device names. Read-only.

        detail "compact" (default) gives levels as display text and leaves out
        routing options, so large sets fit; use "full" (ideally with name) for
        raw values and the available output routing choices. name keeps tracks
        whose name contains it.

        Track references used by other tools accept an index into this list's
        regular tracks, a track name, "A"/"B"/... or "return:N" for returns, and
        "main" for the main track.
        """

        return send(
            "list_tracks",
            TrackQuery(
                include_returns=include_returns,
                include_master=include_master,
                detail=detail,
                name=name,
            ),
        )

    @mcp.tool(annotations=_op("list_devices"))
    def list_devices(
        track: int | str | None = None,
        detail: str = "compact",
        include_parameters: bool | None = None,
        max_depth: int | None = None,
    ) -> str:
        """List devices on one track (or every track when track is omitted).
        Read-only: never changes the Live Set.

        detail "compact" (default) gives each device's name, path, class and
        on/off state, and each rack chain's name and device count, with no
        parameters. Devices inside racks are listed under their chains (and
        Drum Rack return chains) with a "path" that get_device,
        set_device_parameter and delete_device accept. Devices whose sidechain
        input Live exposes (Compressor) show "sidechain": {"on", "from",
        "channel"}. To read parameters, use
        get_device on one path (optionally with a parameter name filter).

        detail "full" (or include_parameters=true) adds every parameter of
        every device with raw value, range, display text and options. That is
        large: a track with a Drum Rack can reach megabytes (2.5 MB seen), so
        start with compact.

        max_depth (0-4, default 4) is how many rack levels have their chains
        expanded. max_depth=0 lists a Drum Rack's chains by index, name and
        device count only ("truncated": true), without their devices.
        """

        if detail not in ("compact", "full"):
            return f"detail must be 'compact' or 'full', got '{detail}'. Nothing was read."
        if include_parameters is None:
            include_parameters = detail == "full"
        return send(
            "list_devices",
            DeviceQuery(track=track, include_parameters=include_parameters, max_depth=max_depth),
        )

    @mcp.tool(annotations=_op("get_device"))
    def get_device(
        track: int | str,
        device: int | str,
        parameters: str | list[str] | None = None,
    ) -> str:
        """Read one device's parameters: raw value, display text, min/max range,
        and options for switches and menus. Read-only: never changes the Live
        Set.

        device is an index, a device name, or a path from list_devices, the
        same as set_device_parameter takes (for example "Drum Rack/Kick/Simpler"
        or "Drum Rack/4/Guiro Short"). parameters keeps only parameters whose
        name contains it (case-insensitive), or any of a list of names; omit it
        for all of them. Use this to check one value before or after setting
        it. Rack chains are listed by name and device count only.

        A device with more than 40 parameters (Operator has about 250) is too
        large to return in full, so when you give no parameters filter it
        comes back in a short form: each parameter has only index, name, value
        and display, and the result says "parameters_compact": true. Pass
        parameters (a name or a list of names) to get min/max ranges and
        options for just the ones you need.
        """

        wanted = tuple(parameters) if isinstance(parameters, list) else parameters
        return send("get_device", DeviceRead(track=track, device=device, parameters=wanted))

    @mcp.tool(annotations=_op("list_clips"))
    def list_clips(track: int | str) -> str:
        """List a track's clips in Arrangement View: index, name, start and end
        in beats and as Live's bar.beat.sixteenth position (from the song's
        current time signature), whether each is an audio clip, and for audio
        clips the gain with its display text ("-3.0 dB"). Session View clips
        are not listed. Read-only: never changes the Live Set.

        MIDI clips show "is_midi": true. The index is what set_clip_gain,
        set_clip_color, set_clip_name, get_clip_notes and write_clip_notes
        take as clip."""

        return send("list_clips", ClipQuery(track=track))

    @mcp.tool(annotations=_op("set_clip_gain"))
    def set_clip_gain(track: int | str, clip: int | str, gain_db: float | str) -> str:
        """Set an Arrangement View audio clip's gain (the clip's Gain, not the
        track volume). Changes the Live Set; one Live undo step.

        clip is the index from list_clips, or the clip's name if it is unique
        on the track. gain_db is a number of dB (-3) or text ("-3 dB",
        "-inf dB"). Live stores clip gain as 0..1, so the value that shows
        gain_db is searched for; the result reports the display Live shows.
        The search writes the gain about 130 times, which may be audible on a
        clip that is playing.
        MIDI clips have no gain. Splitting clips is not possible from here.
        """

        return send("set_clip_gain", ClipGainChange(track=track, clip=clip, gain_db=gain_db))

    @mcp.tool(annotations=_op("set_clip_color"))
    def set_clip_color(
        track: int | str,
        clip: StrictInt | str | None = None,
        all: StrictBool | None = None,
        color: str | None = None,
        color_index: int | None = None,
        match_track: StrictBool | None = None,
    ) -> str:
        """Color Arrangement View clips. Changes the Live Set; one Live undo step.

        Pick the clips with clip (the index from list_clips, or a unique clip
        name) or all=true for every clip on the track; send exactly one of
        them. Pick the color with exactly one of color ("#RRGGBB", which Live
        snaps to the nearest palette color), color_index (a palette slot) or
        match_track=true (copy the track's own color_index). Returns each
        clip's color before and after.
        """

        return send(
            "set_clip_color",
            ClipColorChange(
                track=track,
                clip=clip,
                all=all,
                color=color,
                color_index=color_index,
                match_track=match_track,
            ),
        )

    @mcp.tool(annotations=_op("set_clip_name"))
    def set_clip_name(track: int | str, clip: StrictInt | str, name: str) -> str:
        """Rename an Arrangement View clip. Changes the Live Set; one Live undo step.

        clip is the index from list_clips (or "#N"), or a unique clip name on
        the track. name is the new clip name (may be empty).
        """

        return send("set_clip_name", ClipNameChange(track=track, clip=clip, name=name))

    @mcp.tool(annotations=_op("get_clip_notes"))
    def get_clip_notes(
        track: int | str,
        clip: StrictInt | str,
        from_beats: float | None = None,
        to_beats: float | None = None,
    ) -> str:
        """Read the notes of an Arrangement View MIDI clip. Read-only: never
        changes the Live Set.

        clip is the index from list_clips, or the clip's name if it is unique
        on the track. Audio clips have no notes and are refused. Times are in
        beats from the start of the clip: 1 beat is a quarter note, so in 4/4
        a bar is 4 beats and bar 1 starts at beat 0. from_beats and to_beats
        (both optional) read only that range; leave them out for the whole
        clip.

        Each note has pitch (0 to 127), name (Live's convention, where MIDI 60
        is C3), start_beats, duration_beats, velocity and mute, sorted by start
        then pitch. At most 1000 notes are returned; if there are more it says
        "truncated": true and gives note_count for the whole range, so read a
        smaller range. On a Drum Rack track the pitches are the pads: they are
        plain note numbers, so the name is just the note, not the pad's name.
        """

        try:
            request = ClipNotesQuery(
                track=track, clip=clip, from_beats=from_beats, to_beats=to_beats
            )
        except (TypeError, ValueError) as exc:
            return f"{exc}. Nothing was read."
        return send("get_clip_notes", request)

    @mcp.tool(annotations=_op("create_midi_clip"))
    def create_midi_clip(
        track: int | str,
        start_beats: float,
        length_beats: float,
        name: str | None = None,
        notes: list[dict[str, Any]] | None = None,
    ) -> str:
        """Create a new MIDI clip in Arrangement View on a MIDI track, and
        optionally name it and fill it with notes. Additive; one Live undo
        step. Needs a newer Live 12 version that can create arrangement
        clips from a script; otherwise it says so and nothing changes.

        start_beats is where the clip starts and length_beats how long it is
        (at most 4096). Beats are quarter notes: in 4/4 a bar is 4 beats, and
        bar 1 starts at beat 0, so bar 5 starts at beat 16. The track must be
        a MIDI track and the spot must be free. notes use the same shape as
        write_clip_notes (see it), with times in beats from the clip start.
        If naming it or writing the notes fails, the new clip is removed
        again. Returns the clip as list_clips shows it and notes_written.
        """

        try:
            request = MidiClipCreate(
                track=track,
                start_beats=start_beats,
                length_beats=length_beats,
                name=name,
                notes=tuple(notes) if notes is not None else None,
            )
        except (TypeError, ValueError) as exc:
            return f"{exc}. Nothing was changed."
        return send("create_midi_clip", request)

    @mcp.tool(annotations=_op("write_clip_notes"))
    def write_clip_notes(
        track: int | str,
        clip: StrictInt | str,
        notes: list[dict[str, Any]],
        mode: Literal["add", "replace"] = "add",
        confirm: StrictBool = False,
    ) -> str:
        """Write notes into an Arrangement View MIDI clip. Changes the Live
        Set; one Live undo step.

        clip is the index from list_clips, or the clip's name if it is unique
        on the track; it must be a MIDI clip. notes is a list of at most 2000,
        each {"pitch", "start_beats", "duration_beats", "velocity", "mute"}:
        pitch is 0 to 127 or a note name such as "C3" or "F#1" (Live's
        convention: MIDI 60 is C3); start_beats is from the clip start, 0 or
        more; duration_beats is above 0; velocity is 1 to 127 (default 100);
        mute is optional (default false). Beats are quarter notes: in 4/4 a
        bar is 4 beats, and bar 1 starts at beat 0. A Drum Rack's pads are
        plain pitches (a standard kick is often C1), so check the pad
        layout with list_devices first. Every note is checked before any is
        written, and an error names the bad note's position; notes that
        start at or after the end of the clip are refused.

        mode "add" (default) keeps the clip's notes. mode "replace" removes
        every existing note first. If the clip already has notes, replace is
        refused until you pass confirm=true; the refusal says how many would
        go. Show the user that and pass confirm=true only if they agree.
        Live's Undo brings the old notes back. Returns notes_written,
        notes_removed and the clip's note_count afterwards.
        """

        try:
            request = ClipNotesWrite(
                track=track, clip=clip, notes=tuple(notes), mode=mode, confirm=confirm
            )
        except (TypeError, ValueError) as exc:
            return f"{exc}. Nothing was changed."
        return send("write_clip_notes", request)

    @mcp.tool(annotations=_op("browse_library"))
    def browse_library(
        path: str | None = None, query: str | None = None, limit: int = 50
    ) -> str:
        """Look through Live's browser (instruments, sounds, drums, audio and
        MIDI effects, Max for Live, plugins, clips, samples, packs, the user
        library, the project folder and user folders) to find something to
        load. Read-only: never changes the Live Set or what is selected.

        With no arguments it lists the top-level folders. path opens one: a
        folder name followed by sub-folders joined with "/", for example
        "drums", "sounds/Brass" or "user_library/Presets" ("Audio Effects"
        works for audio_effects). With query it searches item names under
        path (or everywhere if there is no path) for that text, ignoring
        case; the search stops after 5,000 items or 2 seconds and says so
        ("truncated": true), so give a path to search a smaller area.
        limit is how many items to return (default 50, at most 200).

        Each item has name, path, is_folder, is_loadable, is_device and uri.
        Pass an item's path, exactly as shown, to load_browser_item. Only
        items with is_loadable true can be loaded.
        """

        try:
            request = BrowseQuery(path=path, query=query, limit=limit)
        except (TypeError, ValueError) as exc:
            return f"{exc}. Nothing was read."
        return send("browse_library", request)

    @mcp.tool(annotations=_op("load_browser_item"))
    def load_browser_item(
        track: int | str,
        item: str,
        confirm: StrictBool = False,
        drum_pad: StrictInt | StrictStr | None = None,
        device: StrictInt | StrictStr | None = None,
    ) -> str:
        """Load an item from Live's browser onto a track: a preset, an
        instrument or effect rack, a sample, or a third-party plugin (VST or
        AU). Use insert_device to add one of Live's own devices by name; use
        this for everything else. Changes the Live Set; one Live undo step.

        Find the item first with browse_library (browse or search), then pass
        its path exactly as shown as item. The item must have is_loadable
        true. If a track already has devices and the item is an instrument or
        sound (anything outside Audio Effects and MIDI Effects), loading
        replaces the track's current instrument, so it is refused until you
        pass confirm=true; the refusal names the current devices. Show the
        user what would be replaced and set confirm=true only if they agree.
        On a track with no devices, or when loading an effect, no confirm is
        needed. Live's Undo brings the old instrument back.

        Items that are not devices and sit outside the device roots (samples,
        clips, packs, user_library, current_project, user_folders) also need
        confirm=true, even on a track with no devices, because loading them
        may add or replace clips. Items marked is_device are exempt.

        The result lists the track's devices before and after. Live may finish
        loading a moment after this returns, so call list_devices to confirm;
        a warning says when nothing visible changed yet. The track you name
        is selected only for the load; the earlier selection is put back.

        To load a sample or preset onto one pad of a Drum Rack, pass
        drum_pad: the pad's MIDI note (0..127) or a name like "C1" or "F#2"
        (Live's naming, where MIDI 60 is C3). device is the Drum Rack's index,
        name or path from list_devices; leave it out when the track has just
        one Drum Rack. The track-level replace rule does not apply then,
        because the Drum Rack is the device. An empty pad loads with no
        confirm. A pad that already has chains (or whose chains cannot be
        read) refuses until you pass confirm=true, because the load may
        replace them; the refusal names the pad and its chains, so show the
        user and ask. Items outside samples and the device folders still need
        confirm. The result has drum_pad with note, pitch_name, name,
        chains_before and chains_after, and a warning when the chain count did
        not change. Checked in Live 12.4.17 on 2026-12-16 for empty pads (a
        sample loads, chains 0 -> 1) and for the refusal on occupied pads; not
        shown yet: that a confirmed load replaces an occupied pad's chain.
        The Remote Script must be reinstalled to support drum_pad.
        """

        try:
            request = BrowserLoad(
                track=track, item=item, confirm=confirm, drum_pad=drum_pad, device=device
            )
        except ValueError as exc:
            return f"{exc}. Nothing was changed."
        return send("load_browser_item", request)

    @mcp.tool(annotations=_op("read_levels"))
    def read_levels(
        tracks: list[int | str] | None = None,
        seconds: float = 4.0,
        include_returns: bool = False,
        include_main: bool = False,
    ) -> str:
        """Watch track output meters for a few seconds of playback, to compare
        levels between tracks or check gain staging. Does not change the Live
        Set, and never starts or stops the transport: if Live is not playing
        it refuses (ask the user to press play), and if playback stops during
        the window it says so.

        tracks takes up to 16 track names or indexes (default: every regular
        track); include_returns and include_main add the return tracks and the
        main track. seconds is the window, 0.5 to 10 (default 4); the call
        takes that long. Pick a loud, representative part of the song.

        Per track it returns peak (highest meter reading), rms_of_samples (the
        root mean square of the readings, a rough loudness average, not a
        true signal RMS), hold_peak (Live's held peak meter), left/right peaks,
        and sample_count. Values are Live meter positions from 0.0 to 1.0, NOT
        dBFS; Live does not document how they map to dB, so do not convert
        them. Compare tracks with each other. A peak at or near 1.0 is a reason
        to check Live's meters for clipping (a guess that the top of the meter
        is near 0 dBFS; not confirmed). Device gain reduction is not read.
        Other tool calls wait while a read runs.
        """

        try:
            request = LevelRead(
                tracks=tuple(tracks) if tracks is not None else None,
                seconds=seconds,
                include_returns=include_returns,
                include_main=include_main,
            )
        except (TypeError, ValueError) as exc:
            return f"{exc}. Nothing was read."
        return send("read_levels", request)

    @mcp.tool(annotations=_op("set_device_parameter"))
    def set_device_parameter(
        track: int | str,
        device: int | str,
        parameter: int | str,
        value: float | str | dict[str, float],
    ) -> str:
        """Set a device parameter in the open Live Set.

        device is an index, a device name, or a path to a device inside racks
        from list_devices, such as "Instrument Rack/Piano/Reverb" or
        "Drum Rack/returns/0/Limiter". value is one of:

        - a string: what Live shows, such as "-3 dB", "2.5 kHz", "25L", "1.00",
          or an option or step name from list_devices "options" ("Off",
          "Auto", "1/8");
        - {"raw": n}: the raw value n within the parameter's min..max, exactly;
        - a bare number: the raw value, except where that is ambiguous. If
          the parameter shows plain numbers with no unit (EQ Eight Q) or
          numbered steps, and the number is also a display value at a
          different raw value, the call is refused and names both readings;
          send a string for the display value or {"raw": n} for the raw one.
          Outside the raw range such a number is read as display text. When
          raw and display agree (a 0..127 parameter showing "64") it is set.

        The result says how the value was read ("read_as") and, when a bare
        number was read as raw but Live shows something else, a "note" with
        both readings.
        """

        return send(
            "set_device_parameter",
            ParameterChange(track=track, device=device, parameter=parameter, value=value),
        )

    @mcp.tool(annotations=_op("set_track_output_routing"))
    def set_track_output_routing(
        track: int | str,
        routing_type: str,
        routing_channel: str | None = None,
    ) -> str:
        """Set a track's Audio To / MIDI To output by its display name, such as
        "Main" or a group track name. list_tracks shows the available names."""

        return send(
            "set_track_output_routing",
            RoutingChange(track=track, routing_type=routing_type, routing_channel=routing_channel),
        )

    @mcp.tool(annotations=_op("set_track_input"))
    def set_track_input(
        track: int | str,
        routing_type: str | None = None,
        monitoring: int | str | None = None,
        arm: StrictBool | None = None,
        confirm: StrictBool = False,
    ) -> str:
        """Set what a track listens to and whether it records: its input (Audio
        From / MIDI From), its monitoring, and its record arm. Changes the Live
        Set; one Live undo step.

        Send at least one of: routing_type, the input's display name as Live
        shows it, such as "Ext. In" (a wrong name returns the choices);
        monitoring, "in", "auto" or "off" (or 0, 1, 2); arm, true or false.
        Regular tracks only: return and main tracks have no input. A track that
        cannot be armed is refused. Everything is checked before anything is
        changed, and if a later change fails the earlier ones are put back.
        Arming a track while Live is playing with recording enabled (record
        mode or session record) starts recording onto it immediately, so that
        case needs confirm=true: check with the user first. Without it nothing
        is changed. Arming when Live is stopped or not recording, or a track
        that is already armed, does not need confirm. In apply_batch every
        set_track_input with arm=true needs confirm=true. The result shows the
        track's input, monitoring and arm state afterwards.
        """

        try:
            request = TrackInputChange(
                track=track,
                routing_type=routing_type,
                monitoring=monitoring,
                arm=arm,
                confirm=confirm,
            )
        except (TypeError, ValueError) as exc:
            return f"{exc}. Nothing was changed."
        return send("set_track_input", request)

    @mcp.tool(annotations=_op("select_track"))
    def select_track(track: int | str) -> str:
        """Select a track in Live, so the Live window shows it (including its
        devices) and tools that act on "the selected track" use it. Any track
        works, including return tracks and the main track.

        Changes only which track is selected: no clip, device or setting
        changes, and it is not an undo step. Returns the selected track.
        """

        try:
            request = TrackSelect(track=track)
        except (TypeError, ValueError) as exc:
            return f"{exc}. Nothing was changed."
        return send("select_track", request)

    @mcp.tool(annotations=_op("transport"))
    def transport(
        action: Literal["status", "play", "stop"] = "status",
        time_beats: float | None = None,
        record: StrictBool = False,
        confirm: StrictBool = False,
    ) -> str:
        """Check or control Live's playback.

        action "status" (default) only reads: whether Live is playing or
        recording, the song position in beats and the tempo. It changes
        nothing. "play" starts playback, from time_beats (quarter notes from
        the start of the song, 0 or more) when given, else from where Live is.
        "stop" stops playback and turns recording off.

        Playing and stopping do not change the music, but they change what the
        user hears, so only use them when asked. record=true with "play" turns
        on Live's record mode, which writes into the Live Set in real time
        (armed tracks record clips). That needs confirm=true: show the user
        what is armed and ask first. Without confirm=true nothing changes.
        Transport changes are not Live undo steps.
        """

        try:
            request = TransportRequest(
                action=action, time_beats=time_beats, record=record, confirm=confirm
            )
        except (TypeError, ValueError) as exc:
            return f"{exc}. Nothing was changed."
        return send("transport", request)

    @mcp.tool(annotations=_op("set_device_sidechain"))
    def set_device_sidechain(
        track: int | str,
        device: int | str,
        from_track: str,
        channel: str | None = None,
    ) -> str:
        """Point a Compressor's sidechain input (Audio From) at a source, such as
        a kick track. Changes the Live Set; one Live undo step.

        from_track is the source's display name as Live shows it, for example
        "2-32 Pad Kit Jazz" (a bare track name also works when it is unique);
        channel is the tap point, such as "Post FX" or "Pre FX". list_devices
        shows the current source under "sidechain"; a wrong name returns the
        available choices. This only sets the routing: turn the sidechain on
        with set_device_parameter ("S/C On" to "On") if it is off. Devices
        without a "sidechain" entry in list_devices cannot be set.
        """

        return send(
            "set_device_sidechain",
            SidechainChange(track=track, device=device, from_track=from_track, channel=channel),
        )

    @mcp.tool(annotations=_op("set_track_properties"))
    def set_track_properties(
        track: int | str,
        name: str | None = None,
        color: str | None = None,
        color_index: int | None = None,
    ) -> str:
        """Rename and/or recolour a track. color is "#RRGGBB" (Live snaps it to
        the nearest palette colour); color_index picks a palette slot directly."""

        return send(
            "set_track_properties",
            TrackPropertiesChange(track=track, name=name, color=color, color_index=color_index),
        )

    @mcp.tool(annotations=_op("set_device_properties"))
    def set_device_properties(track: int | str, device: int | str, name: str) -> str:
        """Rename a device on a track, or inside a rack by its path from
        list_devices (such as "Vocal Rack/Main/Compressor"). Changes the Live
        Set; Live's Undo reverts it.

        Use it to tell apart devices with the same name, for example two
        Compressors where one is a de-esser. Returns the name and path before
        and after: renaming can change the device's path (and a same-named
        sibling's), so use the new path from here or list_devices afterwards."""

        return send(
            "set_device_properties",
            DevicePropertiesChange(track=track, device=device, name=name),
        )

    @mcp.tool(annotations=_op("set_chain_properties"))
    def set_chain_properties(track: int | str, chain: str, name: str) -> str:
        """Rename a chain inside a rack. chain is the rack's path from
        list_devices followed by the chain name or index: "Vocal Rack/Main",
        "Drum Rack/returns/0" for a Drum Rack return chain, or
        "Synth/Pad/Inner Rack/Deep" for a rack inside a rack. Changes the Live
        Set; Live's Undo reverts it. Returns the name and path before and
        after; paths of devices in this chain change with it."""

        return send(
            "set_chain_properties",
            ChainPropertiesChange(track=track, chain=chain, name=name),
        )

    @mcp.tool(annotations=_op("set_mixer"))
    def set_mixer(
        track: int | str,
        volume: float | str | dict[str, float] | None = None,
        panning: float | str | dict[str, float] | None = None,
        sends: dict[str, float | str | dict[str, float]] | None = None,
        mute: bool | None = None,
        solo: bool | None = None,
    ) -> str:
        """Set a track's mixer: volume ("-6 dB" or raw 0..1), panning ("25L",
        "C", or raw -1..1), sends keyed by return name, letter, or index
        ({"A": "-12 dB"}), mute, and solo. A raw value can also be sent as
        {"raw": n}."""

        return send(
            "set_mixer",
            MixerChange(
                track=track, volume=volume, panning=panning, sends=sends, mute=mute, solo=solo
            ),
        )

    @mcp.tool(annotations=_op("insert_device"))
    def insert_device(
        track: int | str,
        device_name: str,
        index: int | None = None,
        parameters: dict[str, float | str | dict[str, float]] | None = None,
        name: str | None = None,
    ) -> str:
        """Insert a native Live device (for example "Utility", "EQ Eight",
        "Glue Compressor") by its browser name, using Track.insert_device
        (Live 12.3+). index is the chain position; omit it to append at the end.
        parameters are set on the new device right away, in order, e.g.
        {"Gain": "-3 dB"}; values are read as in set_device_parameter. name
        renames the new device, e.g. "De-esser" for a second Compressor. If
        the name, a parameter name or a value does not fit the new device, it
        is removed again and the error says why (Live may keep an undo step
        that changes nothing).
        To be sure of names and options, insert first, read list_devices,
        then use set_device_parameter."""

        return send(
            "insert_device",
            DeviceInsert(
                track=track,
                device_name=device_name,
                index=index,
                parameters=parameters,
                name=name,
            ),
        )

    @mcp.tool(annotations=_op("create_return_track"))
    def create_return_track(name: str | None = None, color: str | None = None) -> str:
        """Add a return track after the existing ones, optionally named and
        coloured ("#RRGGBB"). Additive. Every track gets a send to the new
        return; tell the user to check send levels. Live adds the letter
        itself, so pass "Room" (or "E-Room") for "E-Room"."""

        return send("create_return_track", ReturnTrackCreate(name=name, color=color))

    @mcp.tool(annotations=_op("create_track"))
    def create_track(
        kind: Literal["midi", "audio"],
        name: str | None = None,
        index: int | None = None,
        color_index: int | None = None,
        color: str | None = None,
    ) -> str:
        """Add a new, empty MIDI or audio track. Additive; one Live undo step.

        index is where it goes among the regular tracks (0 is first); omit it
        to add the track after the last one. Tracks after it move down one
        index, so refresh indexes with list_tracks. name, color ("#RRGGBB",
        snapped to Live's palette) and color_index (a palette slot) are
        optional; if they cannot be set, the new track is removed again.
        Returns the new track as list_tracks shows it. Group tracks cannot be
        created this way."""

        return send(
            "create_track",
            TrackCreate(kind=kind, name=name, index=index, color_index=color_index, color=color),
        )

    @mcp.tool(annotations=_op("delete_device"))
    def delete_device(track: int | str, device: int | str, confirm: StrictBool = False) -> str:
        """Delete a device from a track, or from inside a rack by its path
        (see list_devices). Destructive.

        Without confirm=true nothing changes: it returns the device and its
        current settings so you can show the user what would be removed. Only
        pass confirm=true after the user agrees. Live's Undo brings it back."""

        return send("delete_device", DeviceDelete(track=track, device=device, confirm=confirm))

    @mcp.tool(annotations=_op("batch"))
    def apply_batch(operations: list[dict[str, Any]], atomic: StrictBool = True) -> str:
        """Run several changes in one go.

        Each operation is {"method": ..., "params": {...}}. Methods:
        ableton.set_device_parameter, ableton.set_track_output_routing,
        ableton.set_track_properties, ableton.set_device_properties,
        ableton.set_chain_properties, ableton.set_mixer, ableton.insert_device,
        ableton.create_return_track, ableton.create_track, ableton.delete_device
        (needs "confirm": true), ableton.set_device_sidechain, ableton.set_clip_gain,
        ableton.set_clip_color, ableton.set_clip_name, ableton.create_midi_clip,
        ableton.write_clip_notes (mode "replace" needs "confirm": true),
        ableton.set_track_input (arming a track while Live is playing with
        recording enabled starts recording at once, so in a batch every
        set_track_input with "arm": true needs "confirm": true).
        params use the same names as the matching tools. The batch stops at the
        first failure and reports what completed.

        With atomic true (default) the whole batch is one Live undo step, or two
        when it mixes parameter value changes (set_device_parameter, set_mixer,
        insert_device with parameters) with other changes, because Live keeps
        parameter changes as a separate step; the result's undo_steps says
        "one" or "two". With atomic false each operation is its own undo step, so the user can undo
        them one at a time (undo_last_change with a count).
        """

        try:
            batch = Batch(operations=parse_batch(operations), atomic=atomic)
        except (TypeError, ValueError) as exc:
            return f"{exc}. Nothing was changed."
        return run("batch", batch, lambda: daw.apply_batch(batch))

    @mcp.tool(annotations=_op("undo"))
    def undo_last_change(count: int = 1, confirm: StrictBool = False) -> str:
        """Run Live's Undo count times (1 to 20, default 1).

        With Remote Script 0.5.0 or later, each tool call that changes the Set
        is meant to be one undo step, and so is a whole apply_batch unless it
        ran with atomic false or mixed parameter changes with other changes
        (two steps). That is not exact: Live may split a call (an
        insert_device with parameters can become two steps), a failed call
        that was put back may still leave a step, and the musician's own edits
        in Live share the same history. Live labels every step "Custom
        Action", so it cannot say what each one was.

        So prefer count 1 and check the result with list_tracks or
        list_devices. count above 1 needs confirm=true, after telling the user
        it may also undo their own recent edits. Reports how many steps were
        undone.
        """

        if count < 1 or count > UndoRequest.MAX_COUNT:
            return f"count must be from 1 to {UndoRequest.MAX_COUNT}"
        request = UndoRequest(count=count, confirm=confirm)
        return send("undo", request)

    @mcp.tool(annotations=_op("get_selected_rack_macros"))
    def generate_macro_cockpit(
        track: int | str | None = None,
        device: int | str | None = None,
    ) -> str:
        """Generate a read-only Macro Cockpit for the selected Rack.

        Reads the rack's existing macros (never changes the Live Set) and
        returns a MacroCockpitSpec that groups and labels them, plus a text
        summary to show the user. Unmapped macros are left out. The cockpit is
        temporary. track and device pick a rack explicitly; by default the
        selected track's selected Rack (or its first Rack) is used.
        """

        ref = RackRef(track=track, device=device)
        try:
            rack = policy.run(
                "get_selected_rack_macros", ref, lambda: daw.get_selected_rack_macros(ref)
            )
        except AdapterError as exc:
            return f"Bridge error: {exc}"
        try:
            health: dict[str, Any] | None = dict(daw.health().raw)
        except AdapterError:
            health = None
        try:
            spec = build_macro_cockpit(rack, health)
        except CockpitError as exc:
            return f"Could not build a cockpit from the rack data: {exc}"
        recent_cockpits[spec.id] = spec
        return json.dumps({"text": render_cockpit_text(spec), "cockpit": spec.to_wire()}, indent=2)

    @mcp.tool(annotations=LOCAL_FILE)
    def save_macro_cockpit(cockpit_id: str) -> str:
        """Save a Macro Cockpit generated in this session so it can be reopened later.

        Only call this when the user asks to keep the cockpit; cockpits are
        temporary by default. cockpit_id is the "id" from generate_macro_cockpit.
        Writes a JSON file in the cockpit folder; does not change the Live Set.
        """

        spec = recent_cockpits.get(cockpit_id)
        if spec is None:
            return (
                f"No cockpit {cockpit_id!r} was generated in this session. "
                "Generate it with generate_macro_cockpit, then save it."
            )
        try:
            saved = store.save(spec)
        except (CockpitStoreError, OSError) as exc:
            return f"Could not save the cockpit: {exc}"
        recent_cockpits[cockpit_id] = saved
        return json.dumps(
            {"saved": True, "id": saved.id, "saved_at": saved.saved_at, "folder": str(store.root)},
            indent=2,
        )

    @mcp.tool(annotations=READ_ONLY)
    def list_saved_macro_cockpits() -> str:
        """List saved Macro Cockpits (id, title, track, device, saved time)."""

        return json.dumps({"folder": str(store.root), "cockpits": store.list_saved()}, indent=2)

    @mcp.tool(annotations=_op("get_selected_rack_macros"))
    def open_macro_cockpit(cockpit_id: str, check_rack: bool = True) -> str:
        """Open a saved Macro Cockpit.

        With check_rack, the selected Rack is read (never changed) and compared
        with the rack the cockpit was made from. If they differ, the saved
        cockpit is returned with rack_matches false and a warning: tell the
        user, and offer to generate a fresh cockpit instead.
        """

        try:
            spec = store.load(cockpit_id)
        except CockpitStoreError as exc:
            return f"Could not open the cockpit: {exc}"
        result: dict[str, Any] = {"rack_matches": None, "warnings": []}
        if check_rack:
            try:
                rack = policy.run(
                    "get_selected_rack_macros",
                    RackRef(),
                    lambda: daw.get_selected_rack_macros(RackRef()),
                )
            except AdapterError as exc:
                result["warnings"].append(f"Could not read the selected rack to compare: {exc}")
            else:
                matches = rack_fingerprint(rack) == spec.source.get("fingerprint")
                result["rack_matches"] = matches
                if not matches:
                    device = (rack.get("device") or {}).get("name")
                    result["warnings"].append(
                        f"The selected rack ({device!r}) does not match this cockpit, which was "
                        f"made from {spec.source.get('device_name')!r} on "
                        f"{spec.source.get('track_name')!r}, or its macros changed since. "
                        "Values shown are from when it was saved."
                    )
        recent_cockpits[spec.id] = spec
        text = render_cockpit_text(spec)
        if result["warnings"]:
            text += "\n" + "\n".join(f"Warning: {w}" for w in result["warnings"])
        return json.dumps({"text": text, **result, "cockpit": spec.to_wire()}, indent=2)

    @mcp.tool(annotations=LOCAL_FILE)
    def show_macro_cockpit(cockpit_id: str, open_in_browser: bool = True) -> str:
        """Show a Macro Cockpit as a local web page.

        Works for a cockpit generated in this session or a saved one. Writes a
        self-contained HTML file next to the saved cockpits and, by default,
        opens it in the user's browser. The page only displays values; it does
        not read or change the Live Set.
        """

        spec = recent_cockpits.get(cockpit_id)
        if spec is None:
            try:
                spec = store.load(cockpit_id)
            except CockpitStoreError as exc:
                return f"Could not find the cockpit: {exc}"
        path = store.root / "views" / f"{spec.id}.html"
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            write_text_atomic(path, render_cockpit_html(spec))
        except OSError as exc:
            return f"Could not write the cockpit page: {exc}"
        opened = bool(open_url(path.resolve().as_uri())) if open_in_browser else False
        return json.dumps({"path": str(path), "opened_in_browser": opened}, indent=2)

    @mcp.tool(annotations=_op("set_rack_macro_value"))
    def set_rack_macro_value(
        track: StrictInt | StrictStr,
        device: StrictInt | StrictStr,
        macro: StrictInt,
        value: StrictFloat | StrictInt | StrictStr | dict[StrictStr, StrictFloat | StrictInt],
        fingerprint: StrictStr,
    ) -> str:
        """Move one macro of a Rack in real time (one Live undo step).

        Requires the rack fingerprint returned by generate_macro_cockpit or
        cockpit.rack_fingerprint so stale cockpits never move the wrong macro.
        macro is 1 to 16 (hidden or unmapped macros are refused). value accepts
        a raw number, display text (such as "0.0 dB"), or {"raw": <number>};
        out-of-range values raise an error and are never silently clamped.
        """

        try:
            request = RackMacroValueSet(
                track=track,
                device=device,
                macro=macro,
                value=value,
                fingerprint=fingerprint,
            )
        except ValueError as exc:
            return f"{exc}. Nothing was changed."
        return send("set_rack_macro_value", request)

    @mcp.tool(annotations=_op("level_match_device"))
    def level_match_device(
        track: StrictInt | StrictStr,
        device: StrictInt | StrictStr,
        seconds: StrictFloat | StrictInt = 4.0,
    ) -> str:
        """Gain-match an audio effect by comparing Active vs Bypassed meter levels.

        Playback must stay running on a representative loop for the two meter
        windows (seconds on, then seconds bypassed). Temporarily turns Device On
        Off while measuring and always restores Device On before returning.
        Adjusts Output (or Gain on Utility); refuses if bypassed, silent, MIDI,
        or lacking a continuous gain parameter.
        """

        try:
            return run(
                "level_match_device",
                {"track": track, "device": device, "seconds": seconds},
                lambda: run_level_match_device(
                    policy, track=track, device=device, seconds=float(seconds)
                ),
            )
        except MixingError as exc:
            return f"Could not level-match device: {exc}"

    @mcp.tool(annotations=_op("set_threshold_for_gain_reduction"))
    def set_threshold_for_gain_reduction(
        track: StrictInt | StrictStr,
        device: StrictInt | StrictStr,
        target_db: StrictFloat | StrictInt,
        seconds: StrictFloat | StrictInt = 4.0,
        tolerance_db: StrictFloat | StrictInt = 0.5,
        max_steps: StrictInt = 6,
    ) -> str:
        """Adjust a compressor's Threshold until playback reduction matches target_db.

        Samples a bypassed baseline first (always restoring Device On), then
        binary-searches Threshold over playback windows of seconds until
        measured meter reduction is within tolerance_db or max_steps finish.
        Restores the original Threshold if an error happens mid-search.
        """

        try:
            return run(
                "set_threshold_for_gain_reduction",
                {
                    "track": track,
                    "device": device,
                    "target_db": target_db,
                    "seconds": seconds,
                    "tolerance_db": tolerance_db,
                    "max_steps": max_steps,
                },
                lambda: run_set_threshold_for_gain_reduction(
                    policy,
                    track=track,
                    device=device,
                    target_db=float(target_db),
                    seconds=float(seconds),
                    tolerance_db=float(tolerance_db),
                    max_steps=max_steps,
                ),
            )
        except MixingError as exc:
            return f"Could not set threshold for gain reduction: {exc}"

    @mcp.tool(annotations=READ_ONLY)
    def draft_action_plan(goal: str) -> str:
        """Draft a non-destructive DAW action plan for a musical goal."""

        plan = {
            "goal": goal,
            "agent_name": config.agent_name,
            "target_daw": config.target_daw,
            "capabilities": list(target_profile.capabilities),
            "constraints": list(target_profile.constraints),
            "mode": "dry_run",
            "steps": [
                "Read the current project state before making changes.",
                "Check the target DAW capabilities before selecting tools.",
                "Create new tracks, clips, or patterns rather than overwriting existing material.",
                "Name generated material clearly so the user can inspect it.",
                "Ask for confirmation before destructive edits, exports, or device replacement.",
            ],
        }
        return json.dumps(plan, indent=2)

    return mcp
