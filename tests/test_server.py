import asyncio
import json
import unittest

import _bootstrap  # noqa: F401

from abletonian.adapters.fake import (
    FakeAbletonAdapter,
    FakeAbletonState,
    FakeRackDevice,
    FakeRackMacro,
    FakeTrack,
)
from abletonian.bridge.client import BridgeConnectionError, BridgeRefusedError
from abletonian.config import AbletonianConfig
from abletonian.server import build_mcp


class RecordingBridge:
    def __init__(self) -> None:
        self.requests: list[tuple[str, dict[str, object]]] = []

    def request(self, method: str, params: dict[str, object] | None = None) -> dict[str, object]:
        self.requests.append((method, params or {}))
        if method == "workflow.plan_drum_rack_extraction":
            return {"operation": "split_drum_rack", "mode": "dry_run"}
        if method == "workflow.execute_drum_rack_extraction":
            return {"operation": "split_drum_rack", "mode": "execute"}
        raise AssertionError(f"unexpected method: {method}")


def tool_text(result: object) -> str:
    return result.content[0].text  # type: ignore[attr-defined, no-any-return]


class FakeAdapterBridge:
    def __init__(self, adapter: FakeAbletonAdapter) -> None:
        self.adapter = adapter
        self.methods: list[str] = []

    def request(self, method: str, params: dict[str, object] | None = None) -> dict[str, object]:
        self.methods.append(method)
        return self.adapter.handle_request(method, params)


class RecordingOnlyBridge:
    def __init__(self) -> None:
        self.requests: list[tuple[str, dict[str, object]]] = []

    def request(self, method: str, params: dict[str, object] | None = None) -> dict[str, object]:
        self.requests.append((method, params or {}))
        return {"ok": True}


class DeleteDeviceToolTests(unittest.TestCase):
    """Review of PR #21: the tool must not turn "true", 1, "yes" into confirm=True."""

    def call(self, confirm: object) -> RecordingOnlyBridge:
        bridge = RecordingOnlyBridge()
        mcp = build_mcp(AbletonianConfig(), bridge=bridge)
        try:
            asyncio.run(
                mcp.call_tool("delete_device", {"track": 0, "device": 0, "confirm": confirm})
            )
        except Exception:  # noqa: BLE001 - a validation error is an acceptable refusal
            pass
        return bridge

    def test_non_boolean_confirm_never_reaches_the_bridge_as_true(self) -> None:
        for confirm in ("true", "yes", 1, "1", "on", "True"):
            with self.subTest(confirm=confirm):
                sent = [params.get("confirm") for _m, params in self.call(confirm).requests]
                self.assertNotIn(True, sent)

    def test_boolean_confirm_passes_through(self) -> None:
        self.assertEqual(self.call(True).requests[0][1]["confirm"], True)
        self.assertEqual(self.call(False).requests[0][1]["confirm"], False)


class ServerToolTests(unittest.TestCase):
    def test_generate_macro_cockpit_reads_rack_and_returns_spec_and_text(self) -> None:
        adapter = FakeAbletonAdapter(
            FakeAbletonState(
                live_version="12.4.16",
                tracks=(
                    FakeTrack(
                        id="t0",
                        name="Keys",
                        devices=(
                            FakeRackDevice("r", "Keys Rack", (FakeRackMacro(1, "Cutoff", 100.0),)),
                        ),
                    ),
                ),
                selected_track_id="t0",
            )
        )
        bridge = FakeAdapterBridge(adapter)
        mcp = build_mcp(AbletonianConfig(), bridge=bridge)

        result = json.loads(tool_text(asyncio.run(mcp.call_tool("generate_macro_cockpit", {}))))

        self.assertEqual(bridge.methods, ["ableton.get_selected_rack_macros", "daw.health"])
        self.assertEqual(result["cockpit"]["title"], "Keys Rack Macro Cockpit")
        self.assertEqual(result["cockpit"]["groups"][0]["id"], "tone")
        self.assertIn("[ 1] Cutoff", result["text"])

    def test_plan_drum_rack_extraction_delegates_to_bridge(self) -> None:
        bridge = RecordingBridge()
        mcp = build_mcp(AbletonianConfig(), bridge=bridge)

        result = asyncio.run(mcp.call_tool("plan_drum_rack_extraction", {}))

        self.assertEqual(
            bridge.requests,
            [("workflow.plan_drum_rack_extraction", {"target_daw": "ableton"})],
        )
        self.assertEqual(
            json.loads(tool_text(result)),
            {"operation": "split_drum_rack", "mode": "dry_run"},
        )

    def test_execute_drum_rack_extraction_requires_confirmation(self) -> None:
        bridge = RecordingBridge()
        mcp = build_mcp(AbletonianConfig(), bridge=bridge)

        result = asyncio.run(mcp.call_tool("execute_drum_rack_extraction", {}))

        self.assertIn("requires confirm=true", tool_text(result))
        self.assertEqual(bridge.requests, [])

    def test_execute_drum_rack_extraction_delegates_to_bridge_after_confirmation(self) -> None:
        bridge = RecordingBridge()
        mcp = build_mcp(AbletonianConfig(), bridge=bridge)

        result = asyncio.run(mcp.call_tool("execute_drum_rack_extraction", {"confirm": True}))

        self.assertEqual(
            bridge.requests,
            [("workflow.execute_drum_rack_extraction", {"target_daw": "ableton", "confirm": True})],
        )
        self.assertEqual(
            json.loads(tool_text(result)),
            {"operation": "split_drum_rack", "mode": "execute"},
        )

    def test_lookup_ableton_manual_returns_cited_result(self) -> None:
        mcp = build_mcp(AbletonianConfig())

        result = asyncio.run(
            mcp.call_tool(
                "lookup_ableton_manual",
                {
                    "query": "extract drum rack chains",
                    "live_version": "12",
                },
            )
        )
        payload = json.loads(tool_text(result))

        self.assertEqual(payload["status"], "ok")
        self.assertGreaterEqual(len(payload["citations"]), 1)


class PassthroughBridge:
    def __init__(self) -> None:
        self.requests: list[tuple[str, dict[str, object]]] = []

    def request(self, method: str, params: dict[str, object] | None = None) -> dict[str, object]:
        self.requests.append((method, params or {}))
        if method == "daw.health":
            return {
                "target_daw": "ableton",
                "adapter_type": "ableton_remote_script",
                "adapter_version": "0.13.0",
                "live_version": "12.4.17",
                "protocol_version": "abletonian.bridge.v1",
                "capabilities": ["load_browser_item", "load_browser_item_drum_pad"],
                "unsupported_capabilities": [],
            }
        return {"ok": True}


class LiveControlToolTests(unittest.TestCase):
    def test_insert_device_drops_unset_arguments(self) -> None:
        bridge = PassthroughBridge()
        mcp = build_mcp(AbletonianConfig(), bridge=bridge)

        asyncio.run(
            mcp.call_tool(
                "insert_device",
                {"track": "Kick", "device_name": "Utility", "parameters": {"Gain": "-3 dB"}},
            )
        )

        self.assertEqual(
            bridge.requests,
            [
                (
                    "ableton.insert_device",
                    {"track": "Kick", "device_name": "Utility", "parameters": {"Gain": "-3 dB"}},
                )
            ],
        )

    def test_parameter_values_keep_their_form(self) -> None:
        # Issue #43: a string is display text, {"raw": n} is raw, and a bare
        # number stays a number for the Remote Script to read.
        bridge = PassthroughBridge()
        mcp = build_mcp(AbletonianConfig(), bridge=bridge)
        target = {"track": "16 Vox", "device": 0, "parameter": "2 Q A"}

        for value in ("1.00", {"raw": 1.0}, 1):
            asyncio.run(mcp.call_tool("set_device_parameter", {**target, "value": value}))
        asyncio.run(
            mcp.call_tool(
                "insert_device",
                {"track": 0, "device_name": "EQ Eight", "parameters": {"2 Q A": {"raw": 0.5}}},
            )
        )

        values = [params.get("value") for _method, params in bridge.requests[:3]]
        self.assertEqual(values, ["1.00", {"raw": 1.0}, 1])
        self.assertIsInstance(values[0], str)
        self.assertEqual(bridge.requests[3][1]["parameters"], {"2 Q A": {"raw": 0.5}})

    def test_track_accepts_index_or_name(self) -> None:
        bridge = PassthroughBridge()
        mcp = build_mcp(AbletonianConfig(), bridge=bridge)

        asyncio.run(mcp.call_tool("set_track_output_routing", {"track": 3, "routing_type": "Main"}))
        asyncio.run(mcp.call_tool("set_mixer", {"track": "Vox", "sends": {"A": "-12 dB"}}))

        self.assertEqual(bridge.requests[0][1], {"track": 3, "routing_type": "Main"})
        self.assertEqual(bridge.requests[1][1], {"track": "Vox", "sends": {"A": "-12 dB"}})

    def test_list_devices_is_compact_by_default(self) -> None:
        """Issue #42: parameters only when asked for."""

        bridge = PassthroughBridge()
        mcp = build_mcp(AbletonianConfig(), bridge=bridge)

        asyncio.run(mcp.call_tool("list_devices", {"track": "Kit"}))
        asyncio.run(mcp.call_tool("list_devices", {"track": "Kit", "detail": "full"}))
        asyncio.run(mcp.call_tool("list_devices", {"track": "Kit", "include_parameters": True}))
        asyncio.run(mcp.call_tool("list_devices", {"max_depth": 0}))

        self.assertEqual(
            [params for _method, params in bridge.requests],
            [
                {"track": "Kit", "include_parameters": False},
                {"track": "Kit", "include_parameters": True},
                {"track": "Kit", "include_parameters": True},
                {"include_parameters": False, "max_depth": 0},
            ],
        )

    def test_list_devices_rejects_unknown_detail(self) -> None:
        bridge = PassthroughBridge()
        mcp = build_mcp(AbletonianConfig(), bridge=bridge)

        result = asyncio.run(mcp.call_tool("list_devices", {"detail": "everything"}))

        self.assertIn("detail must be", tool_text(result))
        self.assertEqual(bridge.requests, [])

    def test_rename_tools_send_track_target_and_name(self) -> None:
        bridge = PassthroughBridge()
        mcp = build_mcp(AbletonianConfig(), bridge=bridge)

        asyncio.run(
            mcp.call_tool(
                "set_device_properties", {"track": "Vox", "device": "#1", "name": "De-esser"}
            )
        )
        asyncio.run(
            mcp.call_tool(
                "set_chain_properties",
                {"track": "Vox", "chain": "Vocal Rack/returns/0", "name": "Room"},
            )
        )
        asyncio.run(
            mcp.call_tool(
                "insert_device",
                {"track": "Vox", "device_name": "Compressor", "name": "De-esser"},
            )
        )

        self.assertEqual(
            bridge.requests[:2],
            [
                (
                    "ableton.set_device_properties",
                    {"track": "Vox", "device": "#1", "name": "De-esser"},
                ),
                (
                    "ableton.set_chain_properties",
                    {"track": "Vox", "chain": "Vocal Rack/returns/0", "name": "Room"},
                ),
            ],
        )
        self.assertEqual(
            bridge.requests[2],
            (
                "ableton.insert_device",
                {"track": "Vox", "device_name": "Compressor", "name": "De-esser"},
            ),
        )

    def test_rename_tools_change_the_set_but_are_repeatable(self) -> None:
        mcp = build_mcp(AbletonianConfig(), bridge=PassthroughBridge())
        tools = {tool.name: tool for tool in asyncio.run(mcp.list_tools())}
        for name in ("set_device_properties", "set_chain_properties"):
            with self.subTest(tool=name):
                self.assertFalse(tools[name].annotations.read_only_hint)
                self.assertTrue(tools[name].annotations.idempotent_hint)

    def test_create_track_drops_unset_arguments(self) -> None:
        bridge = PassthroughBridge()
        mcp = build_mcp(AbletonianConfig(), bridge=bridge)

        asyncio.run(mcp.call_tool("create_track", {"kind": "midi"}))
        asyncio.run(
            mcp.call_tool(
                "create_track",
                {"kind": "audio", "name": "Vox Double", "index": 0, "color": "#FF0000"},
            )
        )

        self.assertEqual(
            bridge.requests,
            [
                ("ableton.create_track", {"kind": "midi"}),
                (
                    "ableton.create_track",
                    {"kind": "audio", "name": "Vox Double", "index": 0, "color": "#FF0000"},
                ),
            ],
        )

    def test_create_track_rejects_other_kinds_before_the_bridge(self) -> None:
        bridge = PassthroughBridge()
        mcp = build_mcp(AbletonianConfig(), bridge=bridge)

        with self.assertRaisesRegex(Exception, "'midi' or 'audio'"):
            asyncio.run(mcp.call_tool("create_track", {"kind": "group"}))
        self.assertEqual(bridge.requests, [])

    def test_get_device_sends_one_device_and_a_filter(self) -> None:
        bridge = PassthroughBridge()
        mcp = build_mcp(AbletonianConfig(), bridge=bridge)

        asyncio.run(
            mcp.call_tool(
                "get_device", {"track": 0, "device": "Kit/4/Guiro Short", "parameters": "Gain"}
            )
        )
        asyncio.run(
            mcp.call_tool("get_device", {"track": 0, "device": 1, "parameters": ["A", "B"]})
        )
        asyncio.run(mcp.call_tool("get_device", {"track": 0, "device": "Utility"}))

        self.assertEqual(
            bridge.requests,
            [
                (
                    "ableton.get_device",
                    {"track": 0, "device": "Kit/4/Guiro Short", "parameters": "Gain"},
                ),
                ("ableton.get_device", {"track": 0, "device": 1, "parameters": ["A", "B"]}),
                ("ableton.get_device", {"track": 0, "device": "Utility"}),
            ],
        )

    def test_batch_passes_operations_through(self) -> None:
        bridge = PassthroughBridge()
        mcp = build_mcp(AbletonianConfig(), bridge=bridge)
        operations = [{"method": "ableton.set_mixer", "params": {"track": 0, "mute": True}}]

        asyncio.run(mcp.call_tool("apply_batch", {"operations": operations}))

        self.assertEqual(bridge.requests, [("ableton.batch", {"operations": operations})])


class ToolAnnotationTests(unittest.TestCase):
    """Annotations follow the safety classes so clients can tell reads from changes."""

    def setUp(self) -> None:
        mcp = build_mcp(AbletonianConfig(), bridge=PassthroughBridge())
        self.tools = {tool.name: tool for tool in asyncio.run(mcp.list_tools())}

    def test_every_tool_is_annotated(self) -> None:
        for name, tool in self.tools.items():
            with self.subTest(tool=name):
                self.assertIsNotNone(tool.annotations)
                self.assertIsNotNone(tool.annotations.read_only_hint)

    def test_reads_are_read_only(self) -> None:
        reads = (
            "list_tracks",
            "list_devices",
            "get_device",
            "generate_macro_cockpit",
            "check_bridge_health",
        )
        for name in reads:
            with self.subTest(tool=name):
                self.assertTrue(self.tools[name].annotations.read_only_hint)

    def test_changes_are_not_read_only_and_deletes_are_destructive(self) -> None:
        for name in ("set_mixer", "insert_device", "delete_device", "apply_batch"):
            with self.subTest(tool=name):
                self.assertFalse(self.tools[name].annotations.read_only_hint)
        self.assertTrue(self.tools["delete_device"].annotations.destructive_hint)
        self.assertFalse(self.tools["insert_device"].annotations.destructive_hint)
        self.assertFalse(self.tools["insert_device"].annotations.idempotent_hint)


class ReloadToolTests(unittest.TestCase):
    def test_reload_tool_sends_daw_reload(self) -> None:
        bridge = PassthroughBridge()
        mcp = build_mcp(AbletonianConfig(), bridge=bridge)

        asyncio.run(mcp.call_tool("reload_remote_script", {}))

        self.assertIn("daw.reload", [method for method, _params in bridge.requests])

    def test_reload_tool_formats_adapter_errors(self) -> None:
        class FailingBridge:
            def __init__(self, exc: Exception) -> None:
                self.exc = exc

            def request(
                self, _method: str, _params: dict[str, object] | None = None
            ) -> dict[str, object]:
                raise self.exc

        for exc in (
            BridgeConnectionError("could not connect to 127.0.0.1:39877"),
            BridgeRefusedError(
                "live_error: syntax error", code="live_error", message="syntax error"
            ),
        ):
            with self.subTest(exc=type(exc).__name__):
                mcp = build_mcp(AbletonianConfig(), bridge=FailingBridge(exc))
                text = tool_text(asyncio.run(mcp.call_tool("reload_remote_script", {})))
                self.assertIn("Could not reload the Remote Script:", text)

    def test_reload_tool_refuses_when_health_lacks_capability(self) -> None:
        class OldHealthBridge:
            def __init__(self) -> None:
                self.requests: list[str] = []

            def request(
                self, method: str, _params: dict[str, object] | None = None
            ) -> dict[str, object]:
                self.requests.append(method)
                return {
                    "target_daw": "ableton",
                    "adapter_type": "ableton_remote_script",
                    "adapter_version": "0.7.2",
                    "protocol_version": "abletonian.bridge.v2",
                    "capabilities": ["list_tracks"],
                }

        bridge = OldHealthBridge()
        mcp = build_mcp(AbletonianConfig(), bridge=bridge)
        asyncio.run(mcp.call_tool("check_bridge_health", {}))
        text = tool_text(asyncio.run(mcp.call_tool("reload_remote_script", {})))
        self.assertIn("Not supported", text)
        self.assertEqual(bridge.requests, ["daw.health"])


class OldScriptBridge(PassthroughBridge):
    """A Remote Script from before per-step undo: ignores atomic and count."""

    def request(self, method: str, params: dict[str, object] | None = None) -> dict[str, object]:
        super().request(method, params)
        if method == "ableton.undo":
            return {"undone": True}
        return {"completed": [], "failed": None, "grouped_undo": True}


class UndoToolTests(unittest.TestCase):
    def call(self, bridge: PassthroughBridge, tool: str, args: dict[str, object]) -> str:
        mcp = build_mcp(AbletonianConfig(), bridge=bridge)
        result = asyncio.run(mcp.call_tool(tool, args))
        return result.content[0].text if hasattr(result, "content") else str(result)

    def test_non_atomic_batch_and_undo_count_reach_the_bridge(self) -> None:
        bridge = PassthroughBridge()
        operations = [{"method": "ableton.set_mixer", "params": {"track": 0, "mute": True}}]

        self.call(bridge, "apply_batch", {"operations": operations, "atomic": False})
        self.call(bridge, "undo_last_change", {"count": 3, "confirm": True})
        self.call(bridge, "undo_last_change", {})

        self.assertEqual(
            bridge.requests,
            [
                ("ableton.batch", {"operations": operations, "atomic": False}),
                ("ableton.undo", {"count": 3, "confirm": True}),
                ("ableton.undo", {}),
            ],
        )

    def test_undo_count_out_of_range_never_reaches_the_bridge(self) -> None:
        bridge = PassthroughBridge()

        text = self.call(bridge, "undo_last_change", {"count": 50})

        self.assertIn("1 to 20", text)
        self.assertEqual(bridge.requests, [])

    def test_an_older_remote_script_is_reported(self) -> None:
        operations = [{"method": "ableton.set_mixer", "params": {"track": 0, "mute": True}}]

        batch = self.call(
            OldScriptBridge(), "apply_batch", {"operations": operations, "atomic": False}
        )
        undo = self.call(OldScriptBridge(), "undo_last_change", {"count": 2, "confirm": True})

        self.assertIn("older", batch)
        self.assertIn("undid only one step", undo)

    def test_undoing_several_steps_needs_confirmation(self) -> None:
        bridge = PassthroughBridge()

        text = self.call(bridge, "undo_last_change", {"count": 3})

        self.assertIn("confirm=true", text)
        self.assertEqual(bridge.requests, [])


class SidechainToolTests(unittest.TestCase):
    def test_set_device_sidechain_reaches_the_bridge(self) -> None:
        bridge = PassthroughBridge()
        mcp = build_mcp(AbletonianConfig(), bridge=bridge)

        asyncio.run(
            mcp.call_tool(
                "set_device_sidechain",
                {"track": "Bass", "device": "Compressor", "from_track": "1-Kick"},
            )
        )

        self.assertEqual(
            bridge.requests,
            [
                (
                    "ableton.set_device_sidechain",
                    {"track": "Bass", "device": "Compressor", "from_track": "1-Kick"},
                )
            ],
        )

    def test_set_device_sidechain_is_a_change_and_can_be_batched(self) -> None:
        bridge = PassthroughBridge()
        mcp = build_mcp(AbletonianConfig(), bridge=bridge)
        tools = {tool.name: tool for tool in asyncio.run(mcp.list_tools())}
        self.assertFalse(tools["set_device_sidechain"].annotations.read_only_hint)

        operations = [
            {
                "method": "ableton.set_device_sidechain",
                "params": {"track": 1, "device": 0, "from_track": "Kick"},
            }
        ]
        asyncio.run(mcp.call_tool("apply_batch", {"operations": operations}))
        self.assertEqual(bridge.requests, [("ableton.batch", {"operations": operations})])


class MidiClipToolTests(unittest.TestCase):
    def setUp(self) -> None:
        self.bridge = PassthroughBridge()
        self.mcp = build_mcp(AbletonianConfig(), bridge=self.bridge)

    def test_annotations(self) -> None:
        tools = {tool.name: tool for tool in asyncio.run(self.mcp.list_tools())}
        self.assertTrue(tools["get_clip_notes"].annotations.read_only_hint)
        self.assertFalse(tools["create_midi_clip"].annotations.read_only_hint)
        self.assertFalse(tools["write_clip_notes"].annotations.read_only_hint)

    def test_midi_tools_reach_the_bridge(self) -> None:
        note = {"pitch": "C3", "start_beats": 0, "duration_beats": 1}
        asyncio.run(self.mcp.call_tool("get_clip_notes", {"track": 1, "clip": 0}))
        asyncio.run(
            self.mcp.call_tool(
                "create_midi_clip",
                {"track": 1, "start_beats": 0, "length_beats": 4, "name": "Riff", "notes": [note]},
            )
        )
        asyncio.run(
            self.mcp.call_tool(
                "write_clip_notes",
                {"track": 1, "clip": 0, "notes": [note], "mode": "replace", "confirm": True},
            )
        )
        self.assertEqual(
            self.bridge.requests,
            [
                ("ableton.get_clip_notes", {"track": 1, "clip": 0}),
                (
                    "ableton.create_midi_clip",
                    {
                        "track": 1,
                        "start_beats": 0,
                        "length_beats": 4,
                        "name": "Riff",
                        "notes": [note],
                    },
                ),
                (
                    "ableton.write_clip_notes",
                    {"track": 1, "clip": 0, "notes": [note], "mode": "replace", "confirm": True},
                ),
            ],
        )

    def test_midi_tools_can_be_batched_and_replace_needs_confirm(self) -> None:
        note = {"pitch": 60, "start_beats": 0, "duration_beats": 1}
        bad = [
            {
                "method": "ableton.write_clip_notes",
                "params": {"track": 1, "clip": 0, "notes": [note], "mode": "replace"},
            }
        ]
        res = asyncio.run(self.mcp.call_tool("apply_batch", {"operations": bad}))
        self.assertIn('needs "confirm": true', res.content[0].text)  # type: ignore[attr-defined]
        self.assertEqual(self.bridge.requests, [])

        good = [
            {
                "method": "ableton.create_midi_clip",
                "params": {"track": 1, "start_beats": 0, "length_beats": 4},
            },
            {
                "method": "ableton.write_clip_notes",
                "params": {"track": 1, "clip": 0, "notes": [note], "mode": "add"},
            },
        ]
        asyncio.run(self.mcp.call_tool("apply_batch", {"operations": good}))
        expected = [
            good[0],
            {
                "method": "ableton.write_clip_notes",
                "params": {**good[1]["params"], "confirm": False},
            },
        ]
        self.assertEqual(self.bridge.requests, [("ableton.batch", {"operations": expected})])


class BrowserToolTests(unittest.TestCase):
    def setUp(self) -> None:
        self.bridge = PassthroughBridge()
        self.mcp = build_mcp(AbletonianConfig(), bridge=self.bridge)

    def test_annotations(self) -> None:
        tools = {tool.name: tool for tool in asyncio.run(self.mcp.list_tools())}
        self.assertTrue(tools["browse_library"].annotations.read_only_hint)
        self.assertFalse(tools["load_browser_item"].annotations.read_only_hint)
        self.assertIn("Read-only", tools["browse_library"].description)
        self.assertIn("confirm", tools["load_browser_item"].description)
        self.assertIn("insert_device", tools["load_browser_item"].description)

    def test_browse_reaches_the_bridge(self) -> None:
        asyncio.run(self.mcp.call_tool("browse_library", {}))
        asyncio.run(
            self.mcp.call_tool("browse_library", {"path": "drums", "query": "kit", "limit": 5})
        )
        self.assertEqual(
            self.bridge.requests,
            [
                ("ableton.browse_library", {"limit": 50}),
                ("ableton.browse_library", {"path": "drums", "query": "kit", "limit": 5}),
            ],
        )

    def test_browse_rejects_a_bad_limit_before_the_bridge(self) -> None:
        result = asyncio.run(self.mcp.call_tool("browse_library", {"limit": 500}))
        self.assertIn("Nothing was read", result.content[0].text)  # type: ignore[attr-defined]
        self.assertEqual(self.bridge.requests, [])

    def test_load_sends_a_real_boolean_confirm_only(self) -> None:
        asyncio.run(
            self.mcp.call_tool(
                "load_browser_item", {"track": "Kick", "item": "sounds/Pads/Warm Pad"}
            )
        )
        asyncio.run(
            self.mcp.call_tool(
                "load_browser_item",
                {"track": 0, "item": "sounds/Pads/Warm Pad", "confirm": True},
            )
        )
        try:
            asyncio.run(
                self.mcp.call_tool(
                    "load_browser_item",
                    {"track": 0, "item": "sounds/Pads/Warm Pad", "confirm": "true"},
                )
            )
        except Exception:  # noqa: BLE001 - a validation error is an acceptable refusal
            pass
        self.assertEqual(
            self.bridge.requests,
            [
                (
                    "ableton.load_browser_item",
                    {"track": "Kick", "item": "sounds/Pads/Warm Pad", "confirm": False},
                ),
                (
                    "ableton.load_browser_item",
                    {"track": 0, "item": "sounds/Pads/Warm Pad", "confirm": True},
                ),
            ],
        )

    def test_load_onto_a_drum_pad(self) -> None:
        tools = {tool.name: tool for tool in asyncio.run(self.mcp.list_tools())}
        description = tools["load_browser_item"].description
        self.assertIn("drum_pad", description)
        self.assertIn("confirm=true", description)
        self.assertIn("drum_pad", tools["load_browser_item"].input_schema["properties"])
        self.assertIn("device", tools["load_browser_item"].input_schema["properties"])
        asyncio.run(
            self.mcp.call_tool(
                "load_browser_item",
                {"track": 0, "item": "drums/Kit", "drum_pad": "C1", "device": 1},
            )
        )
        asyncio.run(
            self.mcp.call_tool(
                "load_browser_item",
                {"track": 0, "item": "drums/Kit", "drum_pad": 36, "confirm": True},
            )
        )
        result = asyncio.run(
            self.mcp.call_tool(
                "load_browser_item", {"track": 0, "item": "drums/Kit", "drum_pad": 300}
            )
        )
        self.assertIn("Nothing was changed", result.content[0].text)  # type: ignore[attr-defined]
        self.assertEqual(
            [r for r in self.bridge.requests if r[0] != "daw.health"],
            [
                (
                    "ableton.load_browser_item",
                    {
                        "track": 0,
                        "item": "drums/Kit",
                        "confirm": False,
                        "drum_pad": "C1",
                        "device": 1,
                    },
                ),
                (
                    "ableton.load_browser_item",
                    {"track": 0, "item": "drums/Kit", "confirm": True, "drum_pad": 36},
                ),
            ],
        )

    def test_load_cannot_be_batched(self) -> None:
        operations = [
            {"method": "ableton.load_browser_item", "params": {"track": 0, "item": "a/b"}}
        ]
        result = asyncio.run(self.mcp.call_tool("apply_batch", {"operations": operations}))
        self.assertIn("unsupported method", result.content[0].text)  # type: ignore[attr-defined]
        self.assertEqual(self.bridge.requests, [])


class ClipToolTests(unittest.TestCase):
    def setUp(self) -> None:
        self.bridge = PassthroughBridge()
        self.mcp = build_mcp(AbletonianConfig(), bridge=self.bridge)

    def test_list_clips_is_read_only_and_reaches_the_bridge(self) -> None:
        tools = {tool.name: tool for tool in asyncio.run(self.mcp.list_tools())}
        self.assertTrue(tools["list_clips"].annotations.read_only_hint)
        self.assertFalse(tools["set_clip_gain"].annotations.read_only_hint)

        asyncio.run(self.mcp.call_tool("list_clips", {"track": "Bass"}))

        self.assertEqual(self.bridge.requests, [("ableton.list_clips", {"track": "Bass"})])

    def test_set_clip_gain_accepts_a_number_or_text(self) -> None:
        asyncio.run(self.mcp.call_tool("set_clip_gain", {"track": 1, "clip": 0, "gain_db": -3}))
        asyncio.run(
            self.mcp.call_tool(
                "set_clip_gain", {"track": "Bass", "clip": "Intro", "gain_db": "-inf dB"}
            )
        )

        self.assertEqual(
            self.bridge.requests,
            [
                ("ableton.set_clip_gain", {"track": 1, "clip": 0, "gain_db": -3}),
                (
                    "ableton.set_clip_gain",
                    {"track": "Bass", "clip": "Intro", "gain_db": "-inf dB"},
                ),
            ],
        )

    def test_set_clip_gain_can_be_batched(self) -> None:
        operations = [
            {"method": "ableton.set_clip_gain", "params": {"track": 1, "clip": 0, "gain_db": -3}}
        ]
        asyncio.run(self.mcp.call_tool("apply_batch", {"operations": operations}))
        self.assertEqual(self.bridge.requests, [("ableton.batch", {"operations": operations})])

    def test_set_clip_color_is_a_changing_tool_and_reaches_the_bridge(self) -> None:
        tools = {tool.name: tool for tool in asyncio.run(self.mcp.list_tools())}
        self.assertFalse(tools["set_clip_color"].annotations.read_only_hint)

        asyncio.run(
            self.mcp.call_tool("set_clip_color", {"track": 1, "clip": 0, "color": "#FF0000"})
        )
        asyncio.run(
            self.mcp.call_tool(
                "set_clip_color", {"track": "Bass", "all": True, "match_track": True}
            )
        )

        self.assertEqual(
            self.bridge.requests,
            [
                ("ableton.set_clip_color", {"track": 1, "clip": 0, "color": "#FF0000"}),
                ("ableton.set_clip_color", {"track": "Bass", "all": True, "match_track": True}),
            ],
        )

    def test_set_clip_color_refuses_an_unclear_request(self) -> None:
        try:
            asyncio.run(self.mcp.call_tool("set_clip_color", {"track": 1, "color_index": 2}))
        except Exception:  # noqa: BLE001 - the tool error type is the framework's
            pass
        self.assertEqual(self.bridge.requests, [])

    def test_set_clip_color_can_be_batched(self) -> None:
        operations = [
            {
                "method": "ableton.set_clip_color",
                "params": {"track": 1, "all": True, "color_index": 5},
            }
        ]
        asyncio.run(self.mcp.call_tool("apply_batch", {"operations": operations}))
        self.assertEqual(self.bridge.requests, [("ableton.batch", {"operations": operations})])

    def test_set_clip_name_reaches_the_bridge_and_can_be_batched(self) -> None:
        tools = {tool.name: tool for tool in asyncio.run(self.mcp.list_tools())}
        self.assertFalse(tools["set_clip_name"].annotations.read_only_hint)
        self.assertTrue(tools["set_clip_name"].annotations.idempotent_hint)

        asyncio.run(
            self.mcp.call_tool("set_clip_name", {"track": "Bass", "clip": 0, "name": "Intro"})
        )
        operations = [
            {
                "method": "ableton.set_clip_name",
                "params": {"track": "Bass", "clip": 0, "name": "Verse"},
            }
        ]
        asyncio.run(self.mcp.call_tool("apply_batch", {"operations": operations}))

        self.assertEqual(
            self.bridge.requests,
            [
                ("ableton.set_clip_name", {"track": "Bass", "clip": 0, "name": "Intro"}),
                ("ableton.batch", {"operations": operations}),
            ],
        )

    def test_set_clip_name_rejects_bad_input_before_the_bridge(self) -> None:
        for bad in ({"track": 1, "clip": True, "name": "X"}, {"track": 1, "clip": 0, "name": 3}):
            with self.subTest(bad=bad):
                try:
                    asyncio.run(self.mcp.call_tool("set_clip_name", bad))
                except Exception:  # noqa: BLE001 - the tool error type is the framework's
                    pass
        text = tool_text(
            asyncio.run(
                self.mcp.call_tool(
                    "apply_batch",
                    {
                        "operations": [
                            {
                                "method": "ableton.set_clip_name",
                                "params": {"track": 1, "clip": 0, "name": 3},
                            }
                        ]
                    },
                )
            )
        )
        self.assertIn("Nothing was changed.", text)
        self.assertEqual(self.bridge.requests, [])


class InputAndTransportToolTests(unittest.TestCase):
    """set_track_input, select_track and transport (adapter 0.11.0)."""

    def setUp(self) -> None:
        self.bridge = PassthroughBridge()
        self.mcp = build_mcp(AbletonianConfig(), bridge=self.bridge)
        self.tools = {tool.name: tool for tool in asyncio.run(self.mcp.list_tools())}

    def call(self, tool: str, args: dict[str, object]) -> str:
        return tool_text(asyncio.run(self.mcp.call_tool(tool, args)))

    def call_expecting_no_request(self, tool: str, args: dict[str, object]) -> None:
        try:
            asyncio.run(self.mcp.call_tool(tool, args))
        except Exception:  # noqa: BLE001 - a validation error is an acceptable refusal
            pass
        self.assertEqual(self.bridge.requests, [])

    def test_annotations_follow_the_safety_classes(self) -> None:
        for name in ("set_track_input", "select_track", "transport"):
            self.assertFalse(self.tools[name].annotations.read_only_hint)
        self.assertTrue(self.tools["set_track_input"].annotations.idempotent_hint)
        self.assertTrue(self.tools["select_track"].annotations.idempotent_hint)
        self.assertFalse(self.tools["transport"].annotations.idempotent_hint)

    def test_docstrings_say_what_changes(self) -> None:
        def words(tool: str) -> str:
            return " ".join((self.tools[tool].description or "").split())

        self.assertIn("Changes the Live Set", words("set_track_input"))
        self.assertIn("undo step", words("set_track_input"))
        self.assertIn("not an undo step", words("select_track"))
        description = words("transport")
        self.assertIn("confirm=true", description)
        self.assertIn("writes into the Live Set in real time", description)
        self.assertIn("status", description)

    def test_set_track_input_reaches_the_bridge(self) -> None:
        self.call(
            "set_track_input",
            {"track": "Vox", "routing_type": "Ext. In", "monitoring": "auto", "arm": True},
        )
        self.call("set_track_input", {"track": 2, "monitoring": 0})
        self.assertEqual(
            self.bridge.requests,
            [
                (
                    "ableton.set_track_input",
                    {"track": "Vox", "routing_type": "Ext. In", "monitoring": "auto", "arm": True},
                ),
                ("ableton.set_track_input", {"track": 2, "monitoring": 0}),
            ],
        )

    def test_set_track_input_confirm_is_sent_only_when_true(self) -> None:
        self.call("set_track_input", {"track": "Vox", "arm": True, "confirm": True})
        self.call("set_track_input", {"track": "Vox", "arm": True, "confirm": False})
        self.assertEqual(
            self.bridge.requests,
            [
                ("ableton.set_track_input", {"track": "Vox", "arm": True, "confirm": True}),
                ("ableton.set_track_input", {"track": "Vox", "arm": True}),
            ],
        )

    def test_set_track_input_rejects_a_non_bool_confirm_before_the_bridge(self) -> None:
        for bad in ("true", 1, "yes"):
            with self.subTest(bad=bad):
                self.call_expecting_no_request(
                    "set_track_input", {"track": "Vox", "arm": True, "confirm": bad}
                )

    def test_docstrings_explain_the_recording_arm_confirm(self) -> None:
        for tool in ("set_track_input", "apply_batch"):
            with self.subTest(tool=tool):
                description = " ".join((self.tools[tool].description or "").split())
                self.assertIn("starts recording", description)
                self.assertIn(
                    "confirm=true",
                    description.replace('"confirm": true', "confirm=true"),
                )
        self.assertIn("confirm", self.tools["set_track_input"].input_schema["properties"])

    def test_batched_arm_needs_confirm_and_sends_nothing_without_it(self) -> None:
        text = self.call(
            "apply_batch",
            {
                "operations": [
                    {"method": "ableton.set_track_input", "params": {"track": "Vox", "arm": True}}
                ]
            },
        )
        self.assertIn('operation 0 (ableton.set_track_input) with "arm": true needs', text)
        self.assertEqual(self.bridge.requests, [])

        operations = [
            {
                "method": "ableton.set_track_input",
                "params": {"track": "Vox", "arm": True, "confirm": True},
            }
        ]
        self.call("apply_batch", {"operations": operations})
        self.assertEqual(self.bridge.requests, [("ableton.batch", {"operations": operations})])

    def test_set_track_input_without_a_change_never_reaches_the_bridge(self) -> None:
        text = self.call("set_track_input", {"track": "Vox"})
        self.assertIn("at least one of routing_type, monitoring, arm", text)
        self.assertIn("Nothing was changed.", text)
        self.assertEqual(self.bridge.requests, [])

    def test_set_track_input_rejects_bad_values_before_the_bridge(self) -> None:
        text = self.call("set_track_input", {"track": "Vox", "monitoring": "loud"})
        self.assertIn("monitoring must be", text)
        self.assertEqual(self.bridge.requests, [])
        for bad in ({"arm": "yes"}, {"arm": 1}, {"arm": "true"}):
            with self.subTest(bad=bad):
                self.call_expecting_no_request("set_track_input", {"track": "Vox", **bad})

    def test_set_track_input_can_be_batched(self) -> None:
        operations = [
            {
                "method": "ableton.set_track_input",
                "params": {"track": "Vox", "monitoring": "off", "arm": False},
            }
        ]
        self.call("apply_batch", {"operations": operations})
        self.assertEqual(self.bridge.requests, [("ableton.batch", {"operations": operations})])
        self.assertIn("ableton.set_track_input", self.tools["apply_batch"].description)

    def test_select_track_and_transport_cannot_be_batched(self) -> None:
        for method in ("ableton.select_track", "ableton.transport"):
            with self.subTest(method=method):
                text = self.call(
                    "apply_batch", {"operations": [{"method": method, "params": {"track": 0}}]}
                )
                self.assertIn("unsupported method", text)
        self.assertEqual(self.bridge.requests, [])

    def test_select_track_reaches_the_bridge(self) -> None:
        self.call("select_track", {"track": "return:0"})
        self.call("select_track", {"track": 1})
        self.assertEqual(
            self.bridge.requests,
            [
                ("ableton.select_track", {"track": "return:0"}),
                ("ableton.select_track", {"track": 1}),
            ],
        )

    def test_transport_defaults_to_a_status_read(self) -> None:
        self.call("transport", {})
        self.assertEqual(
            self.bridge.requests,
            [("ableton.transport", {"action": "status", "record": False, "confirm": False})],
        )

    def test_transport_play_and_stop(self) -> None:
        self.call("transport", {"action": "play", "time_beats": 32})
        self.call("transport", {"action": "stop"})
        self.assertEqual(
            self.bridge.requests,
            [
                (
                    "ableton.transport",
                    {"action": "play", "time_beats": 32.0, "record": False, "confirm": False},
                ),
                ("ableton.transport", {"action": "stop", "record": False, "confirm": False}),
            ],
        )

    def test_recording_without_confirm_is_refused_and_nothing_is_sent(self) -> None:
        text = self.call("transport", {"action": "play", "record": True})
        self.assertIn("confirm=true", text)
        self.assertIn("Nothing was changed", text)
        self.assertEqual(self.bridge.requests, [])

    def test_recording_with_confirm_is_sent(self) -> None:
        self.call("transport", {"action": "play", "record": True, "confirm": True})
        self.assertEqual(
            self.bridge.requests,
            [("ableton.transport", {"action": "play", "record": True, "confirm": True})],
        )

    def test_non_boolean_record_or_confirm_never_reaches_the_bridge(self) -> None:
        for key in ("record", "confirm"):
            for bad in ("true", "yes", 1, "1", "on"):
                with self.subTest(key=key, bad=bad):
                    self.call_expecting_no_request(
                        "transport", {"action": "play", "record": True, key: bad}
                    )

    def test_transport_rejects_bad_requests_before_the_bridge(self) -> None:
        text = self.call("transport", {"action": "stop", "record": True, "confirm": True})
        self.assertIn("record can only be used with action 'play'", text)
        self.assertIn("Nothing was changed.", text)
        text = self.call("transport", {"action": "play", "time_beats": -4})
        self.assertIn("time_beats must be", text)
        self.assertEqual(self.bridge.requests, [])
        self.call_expecting_no_request("transport", {"action": "pause"})


class SetRackMacroValueToolTests(unittest.TestCase):
    def setUp(self) -> None:
        self.bridge = PassthroughBridge()
        self.mcp = build_mcp(AbletonianConfig(), bridge=self.bridge)

    def call(self, tool: str, args: dict[str, object]) -> str:
        return tool_text(asyncio.run(self.mcp.call_tool(tool, args)))

    def call_expecting_no_request(self, tool: str, args: dict[str, object]) -> None:
        try:
            asyncio.run(self.mcp.call_tool(tool, args))
        except Exception:  # noqa: BLE001 - a validation error is an acceptable refusal
            pass
        self.assertEqual(self.bridge.requests, [])
    def test_sends_set_rack_macro_value(self) -> None:
        self.call(
            "set_rack_macro_value",
            {
                "track": 0,
                "device": "C78 Core Kit",
                "macro": 5,
                "value": 64,
                "fingerprint": "abcd1234abcd1234",
            },
        )
        self.assertEqual(
            self.bridge.requests,
            [
                (
                    "ableton.set_rack_macro_value",
                    {
                        "track": 0,
                        "device": "C78 Core Kit",
                        "macro": 5,
                        "value": 64,
                        "fingerprint": "abcd1234abcd1234",
                    },
                )
            ],
        )

    def test_rejects_bad_macro_or_fingerprint_before_bridge(self) -> None:
        for bad in (
            {"track": 0, "device": 0, "macro": 0, "value": 64, "fingerprint": "abcd"},
            {"track": 0, "device": 0, "macro": True, "value": 64, "fingerprint": "abcd"},
            {"track": True, "device": 0, "macro": 1, "value": 64, "fingerprint": "abcd"},
            {"track": 0, "device": False, "macro": 1, "value": 64, "fingerprint": "abcd"},
            {"track": 0, "device": 0, "macro": 1, "value": True, "fingerprint": "abcd"},
            {"track": 0, "device": 0, "macro": 1, "value": {"raw": True}, "fingerprint": "abcd"},
            {"track": 0, "device": 0, "macro": 1, "value": 64, "fingerprint": "  "},
        ):
            with self.subTest(bad=bad):
                self.call_expecting_no_request("set_rack_macro_value", bad)


class MixingToolValidationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.bridge = PassthroughBridge()
        self.mcp = build_mcp(AbletonianConfig(), bridge=self.bridge)

    def call_expecting_no_request(self, tool: str, args: dict[str, object]) -> None:
        try:
            asyncio.run(self.mcp.call_tool(tool, args))
        except Exception:  # noqa: BLE001 - a validation error is an acceptable refusal
            pass
        self.assertEqual(self.bridge.requests, [])

    def test_mixing_tools_reject_bools_and_bad_bounds_before_bridge(self) -> None:
        for bad in (
            {"track": True, "device": 0},
            {"track": 0, "device": False},
            {"track": 0, "device": 0, "seconds": True},
            {"track": 0, "device": 0, "seconds": 0.1},
        ):
            with self.subTest(tool="level_match_device", bad=bad):
                self.call_expecting_no_request("level_match_device", bad)

        for bad in (
            {"track": True, "device": 0, "target_db": 3.0},
            {"track": 0, "device": 0, "target_db": True},
            {"track": 0, "device": 0, "target_db": 0.0},
            {"track": 0, "device": 0, "target_db": 3.0, "max_steps": True},
            {"track": 0, "device": 0, "target_db": 3.0, "max_steps": 20},
        ):
            with self.subTest(tool="set_threshold_for_gain_reduction", bad=bad):
                self.call_expecting_no_request("set_threshold_for_gain_reduction", bad)

    def test_mixing_tool_annotations_and_docstrings(self) -> None:
        tools = {tool.name: tool for tool in asyncio.run(self.mcp.list_tools())}
        for name in ("level_match_device", "set_threshold_for_gain_reduction"):
            tool = tools[name]
            self.assertFalse(tool.annotations.read_only_hint)
            self.assertTrue(tool.annotations.destructive_hint)
            self.assertTrue(tool.annotations.idempotent_hint)
            self.assertIn("Device On", tool.description)
