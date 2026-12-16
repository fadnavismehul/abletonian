import asyncio
import json
import unittest
from typing import Any

import _bootstrap  # noqa: F401

from abletonian.adapters.base import (
    AdapterRefused,
    Batch,
    DeviceDelete,
    MixerChange,
    TrackInputChange,
    TrackSelect,
    TransportRequest,
    UnsupportedOperation,
)
from abletonian.adapters.remote_script import RemoteScriptAdapter
from abletonian.bridge.client import BridgeRefusedError
from abletonian.config import AbletonianConfig
from abletonian.policy import (
    OPERATIONS,
    PolicyRefused,
    SafetyClass,
    SafetyPolicy,
    _no_confirm_needed,
)
from abletonian.server import build_mcp, parse_batch

HEALTH = {
    "target_daw": "ableton",
    "adapter_type": "ableton_remote_script",
    "adapter_version": "0.5.0",
    "live_version": "12.4.16",
    "protocol_version": "abletonian.bridge.v1",
    "capabilities": ["list_tracks", "set_mixer", "batch", "delete_device"],
    "unsupported_capabilities": [],
}

# Which operation each DAW-facing tool runs. Tools not listed here must be
# read-only or only write local files.
TOOL_OPERATIONS = {
    "list_tracks": "list_tracks",
    "list_devices": "list_devices",
    "get_device": "get_device",
    "list_clips": "list_clips",
    "set_clip_gain": "set_clip_gain",
    "set_clip_color": "set_clip_color",
    "set_clip_name": "set_clip_name",
    "get_clip_notes": "get_clip_notes",
    "create_midi_clip": "create_midi_clip",
    "write_clip_notes": "write_clip_notes",
    "browse_library": "browse_library",
    "load_browser_item": "load_browser_item",
    "read_levels": "read_levels",
    "set_device_parameter": "set_device_parameter",
    "set_track_output_routing": "set_track_output_routing",
    "set_track_properties": "set_track_properties",
    "set_track_input": "set_track_input",
    "select_track": "select_track",
    "transport": "transport",
    "set_device_properties": "set_device_properties",
    "set_chain_properties": "set_chain_properties",
    "set_mixer": "set_mixer",
    "set_device_sidechain": "set_device_sidechain",
    "insert_device": "insert_device",
    "create_return_track": "create_return_track",
    "create_track": "create_track",
    "delete_device": "delete_device",
    "apply_batch": "batch",
    "undo_last_change": "undo",
    "plan_drum_rack_extraction": "plan_drum_rack_extraction",
    "execute_drum_rack_extraction": "execute_drum_rack_extraction",
    "generate_macro_cockpit": "get_selected_rack_macros",
    "open_macro_cockpit": "get_selected_rack_macros",
    "set_rack_macro_value": "set_rack_macro_value",
    "reload_remote_script": "reload_remote_script",
    "level_match_device": "level_match_device",
    "set_threshold_for_gain_reduction": "set_threshold_for_gain_reduction",
}
LOCAL_FILE_TOOLS = {"save_macro_cockpit", "show_macro_cockpit"}


class Bridge:
    def __init__(self, results: dict[str, Any] | None = None) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.results = results or {}

    def request(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        self.calls.append((method, params or {}))
        result = self.results.get(method, {"ok": True})
        if isinstance(result, Exception):
            raise result
        return result


def call_tool(bridge: Bridge, tool: str, args: dict[str, Any]) -> str:
    mcp = build_mcp(AbletonianConfig(), bridge=bridge)
    result = asyncio.run(mcp.call_tool(tool, args))
    return result.content[0].text  # type: ignore[attr-defined, no-any-return]


class PolicyTests(unittest.TestCase):
    def setUp(self) -> None:
        self.bridge = Bridge({"daw.health": HEALTH})
        self.adapter = RemoteScriptAdapter(self.bridge)
        self.policy = SafetyPolicy(self.adapter, clock=lambda: 1.0)

    def test_unknown_capabilities_do_not_add_a_round_trip(self) -> None:
        change = MixerChange(track=0, mute=True)
        self.policy.run("set_mixer", change, lambda: self.adapter.set_mixer(change))
        self.assertEqual([c[0] for c in self.bridge.calls], ["ableton.set_mixer"])

    def test_missing_capability_is_refused_before_sending(self) -> None:
        self.adapter.health()
        self.bridge.calls.clear()
        with self.assertRaises(UnsupportedOperation):
            self.policy.run("insert_device", None, lambda: {"sent": True})
        self.assertEqual(self.bridge.calls, [])
        self.assertEqual(self.policy.log[-1].outcome, "UnsupportedOperation")

    def test_advertised_capability_runs(self) -> None:
        self.adapter.health()
        change = MixerChange(track=0, mute=True)
        result = self.policy.run("set_mixer", change, lambda: self.adapter.set_mixer(change))
        self.assertEqual(result, {"ok": True})
        self.assertEqual(self.policy.log[-1].outcome, "ok")

    def test_delete_preview_logs_as_read_only(self) -> None:
        preview = DeviceDelete(track=0, device=0)
        self.policy.run("delete_device", preview, lambda: {"preview": True})
        self.assertIs(self.policy.log[-1].safety_class, SafetyClass.READ_ONLY)
        confirmed = DeviceDelete(track=0, device=0, confirm=True)
        self.policy.run("delete_device", confirmed, lambda: {"deleted": True})
        self.assertIs(self.policy.log[-1].safety_class, SafetyClass.DESTRUCTIVE)

    def test_adapter_errors_are_logged_and_raised(self) -> None:
        def fail() -> dict[str, Any]:
            raise AdapterRefused("no track 'X'", code="not_found")

        with self.assertRaises(AdapterRefused):
            self.policy.run("list_tracks", None, fail)
        self.assertEqual(self.policy.log[-1].outcome, "AdapterRefused")

    def test_undo_steps_are_recorded(self) -> None:
        self.policy.run("batch", _batch(), lambda: {"undo_steps": "one"})
        self.assertEqual(self.policy.log[-1].undo_steps, "one")

    def test_log_is_bounded(self) -> None:
        for _ in range(SafetyPolicy.MAX_LOG_ENTRIES + 5):
            self.policy.run("list_tracks", None, lambda: {})
        self.assertEqual(len(self.policy.log), SafetyPolicy.MAX_LOG_ENTRIES)

    def test_policy_refusal_sends_nothing(self) -> None:
        with self.assertRaises(PolicyRefused):
            self.policy.run("execute_drum_rack_extraction", False, lambda: {"sent": True})
        self.assertEqual(self.bridge.calls, [])
        self.assertEqual(self.policy.log[-1].outcome, "refused_by_policy")


def _batch() -> Any:
    from abletonian.adapters.base import Batch

    return Batch(operations=(MixerChange(track=0, mute=True),))


class AnnotationTests(unittest.TestCase):
    def setUp(self) -> None:
        mcp = build_mcp(AbletonianConfig(), bridge=Bridge())
        self.tools = {tool.name: tool for tool in asyncio.run(mcp.list_tools())}

    def test_daw_tools_take_annotations_from_the_table(self) -> None:
        for tool, operation in TOOL_OPERATIONS.items():
            with self.subTest(tool=tool):
                self.assertEqual(self.tools[tool].annotations, OPERATIONS[operation].annotations())

    def test_every_tool_that_can_change_things_is_accounted_for(self) -> None:
        for name, tool in self.tools.items():
            if tool.annotations.read_only_hint:
                continue
            with self.subTest(tool=name):
                self.assertTrue(name in TOOL_OPERATIONS or name in LOCAL_FILE_TOOLS)

    def test_every_operation_is_used(self) -> None:
        self.assertEqual(set(TOOL_OPERATIONS.values()), set(OPERATIONS))


class BatchParsingTests(unittest.TestCase):
    def test_unknown_method(self) -> None:
        with self.assertRaisesRegex(ValueError, "operation 1 has unsupported method"):
            parse_batch(
                [
                    {"method": "ableton.set_mixer", "params": {"track": 0}},
                    {"method": "ableton.explode", "params": {}},
                ]
            )

    def test_unknown_parameter(self) -> None:
        with self.assertRaisesRegex(ValueError, r"operation 0 \(ableton.set_mixer\)"):
            parse_batch([{"method": "ableton.set_mixer", "params": {"track": 0, "gain": 1}}])

    def test_params_must_be_an_object(self) -> None:
        with self.assertRaisesRegex(ValueError, "params must be an object"):
            parse_batch([{"method": "ableton.set_mixer", "params": [1]}])

    def test_nulls_are_dropped(self) -> None:
        (change,) = parse_batch(
            [
                {
                    "method": "ableton.set_track_output_routing",
                    "params": {"track": 0, "routing_type": "Main", "routing_channel": None},
                }
            ]
        )
        self.assertEqual(change.params(), {"track": 0, "routing_type": "Main"})


class InputAndTransportOperationTests(unittest.TestCase):
    """set_track_input, select_track and transport (adapter 0.11.0)."""

    def setUp(self) -> None:
        self.bridge = Bridge()
        self.adapter = RemoteScriptAdapter(self.bridge)
        self.policy = SafetyPolicy(self.adapter, clock=lambda: 1.0)

    def test_safety_classes_and_capabilities(self) -> None:
        expected = {
            "set_track_input": (SafetyClass.TRANSFORMATIVE, True),
            "select_track": (SafetyClass.ADDITIVE, True),
            "transport": (SafetyClass.REALTIME, False),
        }
        for name, (safety_class, repeatable) in expected.items():
            with self.subTest(operation=name):
                operation = OPERATIONS[name]
                self.assertIs(operation.safety_class, safety_class)
                self.assertEqual(operation.capability, name)
                self.assertEqual(operation.repeatable, repeatable)

    def test_transport_is_not_idempotent_and_can_change_things(self) -> None:
        annotations = OPERATIONS["transport"].annotations()
        self.assertFalse(annotations.read_only_hint)
        self.assertFalse(annotations.idempotent_hint)

    def test_set_track_input_is_batchable(self) -> None:
        (change,) = parse_batch(
            [
                {
                    "method": "ableton.set_track_input",
                    "params": {
                        "track": "Vox",
                        "monitoring": "off",
                        "arm": True,
                        "routing_type": None,
                    },
                }
            ]
        )
        self.assertIsInstance(change, TrackInputChange)
        self.assertEqual(change.params(), {"track": "Vox", "monitoring": "off", "arm": True})

    def test_batch_confirm_requires_confirm_for_every_arm_true(self) -> None:
        from abletonian.policy import _batch_confirm

        def batch_of(*params: dict) -> Batch:
            return Batch(operations=tuple(TrackInputChange(**p) for p in params))

        refused = _batch_confirm(batch_of({"track": 0, "monitoring": 0}, {"track": 1, "arm": True}))
        self.assertEqual(
            refused,
            'operation 1 (ableton.set_track_input) with "arm": true needs "confirm": true '
            "inside a batch; nothing was changed",
        )
        self.assertIsNotNone(_batch_confirm(batch_of({"track": 1, "arm": True, "confirm": False})))
        for allowed in (
            {"track": 1, "arm": True, "confirm": True},
            {"track": 1, "arm": False},
            {"track": 1, "monitoring": "off"},
        ):
            with self.subTest(allowed=allowed):
                self.assertIsNone(_batch_confirm(batch_of(allowed)))

    def test_unconfirmed_arm_in_batch_sends_nothing(self) -> None:
        bridge = Bridge()
        text = call_tool(
            bridge,
            "apply_batch",
            {
                "operations": [
                    {"method": "ableton.set_mixer", "params": {"track": 0, "mute": True}},
                    {"method": "ableton.set_track_input", "params": {"track": 0, "arm": True}},
                ]
            },
        )
        self.assertIn('operation 1 (ableton.set_track_input) with "arm": true needs', text)
        self.assertEqual(bridge.calls, [])

    def test_confirmed_arm_in_batch_is_sent_with_confirm(self) -> None:
        bridge = Bridge()
        call_tool(
            bridge,
            "apply_batch",
            {
                "operations": [
                    {
                        "method": "ableton.set_track_input",
                        "params": {"track": 0, "arm": True, "confirm": True},
                    },
                ]
            },
        )
        batches = [params for method, params in bridge.calls if method == "ableton.batch"]
        self.assertEqual(len(batches), 1)
        self.assertEqual(
            batches[0]["operations"],
            [
                {
                    "method": "ableton.set_track_input",
                    "params": {"track": 0, "arm": True, "confirm": True},
                }
            ],
        )

    def test_select_track_and_transport_are_not_batchable(self) -> None:
        for method in ("ableton.select_track", "ableton.transport"):
            with self.subTest(method=method), self.assertRaisesRegex(ValueError, "unsupported"):
                parse_batch([{"method": method, "params": {"track": 0}}])

    def test_record_without_confirm_is_refused_before_sending(self) -> None:
        request = TransportRequest(action="play", record=True)
        with self.assertRaisesRegex(PolicyRefused, "real time.*Nothing was changed"):
            self.policy.run("transport", request, lambda: self.adapter.transport(request))
        self.assertEqual(self.bridge.calls, [])
        self.assertEqual(self.policy.log[-1].outcome, "refused_by_policy")
        self.assertIs(self.policy.log[-1].safety_class, SafetyClass.REALTIME)

    def test_record_with_confirm_is_sent(self) -> None:
        request = TransportRequest(action="play", record=True, confirm=True, time_beats=8)
        self.policy.run("transport", request, lambda: self.adapter.transport(request))
        self.assertEqual(
            self.bridge.calls,
            [
                (
                    "ableton.transport",
                    {"action": "play", "record": True, "confirm": True, "time_beats": 8.0},
                )
            ],
        )
        self.assertIs(self.policy.log[-1].safety_class, SafetyClass.REALTIME)

    def test_plain_play_and_stop_need_no_confirm(self) -> None:
        for action in ("play", "stop"):
            with self.subTest(action=action):
                request = TransportRequest(action=action)
                self.policy.run("transport", request, lambda r=request: self.adapter.transport(r))
                self.assertEqual(self.policy.log[-1].outcome, "ok")

    def test_status_logs_as_read_only(self) -> None:
        request = TransportRequest()
        self.policy.run("transport", request, lambda: self.adapter.transport(request))
        self.assertIs(self.policy.log[-1].safety_class, SafetyClass.READ_ONLY)

    def test_missing_capability_is_refused_before_sending(self) -> None:
        self.bridge.results["daw.health"] = HEALTH
        self.adapter.health()
        self.bridge.calls.clear()
        request = TrackSelect(track=0)
        with self.assertRaises(UnsupportedOperation):
            self.policy.run("select_track", request, lambda: self.adapter.select_track(request))
        self.assertEqual(self.bridge.calls, [])


class RenameOperationTests(unittest.TestCase):
    """Issue #46."""

    def test_renames_are_transformative_and_repeatable(self) -> None:
        for name in ("set_device_properties", "set_chain_properties", "set_clip_name"):
            with self.subTest(operation=name):
                operation = OPERATIONS[name]
                self.assertIs(operation.safety_class, SafetyClass.TRANSFORMATIVE)
                self.assertEqual(operation.capability, name)
                self.assertTrue(operation.annotations().idempotent_hint)

    def test_reload_remote_script_is_additive_and_repeatable(self) -> None:
        operation = OPERATIONS["reload_remote_script"]
        self.assertIs(operation.safety_class, SafetyClass.ADDITIVE)
        self.assertEqual(operation.capability, "reload_remote_script")
        annotations = operation.annotations()
        self.assertFalse(annotations.read_only_hint)
        self.assertFalse(annotations.destructive_hint)
        self.assertTrue(annotations.idempotent_hint)

    def test_renames_parse_in_a_batch(self) -> None:
        device, chain, clip = parse_batch(
            [
                {
                    "method": "ableton.set_device_properties",
                    "params": {"track": 0, "device": 1, "name": "De-esser"},
                },
                {
                    "method": "ableton.set_chain_properties",
                    "params": {"track": 0, "chain": "Rack/Main", "name": "Body"},
                },
                {
                    "method": "ableton.set_clip_name",
                    "params": {"track": "Bass", "clip": 0, "name": "Intro"},
                },
            ]
        )
        self.assertEqual(device.params(), {"track": 0, "device": 1, "name": "De-esser"})
        self.assertEqual(chain.params(), {"track": 0, "chain": "Rack/Main", "name": "Body"})
        self.assertEqual(clip.params(), {"track": "Bass", "clip": 0, "name": "Intro"})

    def test_an_older_script_without_the_capability_is_refused_locally(self) -> None:
        bridge = Bridge({"daw.health": HEALTH})
        mcp = build_mcp(AbletonianConfig(), bridge=bridge)
        asyncio.run(mcp.call_tool("check_bridge_health", {}))
        result = asyncio.run(
            mcp.call_tool("set_device_properties", {"track": 0, "device": 0, "name": "X"})
        )
        self.assertIn("cannot set device properties", result.content[0].text)  # type: ignore[attr-defined]
        self.assertEqual([c[0] for c in bridge.calls], ["daw.health"])


class CreateTrackOperationTests(unittest.TestCase):
    """Issue #47."""

    def test_create_track_is_additive_and_not_repeatable(self) -> None:
        operation = OPERATIONS["create_track"]
        self.assertIs(operation.safety_class, SafetyClass.ADDITIVE)
        self.assertEqual(operation.capability, "create_track")
        annotations = operation.annotations()
        self.assertFalse(annotations.read_only_hint)
        self.assertFalse(annotations.destructive_hint)
        self.assertFalse(annotations.idempotent_hint)

    def test_create_track_parses_in_a_batch(self) -> None:
        (change,) = parse_batch(
            [{"method": "ableton.create_track", "params": {"kind": "midi", "name": "Keys"}}]
        )
        self.assertEqual(change.params(), {"kind": "midi", "name": "Keys"})

    def test_an_older_script_without_the_capability_is_refused_locally(self) -> None:
        bridge = Bridge({"daw.health": HEALTH})
        mcp = build_mcp(AbletonianConfig(), bridge=bridge)
        asyncio.run(mcp.call_tool("check_bridge_health", {}))
        result = asyncio.run(mcp.call_tool("create_track", {"kind": "midi"}))
        text = result.content[0].text  # type: ignore[attr-defined]
        self.assertIn("cannot create track", text)
        self.assertEqual([c[0] for c in bridge.calls], ["daw.health"])


class BrowserOperationTests(unittest.TestCase):
    """RFC 0005, issue #51."""

    def test_browse_is_read_only(self) -> None:
        operation = OPERATIONS["browse_library"]
        self.assertIs(operation.safety_class, SafetyClass.READ_ONLY)
        self.assertEqual(operation.capability, "browse_library")
        self.assertTrue(operation.annotations().read_only_hint)

    def test_load_is_transformative_and_not_batchable(self) -> None:
        operation = OPERATIONS["load_browser_item"]
        self.assertIs(operation.safety_class, SafetyClass.TRANSFORMATIVE)
        self.assertEqual(operation.capability, "load_browser_item")
        self.assertFalse(operation.annotations().read_only_hint)
        # The Remote Script alone sees whether a drum pad is occupied, so the
        # policy has no local confirm rule, with or without drum_pad.
        self.assertIs(operation.refuse_without_confirm, _no_confirm_needed)
        with self.assertRaisesRegex(ValueError, "unsupported method"):
            parse_batch([{"method": "ableton.load_browser_item", "params": {}}])

    def test_an_older_script_without_the_capability_is_refused_locally(self) -> None:
        bridge = Bridge({"daw.health": HEALTH})
        mcp = build_mcp(AbletonianConfig(), bridge=bridge)
        asyncio.run(mcp.call_tool("check_bridge_health", {}))
        for tool, args in (
            ("browse_library", {}),
            ("load_browser_item", {"track": 0, "item": "sounds/Pads/Warm Pad"}),
        ):
            with self.subTest(tool=tool):
                text = asyncio.run(mcp.call_tool(tool, args)).content[0].text  # type: ignore[attr-defined]
                self.assertIn("Not supported", text)
        self.assertEqual([c[0] for c in bridge.calls], ["daw.health"])


class MidiOperationTests(unittest.TestCase):
    """RFC 0006, issue #48."""

    def test_safety_classes_and_batch_parsing(self) -> None:
        self.assertIs(OPERATIONS["get_clip_notes"].safety_class, SafetyClass.READ_ONLY)
        self.assertIs(OPERATIONS["create_midi_clip"].safety_class, SafetyClass.ADDITIVE)
        self.assertIs(OPERATIONS["write_clip_notes"].safety_class, SafetyClass.TRANSFORMATIVE)

        create_op, write_op = parse_batch(
            [
                {
                    "method": "ableton.create_midi_clip",
                    "params": {"track": 0, "start_beats": 0, "length_beats": 4},
                },
                {
                    "method": "ableton.write_clip_notes",
                    "params": {
                        "track": 0,
                        "clip": 0,
                        "notes": [{"pitch": "C3", "start_beats": 0, "duration_beats": 1}],
                    },
                },
            ]
        )
        self.assertEqual(create_op.OPERATION, "create_midi_clip")
        self.assertEqual(write_op.OPERATION, "write_clip_notes")

    def test_unconfirmed_replace_in_batch_sends_nothing(self) -> None:
        bridge = Bridge()
        text = call_tool(
            bridge,
            "apply_batch",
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
        self.assertIn('operation 1 (ableton.write_clip_notes) with mode "replace" needs', text)
        self.assertEqual(bridge.calls, [])

    def test_an_older_script_without_capabilities_is_refused_locally(self) -> None:
        bridge = Bridge({"daw.health": HEALTH})
        mcp = build_mcp(AbletonianConfig(), bridge=bridge)
        asyncio.run(mcp.call_tool("check_bridge_health", {}))
        note = {"pitch": 60, "start_beats": 0, "duration_beats": 1}
        for tool, args in (
            ("get_clip_notes", {"track": 0, "clip": 0}),
            ("create_midi_clip", {"track": 0, "start_beats": 0, "length_beats": 4}),
            ("write_clip_notes", {"track": 0, "clip": 0, "notes": [note]}),
        ):
            with self.subTest(tool=tool):
                text = asyncio.run(mcp.call_tool(tool, args)).content[0].text  # type: ignore[attr-defined]
                self.assertIn("Not supported", text)
        self.assertEqual([c[0] for c in bridge.calls], ["daw.health"])


class ToolBehaviourTests(unittest.TestCase):
    def test_unconfirmed_delete_in_batch_sends_nothing(self) -> None:
        bridge = Bridge()
        text = call_tool(
            bridge,
            "apply_batch",
            {
                "operations": [
                    {"method": "ableton.set_mixer", "params": {"track": 0, "mute": True}},
                    {"method": "ableton.delete_device", "params": {"track": 0, "device": 0}},
                ]
            },
        )
        self.assertIn('operation 1 (ableton.delete_device) needs "confirm": true', text)
        self.assertEqual(bridge.calls, [])

    def test_string_confirm_in_batch_is_not_a_confirm(self) -> None:
        bridge = Bridge()
        call_tool(
            bridge,
            "apply_batch",
            {
                "operations": [
                    {
                        "method": "ableton.delete_device",
                        "params": {"track": 0, "device": 0, "confirm": "true"},
                    }
                ]
            },
        )
        self.assertEqual(bridge.calls, [])

    def test_bad_batch_says_nothing_changed(self) -> None:
        bridge = Bridge()
        text = call_tool(bridge, "apply_batch", {"operations": [{"method": "nope"}]})
        self.assertIn("Nothing was changed.", text)
        self.assertEqual(bridge.calls, [])

    def test_refusal_text_is_unchanged(self) -> None:
        bridge = Bridge(
            {
                "ableton.set_mixer": BridgeRefusedError(
                    "not_found: no track 'X' Hint: Use list_tracks.",
                    code="not_found",
                    message="no track 'X'",
                    hint="Use list_tracks.",
                )
            }
        )
        text = call_tool(bridge, "set_mixer", {"track": "X", "mute": True})
        self.assertEqual(text, "Bridge error: not_found: no track 'X' Hint: Use list_tracks.")

    def test_health_prints_the_raw_answer(self) -> None:
        bridge = Bridge({"daw.health": HEALTH})
        self.assertEqual(json.loads(call_tool(bridge, "check_bridge_health", {})), HEALTH)

    def test_unusable_health_is_named(self) -> None:
        bridge = Bridge({"daw.health": {"target_daw": "ableton"}})
        text = call_tool(bridge, "check_bridge_health", {})
        self.assertIn("health report is not usable", text)

    def test_after_health_an_unsupported_tool_is_refused_locally(self) -> None:
        bridge = Bridge({"daw.health": HEALTH})
        mcp = build_mcp(AbletonianConfig(), bridge=bridge)
        asyncio.run(mcp.call_tool("check_bridge_health", {}))
        result = asyncio.run(mcp.call_tool("create_return_track", {"name": "Room"}))
        text = result.content[0].text  # type: ignore[attr-defined]
        self.assertIn("cannot create return track", text)
        self.assertIn("run check_bridge_health", text)
        self.assertEqual([c[0] for c in bridge.calls], ["daw.health"])

    def test_drum_rack_execute_needs_a_real_true(self) -> None:
        for loose in ("true", 1, "yes"):
            with self.subTest(confirm=loose):
                bridge = Bridge()
                mcp = build_mcp(AbletonianConfig(), bridge=bridge)
                try:
                    asyncio.run(mcp.call_tool("execute_drum_rack_extraction", {"confirm": loose}))
                except Exception:  # noqa: BLE001 - pydantic may reject it outright
                    pass
                self.assertEqual(bridge.calls, [])


class MixingWorkflowOperationTests(unittest.TestCase):
    """Issue #60."""

    def test_mixing_operations_are_transformative_and_gated_by_read_levels(self) -> None:
        for name in ("level_match_device", "set_threshold_for_gain_reduction"):
            with self.subTest(operation=name):
                operation = OPERATIONS[name]
                self.assertIs(operation.safety_class, SafetyClass.TRANSFORMATIVE)
                self.assertEqual(operation.capability, "read_levels")
                self.assertTrue(operation.composite)
                annotations = operation.annotations()
                self.assertFalse(annotations.read_only_hint)
                self.assertTrue(annotations.destructive_hint)
                self.assertTrue(annotations.idempotent_hint)

    def test_missing_read_levels_capability_refuses_locally(self) -> None:
        for tool_name, args in (
            ("level_match_device", {"track": 0, "device": 0}),
            ("set_threshold_for_gain_reduction", {"track": 0, "device": 0, "target_db": 3.0}),
        ):
            with self.subTest(tool=tool_name):
                bridge = Bridge({"daw.health": HEALTH})
                mcp = build_mcp(AbletonianConfig(), bridge=bridge)
                asyncio.run(mcp.call_tool("check_bridge_health", {}))
                result = asyncio.run(mcp.call_tool(tool_name, args))
                text = result.content[0].text  # type: ignore[attr-defined]
                self.assertIn("Not supported:", text)
                self.assertEqual([c[0] for c in bridge.calls], ["daw.health"])


if __name__ == "__main__":
    unittest.main()
