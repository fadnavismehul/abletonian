"""Tests for meter-guided mixing workflows (issue #60)."""

from __future__ import annotations

import asyncio
import json
import math
import unittest
from typing import Any

from abletonian.adapters.base import AdapterError, AdapterRefused, AdapterResponseError
from abletonian.adapters.remote_script import RemoteScriptAdapter
from abletonian.config import AbletonianConfig
from abletonian.mixing import (
    MixingError,
    level_match_device,
    set_threshold_for_gain_reduction,
)
from abletonian.policy import SafetyPolicy
from abletonian.server import build_mcp


def _tool_text(result: Any) -> str:
    return "".join(getattr(block, "text", str(block)) for block in result.content)


class MixingBridge:
    """Stateful fake Live bridge for mixing workflow tests."""

    def __init__(
        self,
        *,
        class_name: str = "Compressor2",
        device_name: str = "Compressor",
        include_device_on: bool = True,
        device_on_value: float = 1.0,
        gain_db: float = 0.0,
        threshold_db: float = 0.0,
        makeup_quantized: bool = True,
        include_gain_param: bool = True,
        include_threshold_param: bool = True,
        track_meter: str = "audio",
        base_rms: float = 0.4,
    ) -> None:
        self.class_name = class_name
        self.device_name = device_name
        self.include_device_on = include_device_on
        self.device_on = device_on_value
        self.gain_db = gain_db
        self.threshold_db = threshold_db
        self.makeup_quantized = makeup_quantized
        self.include_gain_param = include_gain_param
        self.include_threshold_param = include_threshold_param
        self.track_meter = track_meter
        self.base_rms = base_rms

        # Synthetic non-unity gain delta when Compressor/Glue/Saturator is active.
        self.effect_delta_db = -3.0
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.fail_on_read_levels_call: int | None = None
        self.read_levels_error: Exception | None = None
        self.fail_on_restore: bool = False
        self.fail_on_threshold_restore: bool = False
        self.stopped_early: bool = False
        self.zero_rms: bool = False
        self.zero_samples: bool = False
        self.malformed_levels: Any = None
        self.malformed_device: Any = None
        self.malformed_set_result: Any = None
        self.compact_when_unfiltered: bool = False
        self.device_path: Any = self.device_name
        self._read_calls = 0

    def _gain_param_name(self) -> str:
        return "Gain" if self.class_name == "StereoGain" else "Output"

    def _params(self) -> list[dict[str, Any]]:
        params: list[dict[str, Any]] = []
        if self.include_device_on:
            params.append(
                {
                    "index": 0,
                    "name": "Device On",
                    "value": self.device_on,
                    "display": "On" if self.device_on >= 0.5 else "Off",
                    "min": 0.0,
                    "max": 1.0,
                    "options": ["Off", "On"],
                }
            )
        if self.class_name == "Compressor2" and self.makeup_quantized:
            params.append(
                {
                    "index": 1,
                    "name": "Makeup",
                    "value": 0.0,
                    "display": "Off",
                    "min": 0.0,
                    "max": 1.0,
                    "options": ["Off", "On"],
                }
            )
        if self.include_gain_param:
            params.append(
                {
                    "index": 2,
                    "name": self._gain_param_name(),
                    "value": self.gain_db,
                    "display": f"{self.gain_db:.2f} dB",
                    "min": -36.0,
                    "max": 36.0,
                }
            )
        if self.include_threshold_param:
            params.append(
                {
                    "index": 3,
                    "name": "Threshold",
                    "value": self.threshold_db,
                    "display": f"{self.threshold_db:.2f} dB",
                    "min": -40.0,
                    "max": 0.0,
                }
            )
        return params

    def _current_rms(self) -> float:
        if self.zero_rms:
            return 0.0
        if self.device_on < 0.5:
            return self.base_rms
        # Model compression above threshold (-12 dB input reference) plus Output gain.
        input_ref_db = -12.0
        over_db = max(0.0, input_ref_db - self.threshold_db)
        compression_db = -0.5 * over_db if self.threshold_db < 0.0 else self.effect_delta_db
        net_db = compression_db + self.gain_db
        return self.base_rms * (10.0 ** (net_db / 20.0))

    def request(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        payload = dict(params or {})
        self.calls.append((method, payload))

        if method == "ableton.get_device":
            if self.malformed_device is not None:
                return self.malformed_device
            full_params = self._params()
            requested = payload.get("parameters")
            if self.compact_when_unfiltered and not requested:
                compact_params = [
                    {
                        "index": p["index"],
                        "name": p["name"],
                        "value": p["value"],
                        "display": p["display"],
                    }
                    for p in full_params
                ]
                return {
                    "track": {"index": 0, "name": "Vocals"},
                    "device": {
                        "index": 0,
                        "name": self.device_name,
                        "class_name": self.class_name,
                        "path": self.device_path,
                        "parameters_compact": True,
                        "parameters": compact_params,
                    },
                }
            if requested:
                wanted = [str(w).lower() for w in requested]
                filtered = [
                    p
                    for p in full_params
                    if any(term in str(p["name"]).lower() for term in wanted)
                ]
            else:
                filtered = full_params
            return {
                "track": {"index": 0, "name": "Vocals"},
                "device": {
                    "index": 0,
                    "name": self.device_name,
                    "class_name": self.class_name,
                    "path": self.device_path,
                    "parameters": filtered,
                },
            }

        if method == "ableton.read_levels":
            self._read_calls += 1
            if (
                self.fail_on_read_levels_call is not None
                and self._read_calls == self.fail_on_read_levels_call
            ):
                raise self.read_levels_error or AdapterRefused(
                    "transport is not playing", code="transport_stopped"
                )
            if self.malformed_levels is not None:
                return self.malformed_levels
            rms = self._current_rms()
            return {
                "window": {
                    "requested_seconds": payload.get("seconds", 4.0),
                    "stopped_early": self.stopped_early,
                },
                "tracks": [
                    {
                        "kind": "track",
                        "index": 0,
                        "name": "Vocals",
                        "meter": self.track_meter,
                        "sample_count": 0 if self.zero_samples else 80,
                        "rms_of_samples": rms,
                        "peak": rms,
                    }
                ],
            }

        if method == "ableton.set_device_parameter":
            name = str(payload["parameter"])
            val = payload["value"]
            if self.malformed_set_result is not None and name != "Device On":
                return self.malformed_set_result
            if name == "Device On":
                raw = float(val["raw"]) if isinstance(val, dict) else float(val)
                if raw == 1.0 and self.fail_on_restore:
                    raise AdapterError("restore failed")
                before = {"value": self.device_on, "display": "On" if self.device_on else "Off"}
                self.device_on = raw
                display_on = "On" if self.device_on else "Off"
                return {
                    "before": before,
                    "after": {"value": self.device_on, "display": display_on},
                }
            if name in ("Output", "Gain"):
                before = {"value": self.gain_db, "display": f"{self.gain_db:.2f} dB"}
                if isinstance(val, dict):
                    self.gain_db = float(val["raw"])
                elif isinstance(val, str):
                    self.gain_db = float(val.split()[0])
                else:
                    self.gain_db = float(val)
                return {
                    "device": {"name": self.device_name, "class_name": self.class_name},
                    "before": before,
                    "after": {"value": self.gain_db, "display": f"{self.gain_db:.2f} dB"},
                }
            if name == "Threshold":
                before = {"value": self.threshold_db, "display": f"{self.threshold_db:.2f} dB"}
                raw = float(val["raw"]) if isinstance(val, dict) else float(val)
                if self.fail_on_threshold_restore and abs(raw - (-8.0)) < 1e-9:
                    raise AdapterError("threshold restore failed")
                self.threshold_db = raw
                return {
                    "before": before,
                    "after": {
                        "value": self.threshold_db,
                        "display": f"{self.threshold_db:.2f} dB",
                    },
                }

        return {"ok": True}


def _policy(bridge: MixingBridge) -> SafetyPolicy:
    return SafetyPolicy(RemoteScriptAdapter(bridge))


class LevelMatchDeviceTests(unittest.TestCase):
    def test_level_matches_compressor_ignoring_quantized_makeup(self) -> None:
        bridge = MixingBridge(class_name="Compressor2", device_name="Compressor", gain_db=0.0)
        result = level_match_device(_policy(bridge), track=0, device="Compressor", seconds=2.0)

        self.assertTrue(result["changed"])
        self.assertEqual(result["gain_parameter"], "Output")
        self.assertAlmostEqual(result["delta_db"], 3.0, places=2)
        self.assertAlmostEqual(bridge.gain_db, 3.0, places=2)
        self.assertEqual(bridge.device_on, 1.0)
        param_writes = [c for m, c in bridge.calls if m == "ableton.set_device_parameter"]
        self.assertEqual(
            [c["parameter"] for c in param_writes], ["Device On", "Device On", "Output"]
        )

    def test_level_matches_glue_saturator_and_utility(self) -> None:
        cases = [
            ("GlueCompressor", "Glue Compressor", "Output"),
            ("Saturator", "Saturator", "Output"),
            ("StereoGain", "Utility", "Gain"),
        ]
        for class_name, device_name, expected_param in cases:
            with self.subTest(class_name=class_name):
                bridge = MixingBridge(class_name=class_name, device_name=device_name)
                result = level_match_device(
                    _policy(bridge), track=0, device=device_name, seconds=1.0
                )
                self.assertTrue(result["changed"])
                self.assertEqual(result["gain_parameter"], expected_param)
                self.assertEqual(bridge.device_on, 1.0)

    def test_already_matched_within_tolerance_makes_no_gain_write(self) -> None:
        bridge = MixingBridge(class_name="Compressor2")
        bridge.effect_delta_db = 0.02
        result = level_match_device(_policy(bridge), track=0, device=0, seconds=1.0)

        self.assertFalse(result["changed"])
        writes = [c["parameter"] for m, c in bridge.calls if m == "ableton.set_device_parameter"]
        self.assertEqual(writes, ["Device On", "Device On"])
        self.assertEqual(bridge.device_on, 1.0)

    def test_restores_device_on_if_bypassed_meter_read_fails(self) -> None:
        bridge = MixingBridge()
        bridge.fail_on_read_levels_call = 2
        with self.assertRaises(AdapterRefused):
            level_match_device(_policy(bridge), track=0, device=0, seconds=1.0)
        self.assertEqual(bridge.device_on, 1.0)

    def test_reports_combined_error_if_restore_fails_too(self) -> None:
        bridge = MixingBridge()
        bridge.fail_on_read_levels_call = 2
        bridge.fail_on_restore = True
        with self.assertRaises(MixingError) as ctx:
            level_match_device(_policy(bridge), track=0, device=0, seconds=1.0)
        self.assertIn("failed to re-enable 'Device On'", str(ctx.exception))

    def test_refuses_bad_device_track_or_window_states(self) -> None:
        with self.subTest("already bypassed"):
            b = MixingBridge(device_on_value=0.0)
            with self.assertRaisesRegex(MixingError, "currently bypassed"):
                level_match_device(_policy(b), track=0, device=0, seconds=1.0)

        with self.subTest("missing Device On"):
            b = MixingBridge(include_device_on=False)
            with self.assertRaisesRegex(MixingError, "no 'Device On'"):
                level_match_device(_policy(b), track=0, device=0, seconds=1.0)

        with self.subTest("missing gain parameter"):
            b = MixingBridge(include_gain_param=False)
            with self.assertRaisesRegex(MixingError, "no continuous Output or Gain"):
                level_match_device(_policy(b), track=0, device=0, seconds=1.0)

        with self.subTest("midi track"):
            b = MixingBridge(track_meter="midi")
            with self.assertRaisesRegex(MixingError, "outputs MIDI"):
                level_match_device(_policy(b), track=0, device=0, seconds=1.0)

        with self.subTest("silent loop"):
            b = MixingBridge(base_rms=0.0)
            b.zero_rms = True
            with self.assertRaisesRegex(MixingError, "0.0 RMS"):
                level_match_device(_policy(b), track=0, device=0, seconds=1.0)

        with self.subTest("stopped early"):
            b = MixingBridge()
            b.stopped_early = True
            with self.assertRaisesRegex(MixingError, "transport stopped"):
                level_match_device(_policy(b), track=0, device=0, seconds=1.0)

        with self.subTest("zero samples"):
            b = MixingBridge()
            b.zero_samples = True
            with self.assertRaisesRegex(MixingError, "no meter samples"):
                level_match_device(_policy(b), track=0, device=0, seconds=1.0)

    def test_requeries_filtered_params_when_device_is_compact(self) -> None:
        bridge = MixingBridge(class_name="Roar", device_name="Multiband")
        bridge.compact_when_unfiltered = True
        bridge.device_path = None
        result = level_match_device(_policy(bridge), track=0, device="Multiband", seconds=1.0)

        self.assertTrue(result["changed"])
        self.assertEqual(result["device"]["path"], "Multiband")
        get_calls = [c for m, c in bridge.calls if m == "ableton.get_device"]
        self.assertEqual(len(get_calls), 2)
        self.assertIn("parameters", get_calls[1])

    def test_rejects_malformed_bridge_payloads(self) -> None:
        with self.subTest("malformed get_device"):
            b = MixingBridge()
            b.malformed_device = {"device": "not-an-object"}
            with self.assertRaises(AdapterResponseError):
                level_match_device(_policy(b), track=0, device=0, seconds=1.0)

        with self.subTest("bool Device On"):
            b = MixingBridge(device_on_value=False)  # type: ignore[arg-type]
            with self.assertRaises(AdapterResponseError):
                level_match_device(_policy(b), track=0, device=0, seconds=1.0)

        with self.subTest("nan gain value"):
            b = MixingBridge(gain_db=math.nan)
            b.malformed_device = {
                "device": {
                    "index": 0,
                    "name": "Compressor",
                    "class_name": "Compressor2",
                    "parameters": [
                        {"name": "Device On", "value": 1.0},
                        {
                            "name": "Output",
                            "value": math.nan,
                            "display": "0.00 dB",
                            "min": -36.0,
                            "max": 36.0,
                        },
                    ],
                }
            }
            with self.assertRaises(AdapterResponseError):
                level_match_device(_policy(b), track=0, device=0, seconds=1.0)

        with self.subTest("non-finite min/max ignored as non-continuous"):
            b = MixingBridge()
            b.malformed_device = {
                "device": {
                    "index": 0,
                    "name": "Compressor",
                    "class_name": "Compressor2",
                    "parameters": [
                        {"name": "Device On", "value": 1.0},
                        {
                            "name": "Output",
                            "value": 0.0,
                            "display": "0.00 dB",
                            "min": -math.inf,
                            "max": math.inf,
                        },
                    ],
                }
            }
            with self.assertRaises(MixingError):
                level_match_device(_policy(b), track=0, device=0, seconds=1.0)

        with self.subTest("bool sample_count"):
            b = MixingBridge()
            b.malformed_levels = {
                "tracks": [{"sample_count": True, "rms_of_samples": 0.4, "name": "Vocals"}]
            }
            with self.assertRaises(AdapterResponseError):
                level_match_device(_policy(b), track=0, device=0, seconds=1.0)

        with self.subTest("nan in set_device_parameter after"):
            b = MixingBridge()
            b.malformed_set_result = {"after": {"value": math.nan, "display": "nan"}}
            with self.assertRaises(AdapterResponseError):
                level_match_device(_policy(b), track=0, device=0, seconds=1.0)

        with self.subTest("malformed read_levels"):
            b = MixingBridge()
            b.malformed_levels = {"tracks": [{"sample_count": 10, "rms_of_samples": math.nan}]}
            with self.assertRaises(AdapterResponseError):
                level_match_device(_policy(b), track=0, device=0, seconds=1.0)


class SetThresholdForGainReductionTests(unittest.TestCase):
    def test_binary_search_converges_to_target_gain_reduction(self) -> None:
        bridge = MixingBridge(class_name="Compressor2", threshold_db=0.0)
        # Model: reduction_db = 0.5 * (-12 - threshold). 4 dB reduction -> threshold = -20 dB.
        result = set_threshold_for_gain_reduction(
            _policy(bridge),
            track=0,
            device="Compressor",
            target_db=4.0,
            seconds=1.0,
            tolerance_db=0.5,
            max_steps=6,
        )

        self.assertTrue(result["within_tolerance"])
        self.assertLessEqual(abs(result["measured_reduction_db"] - 4.0), 0.5)
        self.assertAlmostEqual(bridge.threshold_db, -20.0, delta=1.5)
        self.assertEqual(bridge.device_on, 1.0)

    def test_stops_after_max_steps_and_applies_best_threshold(self) -> None:
        bridge = MixingBridge(class_name="Compressor2", threshold_db=-5.0)
        # Step 1 tries -20 dB (4 dB reduction), step 2 tries -30 dB (9 dB reduction).
        # For target_db=5.5, step 1 (error 1.5 dB) beats step 2 (error 3.5 dB), so
        # the loop finishes max_steps=2 and re-applies step 1 (-20 dB).
        result = set_threshold_for_gain_reduction(
            _policy(bridge),
            track=0,
            device=0,
            target_db=5.5,
            seconds=1.0,
            tolerance_db=0.01,
            max_steps=2,
        )

        self.assertFalse(result["within_tolerance"])
        self.assertEqual(len(result["steps"]), 2)
        best = min(result["steps"], key=lambda s: abs(s["reduction_db"] - 5.5))
        self.assertAlmostEqual(bridge.threshold_db, best["threshold_raw"], places=5)

    def test_restores_original_threshold_on_mid_search_error(self) -> None:
        bridge = MixingBridge(class_name="Compressor2", threshold_db=-8.0)
        # Call 1 = bypassed baseline, Call 2 = first active search step -> fail.
        bridge.fail_on_read_levels_call = 2
        with self.assertRaises(AdapterRefused):
            set_threshold_for_gain_reduction(
                _policy(bridge),
                track=0,
                device=0,
                target_db=4.0,
                seconds=1.0,
            )
        self.assertEqual(bridge.threshold_db, -8.0)
        self.assertEqual(bridge.device_on, 1.0)

    def test_reports_combined_error_when_threshold_restore_fails(self) -> None:
        bridge = MixingBridge(class_name="Compressor2", threshold_db=-8.0)
        bridge.fail_on_read_levels_call = 2
        bridge.fail_on_threshold_restore = True
        with self.assertRaises(MixingError) as ctx:
            set_threshold_for_gain_reduction(
                _policy(bridge),
                track=0,
                device=0,
                target_db=4.0,
                seconds=1.0,
            )
        self.assertIn("failed to restore 'Threshold'", str(ctx.exception))

    def test_validates_inputs_and_missing_threshold(self) -> None:
        bridge = MixingBridge(include_threshold_param=False)
        with self.assertRaisesRegex(MixingError, "no continuous 'Threshold'"):
            set_threshold_for_gain_reduction(_policy(bridge), 0, 0, target_db=3.0, seconds=1.0)
        with self.assertRaisesRegex(MixingError, "max_steps"):
            set_threshold_for_gain_reduction(_policy(bridge), 0, 0, target_db=3.0, max_steps=99)
        with self.assertRaisesRegex(MixingError, "target_db"):
            set_threshold_for_gain_reduction(_policy(bridge), 0, 0, target_db=-2.0)


class MixingMcpToolTests(unittest.TestCase):
    def test_mcp_tools_format_json_and_errors(self) -> None:
        bridge = MixingBridge()
        mcp = build_mcp(AbletonianConfig(), bridge=bridge)

        out = _tool_text(
            asyncio.run(
                mcp.call_tool("level_match_device", {"track": 0, "device": 0, "seconds": 1})
            )
        )
        parsed = json.loads(out)
        self.assertEqual(parsed["gain_parameter"], "Output")
        self.assertTrue(parsed["changed"])

        out_t = _tool_text(
            asyncio.run(
                mcp.call_tool(
                    "set_threshold_for_gain_reduction",
                    {"track": 0, "device": 0, "target_db": 4.0, "seconds": 1.0},
                )
            )
        )
        parsed_t = json.loads(out_t)
        self.assertTrue(parsed_t["within_tolerance"])

        bridge.device_on = 0.0
        err_text = _tool_text(
            asyncio.run(
                mcp.call_tool("level_match_device", {"track": 0, "device": 0, "seconds": 1})
            )
        )
        self.assertIn("Could not level-match device", err_text)
        self.assertIn("currently bypassed", err_text)


if __name__ == "__main__":
    unittest.main()
