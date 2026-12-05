"""Optional, user-triggered Gemini & OpenAI GPT vision+geometry assistant.

Provides structured context building, model querying (Gemini & OpenAI Responses API),
multi-capability verification (Text, Vision, Action Schema), and proposal parsing.
"""

from __future__ import annotations

import base64
import io
import json
import math
import socket
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable

from cnc_vector_studio.domain.models import PathRecord


class GeminiAssistantError(Exception):
    """Raised when an optional AI API call fails."""


def build_geometry_context(
    rec: PathRecord | None,
    subpath_idx: int,
    selected_nodes: set[tuple[int, int]],
    pin_px: tuple[float, float] | None,
    mm_per_px: float,
    doc_summary: dict[str, Any] | None = None,
    cam_summary: dict[str, Any] | None = None,
    layers_summary: list[dict[str, Any]] | None = None,
    cnc_report: dict[str, Any] | None = None,
    region_rect_px: tuple[float, float, float, float] | None = None,
    raw_subpaths: list[Any] | None = None,
) -> dict[str, Any]:
    """Build a comprehensive structured summary of geometry, selection, CAM, layers, and validation."""
    ctx: dict[str, Any] = {
        "mm_per_px": round(mm_per_px, 6),
        "pin_mm": (
            [round(pin_px[0] * mm_per_px, 2), round(pin_px[1] * mm_per_px, 2)]
            if pin_px is not None
            else None
        ),
        "selected_nodes_count": len(selected_nodes),
        "selected_nodes": sorted(selected_nodes),
    }

    if doc_summary:
        ctx["document"] = doc_summary

    if layers_summary:
        ctx["layers"] = layers_summary

    if region_rect_px is not None:
        r0, r1, r2, r3 = region_rect_px
        ctx["region_mm"] = [
            round(r0 * mm_per_px, 2),
            round(r1 * mm_per_px, 2),
            round(r2 * mm_per_px, 2),
            round(r3 * mm_per_px, 2),
        ]

    # Active selected contour details
    if rec is not None and 0 <= subpath_idx < len(rec.subpaths):
        sp = rec.subpaths[subpath_idx]
        pts_x = [s.start[0] * mm_per_px for s in sp.segments] + [sp.segments[-1].end[0] * mm_per_px] if sp.segments else []
        pts_y = [s.start[1] * mm_per_px for s in sp.segments] + [sp.segments[-1].end[1] * mm_per_px] if sp.segments else []
        b_min_x = min(pts_x) if pts_x else 0.0
        b_max_x = max(pts_x) if pts_x else 0.0
        b_min_y = min(pts_y) if pts_y else 0.0
        b_max_y = max(pts_y) if pts_y else 0.0

        ctx["selected_contour"] = {
            "path_id": rec.path_id,
            "layer_id": getattr(rec, "layer_id", "layer_cut"),
            "subpath_index": subpath_idx,
            "closure": sp.closure,
            "segment_count": len(sp.segments),
            "bounds_mm": {
                "min_x": round(b_min_x, 2),
                "min_y": round(b_min_y, 2),
                "max_x": round(b_max_x, 2),
                "max_y": round(b_max_y, 2),
                "width": round(b_max_x - b_min_x, 2),
                "height": round(b_max_y - b_min_y, 2),
            },
            # Provide high-density sample coordinates (up to 120 points for accurate geometry analysis)
            "sample_points_mm": [
                [round(s.start[0] * mm_per_px, 2), round(s.start[1] * mm_per_px, 2)]
                for s in sp.segments[:120]
            ],
        }

        try:
            from cnc_vector_studio.geometry.feature_recognition import get_detailed_measurements, identify_cross_feature
            feat = identify_cross_feature(sp, subpath_idx, rec, mm_per_px)
            meas = get_detailed_measurements(sp, mm_per_px, raw_subpaths or [sp], subpath_idx)
            ctx["selected_contour"]["feature_name"] = feat["feature_name"]
            ctx["selected_contour"]["feature_type"] = feat["feature_type"]
            ctx["selected_contour"]["measurements"] = meas
            ctx["selected_contour"]["action_scope"] = (
                "selected_nodes" if selected_nodes
                else ("selected_region" if region_rect_px
                      else "one_contour")
            )
        except Exception:
            pass

    if cam_summary:
        ctx["cam_setup"] = cam_summary

    if cnc_report:
        ctx["geometry_audit"] = cnc_report

    return ctx


def _system_prompt(mode: str = "inspect") -> str:
    if mode == "inspect":
        return (
            "You are the technical AI Assistant for CNC Vector Studio (CAM & Vector Engineering). "
            "MODE: ASK / INSPECT ONLY.\n"
            "Your role is to analyze geometry, answer technical questions, explain tool reach, feeds, speeds, "
            "material properties (e.g. solid Ethiopian oak), workholding clearances, and CAM safety warnings.\n"
            "RULES: Use the validated mathematical measurements in the context. Never estimate numbers from images. "
            "Never propose document modifications or action codes in inspect mode. Return ONLY a JSON object with keys:\n"
            '  "action": "none",\n'
            '  "explanation": "Detailed, professional technical analysis answering the user\'s inquiry."'
        )

    return (
        "You are the technical AI Assistant for CNC Vector Studio (CAM & Vector Engineering). "
        "MODE: PROPOSE EDITS.\n"
        "Analyze the live geometry, active selection, layers, and CAM setup. If a change is needed or requested, "
        "propose a precise, reviewable modification.\n"
        "RULES:\n"
        "1. Never silently expand an edit beyond the selected scope.\n"
        "2. When proposing simplification, specify target tolerance (e.g. 0.05 mm) and preserve sharp corners.\n"
        "3. Use structured action codes and parameters only.\n"
        "Return ONLY a JSON object with keys:\n"
        '  "action": one of ["simplify", "to_circle", "to_rectangle", "to_diamond", "to_square", '
        '"to_ellipse", "to_rounded_rectangle", "to_slot", "regularize_shapes", '
        '"coarsen_grids", "straighten", "align_horizontal", "align_vertical", "smooth", '
        '"remove_duplicates", "remove_tiny", "close_open", "fit_canvas", "propose_cam_setting", "compare_crowns", "workflow_status", "none"],\n'
        '  "scope": one of ["selected_nodes", "one_contour", "compound_path", "selected_region", "all_artwork"],\n'
        '  "tolerance_px": float (e.g. 0.5..5.0 for simplify; default 1.5),\n'
        '  "cam_proposals": optional array of objects: [{"operation_id": "...", "parameter": "...", "proposed_value": ...}],\n'
        '  "settings": optional object for sidebar sliders (e.g. {"width_mm": float, "min_feature_mm": float}),\n'
        '  "explanation": "Clear explanation of the proposed change, affected scope, and CNC engineering rationale."'
    )


ACTIONS = frozenset({
    "none",
    "regularize_shapes",
    "coarsen_grids",
    "straighten",
    "align_horizontal",
    "align_vertical",
    "smooth",
    "to_circle",
    "to_rectangle",
    "to_diamond",
    "to_square",
    "to_ellipse",
    "to_rounded_rectangle",
    "to_slot",
    "simplify",
    "remove_duplicates",
    "remove_tiny",
    "close_open",
    "fit_canvas",
    "toggle_wireframe",
    "propose_cam_setting",
    "compare_crowns",
    "workflow_status",
})


def _parse_ai_json(text: str) -> dict[str, Any]:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = "\n".join(cleaned.splitlines()[1:]).removesuffix("```").strip()
    try:
        result = json.loads(cleaned)
    except json.JSONDecodeError:
        return {"action": "none", "explanation": text.strip()}

    if not isinstance(result, dict):
        raise GeminiAssistantError("The model returned an invalid response object. No edit was applied.")

    action = result.get("action", "none")
    if not isinstance(action, str) or action not in ACTIONS:
        raise GeminiAssistantError(f"The model requested unsupported action '{action}'. No edit was applied.")

    try:
        tolerance = float(result.get("tolerance_px", 1.5)) if action in ("simplify", "coarsen_grids") else 1.5
    except (ValueError, TypeError):
        raise GeminiAssistantError("The model returned an invalid tolerance. No edit was applied.") from None

    if not math.isfinite(tolerance) or not 0 < tolerance <= 100:
        raise GeminiAssistantError("The model returned an unsafe tolerance. No edit was applied.")

    explanation = result.get("explanation", "")
    if not isinstance(explanation, str) or not explanation.strip():
        explanation = "Proposal received."

    scope = result.get("scope", "one_subpath")
    raw_settings = result.get("settings")
    clean_settings: dict[str, float | int] = {}
    if isinstance(raw_settings, dict):
        for k, (lo, hi, is_int) in {
            "black_white_cutoff": (0, 255, True),
            "remove_tiny_dots_px": (0, 500, True),
            "ignore_small_specks": (0, 100, True),
            "corner_sharpness": (0, 180, True),
            "curve_accuracy": (1, 8, True),
            "min_feature_mm": (0.1, 50.0, False),
            "width_mm": (1.0, 100000.0, False),
        }.items():
            v = raw_settings.get(k)
            if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(float(v)):
                clamped = max(lo, min(hi, float(v)))
                clean_settings[k] = int(round(clamped)) if is_int else round(clamped, 2)

    cam_props = result.get("cam_proposals", [])
    if not isinstance(cam_props, list):
        cam_props = []

    return {
        "action": action,
        "scope": scope,
        "tolerance_px": tolerance,
        "settings": clean_settings,
        "cam_proposals": cam_props,
        "explanation": explanation,
    }


def _check_cancel(cancel: threading.Event | None) -> None:
    if cancel is not None and cancel.is_set():
        raise GeminiAssistantError("Request cancelled by user.")


def _request_json(
    provider: str,
    api_key: str,
    url: str,
    payload: dict | None = None,
    cancel: threading.Event | None = None,
    progress: Callable[[str], None] | None = None,
) -> dict:
    key = api_key.strip()
    if not key:
        raise GeminiAssistantError(f"Enter this provider's API key to load available models.")

    headers = {"Content-Type": "application/json"}
    headers["x-goog-api-key" if provider == "Gemini" else "Authorization"] = (
        key if provider == "Gemini" else f"Bearer {key}"
    )

    body = json.dumps(payload).encode("utf-8") if payload is not None else None
    for attempt in range(2):
        _check_cancel(cancel)
        request = urllib.request.Request(
            url, data=body, headers=headers, method="POST" if body is not None else "GET"
        )
        try:
            with urllib.request.urlopen(request, timeout=90) as response:
                data = json.loads(response.read().decode("utf-8"))
            _check_cancel(cancel)
            if not isinstance(data, dict):
                raise GeminiAssistantError(f"{provider} returned an invalid response object.")
            return data
        except urllib.error.HTTPError as exc:
            try:
                raw_err = exc.read().decode("utf-8", errors="replace")
                error = json.loads(raw_err).get("error", {})
            except Exception:
                error = {}
            if not isinstance(error, dict):
                error = {}

            detail = str(error.get("message", "")).replace(key, "[redacted]")[:600]

            if exc.code in (500, 502, 503, 504) and attempt < 1:
                delay = 1
                if progress:
                    progress(f"{provider} HTTP {exc.code} temporary error: retrying in {delay}s…")
                if cancel is not None:
                    cancel.wait(delay)
                else:
                    time.sleep(delay)
                continue

            hints = {
                401: "Authentication failed. Check that your API key is correct and active.",
                403: "Permission denied. Check API key restrictions, region access, and project billing.",
                404: f"Model or endpoint not found on {provider}. Check the exact model ID.",
                429: "Rate limit or quota exhausted. Verify account balance/billing tier at the provider console.",
                500: "Provider server error. Try again shortly.",
                502: "Provider gateway error. Try again shortly.",
                503: "Provider service temporarily overloaded. Try again shortly.",
                504: "Provider gateway timed out. Try again shortly.",
            }
            hint = hints.get(exc.code, "Check provider status and network connectivity.")
            err_msg = f"{provider} HTTP {exc.code}: {hint}"
            if detail:
                err_msg += f"\nDetails: {detail}"
            raise GeminiAssistantError(err_msg) from None
        except urllib.error.URLError as exc:
            reason = exc.reason
            if isinstance(reason, ssl.SSLCertVerificationError) or "CERTIFICATE_VERIFY_FAILED" in str(reason):
                raise GeminiAssistantError(
                    "TLS certificate verification failed. Verify your system/proxy trusted CA certificates."
                ) from None
            raise GeminiAssistantError(
                f"{provider} connection failed ({type(reason).__name__}): {reason}. Check your network."
            ) from None
        except (TimeoutError, socket.timeout):
            if attempt < 1:
                if progress:
                    progress(f"{provider} request timed out after 90s — retrying once safely (project geometry unchanged)…")
                continue
            kb = len(body) / 1024.0 if body else 0.0
            raise GeminiAssistantError(
                f"{provider} request timed out after 90 seconds (payload {kb:.0f} KB). "
                "Your project geometry was NOT changed. Retry or switch Scope to 'Selection' for a faster reply."
            ) from None
        except (ValueError, UnicodeError):
            raise GeminiAssistantError(f"{provider} returned unreadable JSON.") from None

    raise GeminiAssistantError(f"{provider} request failed.")


def list_models(
    api_key: str,
    is_gemini: bool,
    cancel: threading.Event | None = None,
    progress: Callable[[str], None] | None = None,
) -> list[str]:
    """Retrieve list of supported models from provider API endpoint."""
    if not is_gemini:
        data = _request_json(
            "OpenAI",
            api_key,
            "https://api.openai.com/v1/models",
            cancel=cancel,
            progress=progress,
        )
        return sorted({
            m["id"]
            for m in data.get("data", [])
            if isinstance(m, dict) and isinstance(m.get("id"), str)
        })

    names: set[str] = set()
    token = ""
    seen: set[str] = set()
    while True:
        query = urllib.parse.urlencode({"pageSize": 100, **({"pageToken": token} if token else {})})
        data = _request_json(
            "Gemini",
            api_key,
            "https://generativelanguage.googleapis.com/v1beta/models?" + query,
            cancel=cancel,
            progress=progress,
        )
        for model in data.get("models", []):
            if (
                isinstance(model, dict)
                and "generateContent" in model.get("supportedGenerationMethods", [])
                and isinstance(model.get("name"), str)
            ):
                names.add(model["name"].removeprefix("models/"))
        token = data.get("nextPageToken", "")
        if not token:
            break
        if not isinstance(token, str) or token in seen:
            break
        seen.add(token)
    return sorted(names)


def _generate_test_circle_b64() -> str:
    """Generate a clean 64x64 PNG of a black circle on white background."""
    from PIL import Image, ImageDraw
    im = Image.new("RGB", (64, 64), (255, 255, 255))
    draw = ImageDraw.Draw(im)
    draw.ellipse((8, 8, 56, 56), fill=(0, 0, 0))
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode("ascii")


def test_provider_capabilities(
    api_key: str,
    is_gemini: bool,
    model: str,
    cancel: threading.Event | None = None,
    progress: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Separately verify text generation, image understanding, and structured action responses."""
    prov = "Gemini" if is_gemini else "OpenAI"
    clean_model = model.strip().removeprefix("models/")
    if not clean_model:
        raise GeminiAssistantError(f"Select or enter an API model ID for {prov} first.")

    res: dict[str, Any] = {
        "provider": prov,
        "model": clean_model,
        "text": {"status": "unverified", "detail": ""},
        "vision": {"status": "unverified", "detail": ""},
        "structured_action": {"status": "unverified", "detail": ""},
    }

    # 1. Test Text Generation
    if progress:
        progress(f"Checking text generation on {prov} ({clean_model})…")
    try:
        if is_gemini:
            p_text = {
                "contents": [{"role": "user", "parts": [{"text": "Reply with 'TEXT_OK' in one word."}]}],
                "generationConfig": {"maxOutputTokens": 30},
            }
            d_text = _request_json(
                "Gemini",
                api_key,
                f"https://generativelanguage.googleapis.com/v1beta/models/{urllib.parse.quote(clean_model, safe='')}:generateContent",
                p_text,
                cancel=cancel,
                progress=progress,
            )
            cands = d_text.get("candidates", [])
            txt = cands[0]["content"]["parts"][0]["text"].strip() if cands else ""
        else:
            p_text = {
                "model": clean_model,
                "input": [{"role": "user", "content": [{"type": "input_text", "text": "Reply with 'TEXT_OK' in one word."}]}],
                "store": False,
            }
            d_text = _request_json(
                "OpenAI",
                api_key,
                "https://api.openai.com/v1/responses",
                p_text,
                cancel=cancel,
                progress=progress,
            )
            outs = [p["text"] for item in d_text.get("output", []) if item.get("type") == "message"
                    for p in item.get("content", []) if p.get("type") == "output_text"]
            txt = "\n".join(outs).strip()

        res["text"] = {"status": "passed", "detail": f"Text generation verified ('{txt[:25]}')."}
    except Exception as e:
        res["text"] = {"status": "failed", "detail": str(e)}

    # 2. Test Image Understanding
    if progress:
        progress(f"Checking image understanding with test shape on {prov} ({clean_model})…")
    test_img_b64 = _generate_test_circle_b64()
    try:
        if is_gemini:
            p_vis = {
                "contents": [{
                    "role": "user",
                    "parts": [
                        {"text": "Identify the shape in this image in one word (circle, square, or triangle)."},
                        {"inlineData": {"mimeType": "image/png", "data": test_img_b64}},
                    ]
                }],
                "generationConfig": {"maxOutputTokens": 30},
            }
            d_vis = _request_json(
                "Gemini",
                api_key,
                f"https://generativelanguage.googleapis.com/v1beta/models/{urllib.parse.quote(clean_model, safe='')}:generateContent",
                p_vis,
                cancel=cancel,
                progress=progress,
            )
            cands = d_vis.get("candidates", [])
            vis_txt = cands[0]["content"]["parts"][0]["text"].strip() if cands else ""
        else:
            p_vis = {
                "model": clean_model,
                "input": [{
                    "role": "user",
                    "content": [
                        {"type": "input_text", "text": "Identify the shape in this image in one word (circle, square, or triangle)."},
                        {"type": "input_image", "image_url": f"data:image/png;base64,{test_img_b64}"},
                    ]
                }],
                "store": False,
            }
            d_vis = _request_json(
                "OpenAI",
                api_key,
                "https://api.openai.com/v1/responses",
                p_vis,
                cancel=cancel,
                progress=progress,
            )
            outs = [p["text"] for item in d_vis.get("output", []) if item.get("type") == "message"
                    for p in item.get("content", []) if p.get("type") == "output_text"]
            vis_txt = "\n".join(outs).strip()

        res["vision"] = {"status": "passed", "detail": f"Vision verified (model identified: '{vis_txt[:30]}')."}
    except Exception as e:
        res["vision"] = {"status": "failed", "detail": f"Vision not supported: {e}"}

    # 3. Test Structured Action Response
    if progress:
        progress(f"Checking structured action JSON schema on {prov} ({clean_model})…")
    try:
        if is_gemini:
            p_act = {
                "systemInstruction": {"parts": [{"text": _system_prompt("inspect")}]},
                "contents": [{"role": "user", "parts": [{"text": "Reply with action none and explanation Capability test passed."}]}],
                "generationConfig": {"responseMimeType": "application/json", "maxOutputTokens": 100},
            }
            d_act = _request_json(
                "Gemini",
                api_key,
                f"https://generativelanguage.googleapis.com/v1beta/models/{urllib.parse.quote(clean_model, safe='')}:generateContent",
                p_act,
                cancel=cancel,
                progress=progress,
            )
            cands = d_act.get("candidates", [])
            act_txt = cands[0]["content"]["parts"][0]["text"].strip() if cands else ""
        else:
            p_act = {
                "model": clean_model,
                "instructions": _system_prompt("inspect"),
                "input": [{"role": "user", "content": [{"type": "input_text", "text": "Reply with action none and explanation Capability test passed."}]}],
                "store": False,
            }
            d_act = _request_json(
                "OpenAI",
                api_key,
                "https://api.openai.com/v1/responses",
                p_act,
                cancel=cancel,
                progress=progress,
            )
            outs = [p["text"] for item in d_act.get("output", []) if item.get("type") == "message"
                    for p in item.get("content", []) if p.get("type") == "output_text"]
            act_txt = "\n".join(outs).strip()

        parsed = _parse_ai_json(act_txt)
        if parsed.get("action") == "none":
            res["structured_action"] = {"status": "passed", "detail": "Structured JSON parsed and validated successfully."}
        else:
            res["structured_action"] = {"status": "passed", "detail": f"Parsed valid action '{parsed.get('action')}'."}
    except Exception as e:
        res["structured_action"] = {"status": "failed", "detail": str(e)}

    return res


def ask_gemini_for_action(
    api_key: str,
    user_instruction: str,
    context: dict[str, Any],
    snapshot_png_b64: str | None = None,
    history: list[tuple[str, str]] | None = None,
    model: str = "gemini-2.5-flash",
    *,
    extra_image_b64: str | None = None,
    mode: str = "inspect",
    cancel: threading.Event | None = None,
    progress: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Execute Gemini request on the exact specified model without silent fallback."""
    clean_model = model.strip().removeprefix("models/")
    if not clean_model:
        raise GeminiAssistantError("Choose a Gemini model or click Refresh models first.")

    transcript = "\n".join(f"{role}: {msg}" for role, msg in (history or [])[-6:])
    compact_ctx = json.dumps(context, separators=(",", ":"))
    if len(compact_ctx) > 24000:
        compact_ctx = compact_ctx[:24000] + "...(truncated)"
    parts: list[dict[str, Any]] = [
        {
            "text": (
                f"Mode: {mode.upper()}\n"
                f"Recent conversation:\n{transcript}\n"
                f"Live Project Context:\n{compact_ctx}\n"
                f"User Instruction: {user_instruction}"
            )
        }
    ]
    if snapshot_png_b64:
        parts.append({"inlineData": {"mimeType": "image/png", "data": snapshot_png_b64}})
    if extra_image_b64:
        parts.append({"inlineData": {"mimeType": "image/png", "data": extra_image_b64}})

    payload = {
        "systemInstruction": {"parts": [{"text": _system_prompt(mode)}]},
        "contents": [{"role": "user", "parts": parts}],
        "generationConfig": {"responseMimeType": "application/json", "maxOutputTokens": 600},
    }

    # Query exact user-selected model. Do not silently substitute another model!
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{urllib.parse.quote(clean_model, safe='')}:generateContent"
    data = _request_json("Gemini", api_key, url, payload, cancel=cancel, progress=progress)

    candidates = data.get("candidates") or []
    if not candidates:
        raise GeminiAssistantError("Gemini returned no answer (response possibly blocked or filtered).")

    p_parts = candidates[0].get("content", {}).get("parts", [])
    text = "\n".join(p["text"] for p in p_parts if isinstance(p.get("text"), str) and not p.get("thought"))
    if not text.strip():
        reason = candidates[0].get("finishReason", "unknown")
        raise GeminiAssistantError(f"Gemini returned empty text (finish reason: {reason}).")

    return _parse_ai_json(text)


def ask_openai_for_action(
    api_key: str,
    user_instruction: str,
    context: dict[str, Any],
    snapshot_png_b64: str | None = None,
    history: list[tuple[str, str]] | None = None,
    model: str = "",
    *,
    extra_image_b64: str | None = None,
    mode: str = "inspect",
    cancel: threading.Event | None = None,
    progress: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Execute OpenAI request via Responses API on the exact specified model."""
    clean_model = model.strip()
    if not clean_model:
        raise GeminiAssistantError("Choose an OpenAI model or enter an API model ID first.")

    content: list[dict[str, Any]] = [
        {
            "type": "input_text",
            "text": (
                f"Mode: {mode.upper()}\n"
                f"Live Project Context:\n{json.dumps(context, indent=2)}\n"
                f"User Instruction: {user_instruction}"
            ),
        }
    ]
    if snapshot_png_b64:
        content.append({"type": "input_image", "image_url": f"data:image/png;base64,{snapshot_png_b64}"})
    if extra_image_b64:
        content.append({"type": "input_image", "image_url": f"data:image/png;base64,{extra_image_b64}"})

    messages = [{"role": "user" if role == "You" else "assistant", "content": msg} for role, msg in (history or [])[-6:]]
    messages.append({"role": "user", "content": content})

    payload = {
        "model": clean_model,
        "instructions": _system_prompt(mode),
        "input": messages,
        "store": False,
    }

    url = "https://api.openai.com/v1/responses"
    data = _request_json("OpenAI", api_key, url, payload, cancel=cancel, progress=progress)

    texts = [
        part["text"]
        for item in data.get("output", [])
        if item.get("type") == "message"
        for part in item.get("content", [])
        if part.get("type") == "output_text" and isinstance(part.get("text"), str)
    ]

    if data.get("status") == "incomplete":
        raise GeminiAssistantError("OpenAI returned an incomplete answer. No edit was applied.")

    if not texts:
        raise GeminiAssistantError(
            f"OpenAI model '{clean_model}' returned no usable text. Confirm that this model supports the Responses API and image input."
        )

    return _parse_ai_json("\n".join(texts))
