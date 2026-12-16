"""DawAdapter for the Abletonian Remote Script running inside Live (RFC 0003).

Each method sends the same ``ableton.*`` bridge method and params that the
MCP tools in ``server.py`` send today, so moving a tool onto this adapter
does not change what reaches Live. The wire protocol and the Remote Script
are unchanged.
"""

from __future__ import annotations

from typing import Any, Protocol

from abletonian.adapters.base import (
    AdapterHealth,
    AdapterRefused,
    AdapterUnavailable,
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
)
from abletonian.bridge.client import BridgeConnectionError, BridgeRefusedError

# Shown when an older Remote Script ignores a newer request field. Same text
# the tools return today.
OLD_SCRIPT_BATCH_WARNING = (
    "The Remote Script in Live is older and ran this batch as one undo "
    "step. Reinstall it to get one step per operation."
)
OLD_SCRIPT_INSERT_NAME_WARNING = (
    "The device was inserted, but Live does not show the name asked for; the "
    "Remote Script in Live may be older. Rename it with set_device_properties, "
    "or reinstall the Remote Script."
)
OLD_SCRIPT_UNDO_WARNING = (
    "The Remote Script in Live is older and undid only one step. "
    "Reinstall it to undo several at once."
)
# A level read answers within its window plus this: up to 5 s for Live to
# start the setup call (REQUEST_START_TIMEOUT_SECONDS) and a 5 s grace for
# slow ticks (LEVEL_READ_GRACE_SECONDS) in the Remote Script, plus slack.
LEVEL_READ_OVERHEAD_SECONDS = 12.0


class BridgeLike(Protocol):
    def request(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]: ...


class RemoteScriptAdapter:
    """Talks to the Remote Script over the framed bridge protocol."""

    def __init__(self, bridge: BridgeLike, target_daw: str = "ableton") -> None:
        self.bridge = bridge
        self.target_daw = target_daw
        self._health: AdapterHealth | None = None

    # Health and capabilities.

    def health(self) -> AdapterHealth:
        """Read daw.health now and remember it for capabilities()."""

        self._health = AdapterHealth.from_wire(
            self._call("daw.health", {"target_daw": self.target_daw})
        )
        return self._health

    def capabilities(self) -> frozenset[str]:
        """Capabilities from the last health read; reads health once if needed."""

        if self._health is None:
            self.health()
        assert self._health is not None
        return self._health.capabilities

    def known_capabilities(self) -> frozenset[str] | None:
        """Capabilities if health was already read, else None. Never calls Live."""

        return self._health.capabilities if self._health is not None else None

    def forget_health(self) -> None:
        """Drop the remembered health, for example after Live restarted."""

        self._health = None

    def reload_remote_script(self) -> dict[str, Any]:
        """Ask the Remote Script to reload live_ops.py. Forgets health,
        since the capabilities may have changed."""

        result = self._call("daw.reload", {})
        self._health = None
        return result

    # Read-only.

    def list_tracks(self, query: TrackQuery) -> dict[str, Any]:
        return self._send(query)

    def list_devices(self, query: DeviceQuery) -> dict[str, Any]:
        return self._send(query)

    def get_device(self, request: DeviceRead) -> dict[str, Any]:
        return self._send(request)

    def get_selected_rack_macros(self, ref: RackRef) -> dict[str, Any]:
        return self._send(ref)

    def list_clips(self, query: ClipQuery) -> dict[str, Any]:
        return self._send(query)

    def browse_library(self, query: BrowseQuery) -> dict[str, Any]:
        return self._send(query)

    def get_clip_notes(self, query: ClipNotesQuery) -> dict[str, Any]:
        return self._send(query)

    def plan_drum_rack_extraction(self) -> dict[str, Any]:
        return self._call("workflow.plan_drum_rack_extraction", {"target_daw": self.target_daw})

    # Realtime read.

    def read_levels(self, request: LevelRead) -> dict[str, Any]:
        # The bridge client must wait longer than the read takes, or it would
        # give up on an answer that is still coming.
        timeout = getattr(self.bridge, "timeout", None)
        needed = request.seconds + LEVEL_READ_OVERHEAD_SECONDS
        if isinstance(timeout, (int, float)) and timeout < needed:
            raise AdapterRefused(
                f"a {request.seconds:g} s level read needs a bridge timeout of at least "
                f"{needed:g} s, but it is {timeout:g} s; nothing was sent",
                code="bridge_timeout_too_short",
                hint="Read fewer seconds, or raise ABLETONIAN_BRIDGE_TIMEOUT (--bridge-timeout).",
            )
        try:
            return self._send(request)
        except AdapterUnavailable as exc:
            # The client's timeout text says Live may still apply a change;
            # a level read changes nothing, so say that instead.
            if not _timed_out(exc):
                raise
            raise AdapterUnavailable(
                f"timed out waiting for Live to finish the {request.seconds:g} s level read; "
                "read_levels only reads meters, so nothing was changed. Try again, or read "
                "fewer seconds or tracks"
            ) from exc

    # Changes to the Set.

    def set_device_parameter(self, change: ParameterChange) -> dict[str, Any]:
        return self._send(change)

    def set_track_output_routing(self, change: RoutingChange) -> dict[str, Any]:
        return self._send(change)

    def set_track_input(self, change: TrackInputChange) -> dict[str, Any]:
        return self._send(change)

    def set_track_properties(self, change: TrackPropertiesChange) -> dict[str, Any]:
        return self._send(change)

    def set_device_properties(self, change: DevicePropertiesChange) -> dict[str, Any]:
        return self._send(change)

    def set_chain_properties(self, change: ChainPropertiesChange) -> dict[str, Any]:
        return self._send(change)

    def set_mixer(self, change: MixerChange) -> dict[str, Any]:
        return self._send(change)

    def insert_device(self, change: DeviceInsert) -> dict[str, Any]:
        result = self._send(change)
        # An older script ignores name and keeps Live's default. Live may
        # normalise the name it stores (strip spaces), so compare stripped.
        if change.name is not None:
            device = result.get("device")
            shown = device.get("name") if isinstance(device, dict) else None
            if not isinstance(shown, str) or shown.strip() != change.name.strip():
                result = {**result, "warning": OLD_SCRIPT_INSERT_NAME_WARNING}
        return result

    def create_return_track(self, change: ReturnTrackCreate) -> dict[str, Any]:
        return self._send(change)

    def create_track(self, change: TrackCreate) -> dict[str, Any]:
        return self._send(change)

    def delete_device(self, change: DeviceDelete) -> dict[str, Any]:
        return self._send(change)

    def set_device_sidechain(self, change: SidechainChange) -> dict[str, Any]:
        return self._send(change)

    def set_clip_gain(self, change: ClipGainChange) -> dict[str, Any]:
        return self._send(change)

    def set_clip_color(self, change: ClipColorChange) -> dict[str, Any]:
        return self._send(change)

    def set_clip_name(self, change: ClipNameChange) -> dict[str, Any]:
        return self._send(change)

    def load_browser_item(self, change: BrowserLoad) -> dict[str, Any]:
        if change.drum_pad is not None:
            # An older Remote Script ignores drum_pad and would replace the
            # track's instrument instead, so require the capability. This
            # reads health once if it has not been read yet.
            if "load_browser_item_drum_pad" not in self.capabilities():
                raise AdapterRefused(
                    "the installed Remote Script does not support loading onto a Drum Rack "
                    "pad (no load_browser_item_drum_pad capability). Nothing was changed.",
                    "unsupported_by_script",
                    "Reinstall the Remote Script with scripts.install_remote_script, then "
                    "switch the Abletonian Control Surface slot to None and back in Live.",
                )
        return self._send(change)

    def select_track(self, request: TrackSelect) -> dict[str, Any]:
        return self._send(request)

    def set_rack_macro_value(self, request: RackMacroValueSet) -> dict[str, Any]:
        return self._send(request)

    def transport(self, request: TransportRequest) -> dict[str, Any]:
        return self._send(request)

    def create_midi_clip(self, change: MidiClipCreate) -> dict[str, Any]:
        return self._send(change)

    def write_clip_notes(self, change: ClipNotesWrite) -> dict[str, Any]:
        return self._send(change)

    def apply_batch(self, batch: Batch) -> dict[str, Any]:
        params: dict[str, Any] = {
            "operations": [
                {"method": _method(operation.OPERATION), "params": operation.params()}
                for operation in batch.operations
            ]
        }
        if not batch.atomic:
            params["atomic"] = False
        result = self._call("ableton.batch", params)
        # An older script ignores atomic=false and leaves out undo_steps.
        if not batch.atomic and "undo_steps" not in result:
            result = {**result, "warning": OLD_SCRIPT_BATCH_WARNING}
        return result

    def undo(self, request: UndoRequest) -> dict[str, Any]:
        params: dict[str, Any] = {}
        if request.count > 1:
            # Live's history also holds the musician's own edits. Refuse here
            # rather than rely on the Remote Script to refuse.
            if request.confirm is not True:
                raise AdapterRefused(
                    f"undoing {request.count} steps needs confirm=true",
                    code="confirmation_required",
                )
            params = {"count": request.count, "confirm": True}
        result = self._call("ableton.undo", params)
        # An older script ignores count and reports no steps.
        if request.count > 1 and "steps" not in result:
            result = {**result, "steps": 1, "warning": OLD_SCRIPT_UNDO_WARNING}
        return result

    def execute_drum_rack_extraction(self) -> dict[str, Any]:
        return self._call(
            "workflow.execute_drum_rack_extraction",
            {"target_daw": self.target_daw, "confirm": True},
        )

    # Transport.

    def _send(self, request: Any) -> dict[str, Any]:
        return self._call(_method(request.OPERATION), request.params())

    def _call(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        try:
            return self.bridge.request(method, params)
        except BridgeRefusedError as exc:
            # Keep the client's text exactly: it is what tools show today.
            raise AdapterRefused(
                exc.message or "unknown bridge error",
                code=exc.code or "bridge_error",
                hint=exc.hint,
                text=str(exc),
            ) from exc
        except BridgeConnectionError as exc:
            self._health = None
            raise AdapterUnavailable(str(exc)) from exc


def _timed_out(exc: BaseException) -> bool:
    """Whether a bridge error was caused by a socket timeout."""

    cause = exc.__cause__
    while cause is not None:
        if isinstance(cause, TimeoutError):
            return True
        cause = cause.__cause__
    return False


def _method(operation: str) -> str:
    return f"ableton.{operation}"
