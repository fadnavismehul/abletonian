"""Meter-driven mixing workflows built on read_levels and device parameters (issue #60).

Both workflows compose SafetyPolicy-gated calls (get_device, read_levels,
set_device_parameter) so the transport must already be running on a loop
picked by the musician. Any temporary bypass of ``Device On`` is always
restored before returning or raising.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping
from typing import Any

from abletonian.adapters.base import (
    AdapterError,
    AdapterResponseError,
    DeviceRead,
    DeviceRef,
    LevelRead,
    ParameterChange,
    TrackRef,
)
from abletonian.policy import PolicyRefused, SafetyPolicy

# Verified in Ableton Live 12.4.17 on 2026-12-16: Compressor2, GlueCompressor,
# and Saturator all expose "Output" as their numeric makeup/output level;
# Utility (StereoGain) exposes "Gain" (mapped via PARAMETER_ALIASES in Live).
GAIN_PARAM_BY_CLASS: dict[str, tuple[str, ...]] = {
    "Compressor2": ("Output",),
    "GlueCompressor": ("Output",),
    "Saturator": ("Output",),
    "StereoGain": ("Gain", "Output"),
}
FALLBACK_GAIN_NAMES: tuple[str, ...] = ("Output", "Output Gain", "Makeup", "Gain")
_DB_PATTERN = re.compile(r"^\s*([-+]?(?:\d+(?:\.\d+)?|\.\d+))\s*dB\s*$", re.IGNORECASE)
_METER_NOTE = (
    "Live's read_levels reports 0.0..1.0 meter positions rather than calibrated dBFS, "
    "so dB deltas are 20*log10 estimates across meter readings."
)


class MixingError(ValueError):
    """Raised when a mixing workflow cannot run safely on the target device or track."""


def level_match_device(
    policy: SafetyPolicy,
    track: TrackRef,
    device: DeviceRef,
    seconds: float = 4.0,
) -> dict[str, Any]:
    """Match a device's enabled output level to its bypassed output level."""

    _validate_track_and_device(track, device)
    window = _validate_seconds(seconds)
    daw = policy.adapter

    device_info, params = _read_device_with_full_params(
        policy, track, device, candidates=FALLBACK_GAIN_NAMES
    )
    device_on = _require_device_on(params, device_info)
    gain_param = _find_gain_parameter(device_info, params)
    current_db = _parse_db(gain_param)
    gain_name = str(gain_param["name"])
    before = {
        "value": _require_finite_number(gain_param.get("value"), f"{gain_name}.value"),
        "display": str(gain_param.get("display", "")),
    }

    on_sample = _sample_track_level(policy, track, window)
    on_rms = on_sample["rms_of_samples"]

    off_sample = _sample_bypassed_level(policy, track, device, device_on, window)
    off_rms = off_sample["rms_of_samples"]

    delta_db = 20.0 * (math.log10(off_rms) - math.log10(on_rms))

    if abs(delta_db) < 0.05:
        return {
            "track": on_sample["track"],
            "device": device_info,
            "gain_parameter": gain_name,
            "seconds": window,
            "on_rms": on_rms,
            "off_rms": off_rms,
            "delta_db": round(delta_db, 3),
            "changed": False,
            "before": before,
            "after": before,
            "note": f"Already within 0.05 dB; no adjustment applied. {_METER_NOTE}",
        }

    target_db = current_db + delta_db
    target_text = f"{target_db:.2f} dB"
    change_req = ParameterChange(
        track=track, device=device, parameter=gain_name, value=target_text
    )
    changed = policy.run(
        "set_device_parameter", change_req, lambda: daw.set_device_parameter(change_req)
    )
    if not isinstance(changed, Mapping):
        raise AdapterResponseError("set_device_parameter result must be an object")
    raw_device_after = changed.get("device")
    if raw_device_after is None:
        device_after = device_info
    elif isinstance(raw_device_after, Mapping):
        device_after = _sanitize_device_info(raw_device_after)
    else:
        raise AdapterResponseError("set_device_parameter returned invalid device metadata")

    result: dict[str, Any] = {
        "track": on_sample["track"],
        "device": device_after,
        "gain_parameter": gain_name,
        "seconds": window,
        "on_rms": on_rms,
        "off_rms": off_rms,
        "delta_db": round(delta_db, 3),
        "changed": True,
        "before": _sanitize_param_state(
            changed.get("before"), before, "set_device_parameter.before"
        ),
        "after": _sanitize_param_state(
            changed.get("after"), {"display": target_text}, "set_device_parameter.after"
        ),
        "note": _METER_NOTE,
    }
    if changed.get("note"):
        result["clamp_note"] = str(changed["note"])
    return result


def set_threshold_for_gain_reduction(
    policy: SafetyPolicy,
    track: TrackRef,
    device: DeviceRef,
    target_db: float,
    seconds: float = 4.0,
    tolerance_db: float = 0.5,
    max_steps: int = 6,
) -> dict[str, Any]:
    """Adjust a compressor's Threshold until playback reduction matches ``target_db``."""

    _validate_track_and_device(track, device)
    target = _validate_positive(target_db, "target_db", maximum=40.0)
    window = _validate_seconds(seconds)
    tolerance = _validate_positive(tolerance_db, "tolerance_db", maximum=20.0)
    if isinstance(max_steps, bool) or not isinstance(max_steps, int) or not 1 <= max_steps <= 12:
        raise MixingError("max_steps must be a whole number from 1 to 12")
    daw = policy.adapter

    device_info, params = _read_device_with_full_params(
        policy, track, device, candidates=("Threshold",)
    )
    device_on = _require_device_on(params, device_info)
    threshold_param = _find_threshold_parameter(device_info, params)
    threshold_name = str(threshold_param["name"])
    low = _require_finite_number(threshold_param.get("min"), f"{threshold_name}.min")
    high = _require_finite_number(threshold_param.get("max"), f"{threshold_name}.max")
    original_raw = _require_finite_number(threshold_param.get("value"), f"{threshold_name}.value")
    before = {
        "value": original_raw,
        "display": str(threshold_param.get("display", "")),
    }

    baseline = _sample_bypassed_level(policy, track, device, device_on, window)
    baseline_rms = baseline["rms_of_samples"]

    steps: list[dict[str, Any]] = []
    best_step: dict[str, Any] | None = None
    best_raw: float | None = None
    best_error: float | None = None
    last_written_raw: float | None = None
    lo, hi = low, high
    within_tolerance = False

    try:
        for step_index in range(1, max_steps + 1):
            mid = (lo + hi) / 2.0
            set_req = ParameterChange(
                track=track, device=device, parameter=threshold_name, value={"raw": mid}
            )
            set_result = policy.run(
                "set_device_parameter", set_req, lambda r=set_req: daw.set_device_parameter(r)
            )
            if not isinstance(set_result, Mapping):
                raise AdapterResponseError("set_device_parameter result must be an object")
            last_written_raw = mid
            after_state = _sanitize_param_state(
                set_result.get("after"),
                {"value": round(mid, 6), "display": ""},
                "set_device_parameter.after",
            )
            shown = after_state["display"]

            sample = _sample_track_level(policy, track, window)
            active_rms = sample["rms_of_samples"]
            reduction_db = max(0.0, 20.0 * (math.log10(baseline_rms) - math.log10(active_rms)))
            error_db = abs(reduction_db - target)
            entry = {
                "step": step_index,
                "threshold_raw": round(mid, 6),
                "threshold_display": shown,
                "active_rms": active_rms,
                "reduction_db": round(reduction_db, 3),
            }
            steps.append(entry)
            if best_error is None or error_db < best_error:
                best_step = entry
                best_raw = mid
                best_error = error_db
            if error_db <= tolerance:
                within_tolerance = True
                break
            if reduction_db < target:
                # Lower raw threshold produces stronger compression.
                hi = mid
            else:
                lo = mid

        assert best_step is not None
        assert best_raw is not None
        final_after: dict[str, Any] = {
            "value": best_step["threshold_raw"],
            "display": best_step["threshold_display"],
        }
        if last_written_raw != best_raw:
            best_req = ParameterChange(
                track=track,
                device=device,
                parameter=threshold_name,
                value={"raw": best_raw},
            )
            best_res = policy.run(
                "set_device_parameter", best_req, lambda: daw.set_device_parameter(best_req)
            )
            if not isinstance(best_res, Mapping):
                raise AdapterResponseError("set_device_parameter result must be an object")
            final_after = _sanitize_param_state(
                best_res.get("after"), final_after, "set_device_parameter.after"
            )
    except Exception as exc:
        if last_written_raw is not None:
            restore_req = ParameterChange(
                track=track, device=device, parameter=threshold_name, value={"raw": original_raw}
            )
            try:
                policy.run(
                    "set_device_parameter",
                    restore_req,
                    lambda: daw.set_device_parameter(restore_req),
                )
            except (AdapterError, PolicyRefused) as restore_exc:
                raise MixingError(
                    f"{exc}; additionally failed to restore '{threshold_name}': {restore_exc}"
                ) from exc
        raise

    return {
        "track": baseline["track"],
        "device": device_info,
        "target_db": target,
        "measured_reduction_db": best_step["reduction_db"],
        "within_tolerance": within_tolerance,
        "baseline_rms": baseline_rms,
        "threshold_before": before,
        "threshold_after": final_after,
        "steps": steps,
        "note": _METER_NOTE,
    }


def _read_device_with_full_params(
    policy: SafetyPolicy,
    track: TrackRef,
    device: DeviceRef,
    candidates: tuple[str, ...],
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    daw = policy.adapter
    read_req = DeviceRead(track=track, device=device)
    payload = policy.run("get_device", read_req, lambda: daw.get_device(read_req))
    device_info, params, compact = _parse_device_payload(payload)
    if not compact:
        return device_info, params

    class_name = device_info.get("class_name", "")
    class_candidates = GAIN_PARAM_BY_CLASS.get(class_name, candidates)
    wanted = ("Device On", *dict.fromkeys((*class_candidates, *candidates)))
    wanted_lower = {name.lower() for name in wanted}
    matched = [
        str(p["name"])
        for p in params
        if str(p.get("name", "")).lower() in wanted_lower
    ]
    filter_names = tuple(dict.fromkeys(matched if len(matched) > 1 else wanted))
    filtered_req = DeviceRead(track=track, device=device, parameters=filter_names)
    filtered_payload = policy.run("get_device", filtered_req, lambda: daw.get_device(filtered_req))
    device_info, full_params, _ = _parse_device_payload(filtered_payload)
    return device_info, full_params


def _sample_bypassed_level(
    policy: SafetyPolicy,
    track: TrackRef,
    device: DeviceRef,
    device_on_name: str,
    seconds: float,
) -> dict[str, Any]:
    daw = policy.adapter
    bypass_req = ParameterChange(
        track=track, device=device, parameter=device_on_name, value={"raw": 0.0}
    )
    restore_req = ParameterChange(
        track=track, device=device, parameter=device_on_name, value={"raw": 1.0}
    )
    policy.run("set_device_parameter", bypass_req, lambda: daw.set_device_parameter(bypass_req))
    try:
        sample = _sample_track_level(policy, track, seconds)
    except Exception as exc:
        try:
            policy.run(
                "set_device_parameter", restore_req, lambda: daw.set_device_parameter(restore_req)
            )
        except (AdapterError, PolicyRefused) as restore_exc:
            raise MixingError(
                f"{exc}; additionally failed to re-enable '{device_on_name}': {restore_exc}"
            ) from exc
        raise
    policy.run("set_device_parameter", restore_req, lambda: daw.set_device_parameter(restore_req))
    return sample


def _sample_track_level(
    policy: SafetyPolicy, track: TrackRef, seconds: float
) -> dict[str, Any]:
    req = LevelRead(tracks=(track,), seconds=seconds)
    payload = policy.run("read_levels", req, lambda: policy.adapter.read_levels(req))
    if not isinstance(payload, Mapping):
        raise AdapterResponseError("read_levels result must be an object")
    window = payload.get("window")
    if isinstance(window, Mapping) and window.get("stopped_early"):
        raise MixingError(
            "transport stopped during the meter window; keep playback running on a loop and retry"
        )
    tracks = payload.get("tracks")
    if not isinstance(tracks, list) or not tracks or not isinstance(tracks[0], Mapping):
        raise AdapterResponseError("read_levels result did not include the target track")
    entry = tracks[0]
    if entry.get("meter") == "midi":
        raise MixingError(f"track '{entry.get('name', track)}' outputs MIDI, not audio")
    samples = entry.get("sample_count")
    if isinstance(samples, bool) or not isinstance(samples, int):
        raise AdapterResponseError("read_levels returned an invalid sample_count value")
    if samples <= 0:
        raise MixingError(f"no meter samples were recorded for '{entry.get('name', track)}'")
    rms = _require_finite_number(entry.get("rms_of_samples"), "read_levels.rms_of_samples")
    if rms <= 0.0:
        raise MixingError(
            f"track '{entry.get('name', track)}' read 0.0 RMS over the {seconds:g} s window; "
            "pick a louder part of the song loop and retry"
        )
    raw_kind = entry.get("kind", "track")
    if not isinstance(raw_kind, str) or not raw_kind:
        raise AdapterResponseError("read_levels returned an invalid track kind")
    raw_peak = entry.get("peak")
    peak = _require_finite_number(raw_peak, "read_levels.peak") if raw_peak is not None else None
    return {
        "track": {
            "kind": raw_kind,
            "index": _require_optional_int(entry.get("index"), "read_levels.track.index"),
            "name": str(entry.get("name", track)),
        },
        "rms_of_samples": rms,
        "peak": peak,
    }


def _parse_device_payload(
    payload: Any,
) -> tuple[dict[str, Any], list[dict[str, Any]], bool]:
    if not isinstance(payload, Mapping):
        raise AdapterResponseError("get_device result must be an object")
    device_info = payload.get("device")
    if not isinstance(device_info, Mapping):
        raise AdapterResponseError("get_device result has no device info")
    params = device_info.get("parameters")
    if not isinstance(params, list) or not all(isinstance(p, Mapping) for p in params):
        raise AdapterResponseError("get_device result has no parameter list")
    return (
        _sanitize_device_info(device_info),
        [dict(p) for p in params],
        bool(device_info.get("parameters_compact", False)),
    )


def _sanitize_device_info(device_info: Mapping[str, Any]) -> dict[str, Any]:
    name = str(device_info.get("name", ""))
    raw_path = device_info.get("path")
    path = raw_path if isinstance(raw_path, str) and raw_path else name
    return {
        "index": _require_optional_int(device_info.get("index"), "device.index"),
        "name": name,
        "class_name": str(device_info.get("class_name", "")),
        "path": path,
    }


def _sanitize_param_state(
    block: Any, fallback: dict[str, Any], label: str
) -> dict[str, Any]:
    if block is None:
        return dict(fallback)
    if not isinstance(block, Mapping):
        raise AdapterResponseError(f"invalid '{label}' object in bridge response")
    cleaned: dict[str, Any] = {}
    if "value" in block:
        cleaned["value"] = _require_finite_number(block["value"], f"{label}.value")
    if "display" in block or "display" in fallback:
        cleaned["display"] = str(block.get("display", fallback.get("display", "")))
    if not cleaned:
        raise AdapterResponseError(f"empty '{label}' object in bridge response")
    return cleaned


def _require_optional_int(value: Any, label: str) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise AdapterResponseError(f"invalid integer field '{label}' in bridge response")
    return value


def _require_finite_number(value: Any, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise AdapterResponseError(f"invalid numeric field '{label}' in bridge response")
    return float(value)


def _require_device_on(params: list[dict[str, Any]], device_info: Mapping[str, Any]) -> str:
    for param in params:
        if str(param.get("name", "")).lower() == "device on":
            value = _require_finite_number(param.get("value"), "Device On.value")
            if value == 0.0:
                raise MixingError(
                    f"device '{device_info['name']}' is currently bypassed (Device On is Off); "
                    "turn it on before measuring"
                )
            return str(param["name"])
    raise MixingError(f"device '{device_info['name']}' has no 'Device On' bypass parameter")


def _find_gain_parameter(
    device_info: Mapping[str, Any], params: list[dict[str, Any]]
) -> dict[str, Any]:
    class_name = str(device_info.get("class_name", ""))
    candidates = GAIN_PARAM_BY_CLASS.get(class_name, FALLBACK_GAIN_NAMES)
    for wanted in candidates:
        for param in params:
            if str(param.get("name", "")).lower() == wanted.lower() and _is_continuous_param(param):
                return param
    raise MixingError(
        f"device '{device_info['name']}' ({class_name or 'unknown class'}) has no continuous "
        "Output or Gain parameter to level-match"
    )


def _find_threshold_parameter(
    device_info: Mapping[str, Any], params: list[dict[str, Any]]
) -> dict[str, Any]:
    for param in params:
        if str(param.get("name", "")).lower() == "threshold" and _is_continuous_param(param):
            return param
    raise MixingError(f"device '{device_info['name']}' has no continuous 'Threshold' parameter")


def _is_continuous_param(param: Mapping[str, Any]) -> bool:
    if param.get("options"):
        return False
    low = param.get("min")
    high = param.get("max")
    if isinstance(low, bool) or isinstance(high, bool):
        return False
    if not isinstance(low, (int, float)) or not isinstance(high, (int, float)):
        return False
    if not math.isfinite(low) or not math.isfinite(high):
        return False
    return float(high) > float(low)


def _parse_db(param: Mapping[str, Any]) -> float:
    display = str(param.get("display", "")).strip()
    if display.lower() == "-inf db":
        raise MixingError(f"parameter '{param.get('name')}' is at -inf dB and cannot be scaled")
    match = _DB_PATTERN.match(display)
    if match:
        return float(match.group(1))
    raise MixingError(
        f"could not read dB value from '{param.get('name')}' display '{display}'"
    )


def _validate_track_and_device(track: Any, device: Any) -> None:
    if isinstance(track, bool) or not isinstance(track, (int, str)):
        raise MixingError("track must be an index or name")
    if isinstance(device, bool) or not isinstance(device, (int, str)):
        raise MixingError("device must be an index, name, or path")


def _validate_seconds(seconds: Any) -> float:
    if (
        isinstance(seconds, bool)
        or not isinstance(seconds, (int, float))
        or not math.isfinite(seconds)
    ):
        raise MixingError("seconds must be a finite number")
    value = float(seconds)
    if not LevelRead.MIN_SECONDS <= value <= LevelRead.MAX_SECONDS:
        raise MixingError(
            f"seconds must be from {LevelRead.MIN_SECONDS} to "
            f"{LevelRead.MAX_SECONDS}, got {seconds}"
        )
    return value


def _validate_positive(value: Any, label: str, maximum: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise MixingError(f"{label} must be a finite number")
    num = float(value)
    if num <= 0.0 or num > maximum:
        raise MixingError(f"{label} must be above 0 and at most {maximum}, got {value}")
    return num
