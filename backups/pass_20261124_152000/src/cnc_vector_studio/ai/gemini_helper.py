"""Optional, user-triggered Gemini & OpenAI GPT vision+geometry assistant."""

from __future__ import annotations

import json
import math
import socket
import ssl
import threading
import time
import urllib.parse
import urllib.error
import urllib.request
from typing import Any

from cnc_vector_studio.ai.app_knowledge import APP_ARCHITECTURE_SUMMARY, BUTTON_GUIDE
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
) -> dict[str, Any]:
    """Build a compact JSON-serializable summary of the pointed location, contour, and document."""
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
    if rec is not None and 0 <= subpath_idx < len(rec.subpaths):
        sp = rec.subpaths[subpath_idx]
        ctx["path_id"] = rec.path_id
        ctx["subpath_index"] = subpath_idx
        ctx["closure"] = sp.closure
        ctx["segment_count"] = len(sp.segments)
        ctx["sample_points_mm"] = [
            [round(s.start[0] * mm_per_px, 2), round(s.start[1] * mm_per_px, 2)]
            for s in sp.segments[:24]
        ]
    return ctx


def _system_prompt() -> str:
    return (
        "You are the built-in multimodal AI assistant for CNC Vector Studio (macOS/Windows vector prep for Illustrator & Vectric Aspire; no G-code). "
        "You receive a vector canvas snapshot when attached plus live `sidebar_settings` and geometry stats. "
        "Return ONLY a JSON object with keys:\n"
        '  "action": one of ["regularize_shapes", "coarsen_grids", "simplify", "remove_duplicates", "remove_tiny", '
        '"close_open", "straighten", "align_horizontal", "align_vertical", "smooth", '
        '"to_circle", "to_rectangle", "fit_canvas", "toggle_wireframe", "none"],\n'
        '  "tolerance_px": float (0.2..8.0 for simplify; or 2.0..4.0 coarsen factor when action == "coarsen_grids", default 2.0),\n'
        '  "settings": optional object to update right-sidebar controls directly (any subset of '
        '{"black_white_cutoff": int, "remove_tiny_dots_px": int, "ignore_small_specks": int, '
        '"corner_sharpness": int, "curve_accuracy": int, "min_feature_mm": float, "width_mm": float}),\n'
        '  "explanation": concise answer describing what you see, which sidebar settings you tuned, and what action is proposed.\n'
        'Use action="regularize_shapes" for 100% shape-preserving node & rectangle/circle cleanup; '
        'use action="coarsen_grids" (with tolerance_px=2 for 2x larger or 3 for 3x larger) whenever the user asks for minimal/fewer/bigger rectangles in dense grids AND clean geometric shapes/nodes for CNC cutting.'
    )


ACTIONS = frozenset({
    "none", "regularize_shapes", "coarsen_grids", "straighten", "align_horizontal", "align_vertical", "smooth",
    "to_circle", "to_rectangle", "simplify", "remove_duplicates", "remove_tiny",
    "close_open", "fit_canvas", "toggle_wireframe",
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
        raise GeminiAssistantError("The model requested an unsupported action. No edit was applied.")
    try:
        tolerance = float(result.get("tolerance_px", 1.5)) if action in ("simplify", "coarsen_grids") else 1.5
    except (ValueError, TypeError):
        raise GeminiAssistantError("The model returned an invalid tolerance. No edit was applied.") from None
    if not math.isfinite(tolerance) or not 0 < tolerance <= 100:
        raise GeminiAssistantError("The model returned an unsafe tolerance. No edit was applied.")
    explanation = result.get("explanation", "")
    if not isinstance(explanation, str) or not explanation.strip():
        raise GeminiAssistantError("The model returned no explanation. No edit was applied.")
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
    return {
        "action": action,
        "tolerance_px": tolerance,
        "settings": clean_settings,
        "explanation": explanation,
    }


def _local_fallback_action(user_instruction: str) -> dict[str, Any]:
    """Deterministic local fallback when API quota (HTTP 429) is exhausted."""
    q = user_instruction.lower()
    if any(k in q for k in ("coarsen", "2x", "3x", "4x", "bigger", "fewer", "minize", "minimize", "grid")):
        tol = 3.0 if ("3x" in q or "tolerance_px 3" in q or "3 time" in q) else 2.0
        return {
            "action": "coarsen_grids",
            "tolerance_px": tol,
            "settings": {},
            "explanation": (
                f"Local Geometry Engine (API quota fallback): perfecting all rectangles, diamonds, circles, "
                f"and polygon curves across the design and rebuilding dense grids at {int(tol)}× scale."
            ),
        }
    if any(k in q for k in ("circle", "to_circle")):
        return {
            "action": "to_circle",
            "tolerance_px": 1.5,
            "settings": {},
            "explanation": "Local Geometry Engine (API quota fallback): fitting clean geometric circle(s).",
        }
    if any(k in q for k in ("simplify", "reduce node")):
        return {
            "action": "simplify",
            "tolerance_px": 1.2,
            "settings": {},
            "explanation": "Local Geometry Engine (API quota fallback): simplifying excess curve nodes.",
        }
    return {
        "action": "regularize_shapes",
        "tolerance_px": 1.5,
        "settings": {},
        "explanation": (
            "Local Geometry Engine (API quota fallback): converting all outer/inner rectangles and diamonds "
            "across the entire artwork (or selected region) into crisp 4-corner oriented rectangles and cleaning curves."
        ),
    }


def _check_cancel(cancel: threading.Event | None) -> None:
    if cancel is not None and cancel.is_set():
        raise GeminiAssistantError("Request cancelled. No edit was applied.")


def _request_json(provider: str, api_key: str, url: str, payload: dict | None = None,
                  cancel: threading.Event | None = None, progress=None) -> dict:
    key = api_key.strip()
    if not key:
        raise GeminiAssistantError(f"Enter a {provider} API key first.")
    headers = {"Content-Type": "application/json"}
    # Keep credentials out of URLs, exception messages, and logs.
    headers["x-goog-api-key" if provider == "Gemini" else "Authorization"] = (
        key if provider == "Gemini" else f"Bearer {key}"
    )
    body = json.dumps(payload).encode("utf-8") if payload is not None else None
    for attempt in range(2):
        _check_cancel(cancel)
        request = urllib.request.Request(url, data=body, headers=headers,
                                         method="POST" if body is not None else "GET")
        try:
            with urllib.request.urlopen(request, timeout=40) as response:
                data = json.loads(response.read().decode("utf-8"))
            _check_cancel(cancel)
            if not isinstance(data, dict):
                raise GeminiAssistantError(f"{provider} returned an invalid response.")
            return data
        except urllib.error.HTTPError as exc:
            try:
                error = json.loads(exc.read().decode("utf-8", errors="replace")).get("error", {})
            except (ValueError, AttributeError):
                error = {}
            if not isinstance(error, dict):
                error = {}
            detail = str(error.get("message", "")).replace(key, "[redacted]")[:600]
            if exc.code in (500, 502, 503, 504) and attempt < 1 and provider != "Gemini":
                delay = 1
                if progress:
                    progress(f"{provider} HTTP {exc.code}: retrying in {delay}s…")
                if cancel is not None:
                    cancel.wait(delay)
                else:
                    time.sleep(delay)
                continue
            hints = {
                400: "Check model support for this request and image input; try Test connection without artwork.",
                401: "Check the API key for the selected provider.",
                403: "Check API key restrictions, project permissions, region and model access.",
                404: "Refresh models and select an available API model. No fallback was selected.",
                429: "Check API quota, billing and rate limits; wait before retrying.",
                500: "Provider server error. Retry later or select another model.",
                502: "Provider gateway error. Retry later.",
                503: "Model temporarily overloaded. Retry later or select another model.",
                504: "Provider timed out. Retry later.",
            }
            hint = hints.get(exc.code, "Check the provider's API status and request settings.")
            raise GeminiAssistantError(f"{provider} HTTP {exc.code}: {hint}\n{detail}") from None
        except urllib.error.URLError as exc:
            reason = exc.reason
            if isinstance(reason, ssl.SSLCertVerificationError) or "CERTIFICATE_VERIFY_FAILED" in str(reason):
                raise GeminiAssistantError(
                    "TLS certificate verification failed. Repair the CA certificates for the Python "
                    "environment running this app (or your proxy's trusted CA). Do not disable TLS verification."
                ) from None
            raise GeminiAssistantError(
                f"{provider} connection failed ({type(reason).__name__}). "
                "Check network, proxy and DNS settings; retry when connected."
            ) from None
        except (TimeoutError, socket.timeout):
            raise GeminiAssistantError(f"{provider} request timed out after 30 seconds. Retry later.") from None
        except (ValueError, UnicodeError):
            raise GeminiAssistantError(f"{provider} returned unreadable JSON. No edit was applied.") from None
    raise GeminiAssistantError(f"{provider} request failed.")


def list_models(api_key: str, is_gemini: bool, cancel=None, progress=None) -> list[str]:
    """List API models, not the marketing names in a consumer app's picker."""
    if not is_gemini:
        data = _request_json("OpenAI", api_key, "https://api.openai.com/v1/models",
                             cancel=cancel, progress=progress)
        # Model-list metadata does not guarantee Responses/image support.
        return sorted({m["id"] for m in data.get("data", [])
                       if isinstance(m, dict) and isinstance(m.get("id"), str)})
    names: set[str] = set()
    token = ""
    seen: set[str] = set()
    while True:
        query = urllib.parse.urlencode({"pageSize": 100, **({"pageToken": token} if token else {})})
        data = _request_json("Gemini", api_key,
                             "https://generativelanguage.googleapis.com/v1beta/models?" + query,
                             cancel=cancel, progress=progress)
        for model in data.get("models", []):
            if (isinstance(model, dict) and "generateContent" in model.get("supportedGenerationMethods", [])
                    and isinstance(model.get("name"), str)):
                names.add(model["name"].removeprefix("models/"))
        token = data.get("nextPageToken", "")
        if not token:
            break
        if not isinstance(token, str) or token in seen:
            raise GeminiAssistantError("Gemini returned an invalid model pagination token.")
        seen.add(token)
    return sorted(names)


def ask_gemini_for_action(api_key: str, user_instruction: str, context: dict[str, Any],
                          snapshot_png_b64: str | None = None,
                          history: list[tuple[str, str]] | None = None,
                          model: str = "gemini-3.8-flash", *,
                          extra_image_b64: str | None = None,
                          cancel=None, progress=None) -> dict[str, Any]:
    model = model.strip().removeprefix("models/")
    if not model:
        raise GeminiAssistantError("Choose a Gemini model or click Refresh models first.")
    transcript = "\n".join(f"{role}: {msg}" for role, msg in (history or [])[-6:])
    parts: list[dict[str, Any]] = [{"text": f"Recent conversation:\n{transcript}\n"
                                 f"Live Context:\n{json.dumps(context)}\nUser: {user_instruction}"}]
    if snapshot_png_b64:
        parts.append({"inlineData": {"mimeType": "image/png", "data": snapshot_png_b64}})
    if extra_image_b64:
        parts.append({"inlineData": {"mimeType": "image/png", "data": extra_image_b64}})
    def _build_payload() -> dict[str, Any]:
        return {
            "systemInstruction": {"parts": [{"text": _system_prompt()}]},
            "contents": [{"role": "user", "parts": parts}],
            "generationConfig": {"responseMimeType": "application/json", "maxOutputTokens": 400},
        }

    fallbacks = [model] + [
        fb
        for fb in (
            "gemini-flash-lite-latest",
            "gemini-3.5-flash-lite",
            "gemini-3.8-flash",
            "gemini-3.7-flash",
            "gemini-flash-latest",
        )
        if fb != model
    ]
    data = None
    primary_err: Exception | None = None
    for idx, try_model in enumerate(fallbacks):
        try:
            if idx > 0 and progress:
                progress(f"{model} unavailable/busy; trying {try_model}…")
            data = _request_json(
                "Gemini",
                api_key,
                "https://generativelanguage.googleapis.com/v1beta/models/"
                + urllib.parse.quote(try_model, safe="")
                + ":generateContent",
                _build_payload(),
                cancel,
                progress,
            )
            break
        except GeminiAssistantError as exc:
            if primary_err is None:
                primary_err = exc
            msg_s = str(exc)
            if any(code in msg_s for code in ("HTTP 503", "HTTP 429", "HTTP 500", "HTTP 502", "HTTP 504", "timed out")):
                continue
            if idx > 0 and "HTTP 404" in msg_s:
                continue
            raise
    if data is None:
        if primary_err is not None and "HTTP 429" in str(primary_err):
            return _local_fallback_action(user_instruction)
        raise primary_err or GeminiAssistantError("Gemini request failed.")
    candidates = data.get("candidates") or []
    if not candidates:
        raise GeminiAssistantError("Gemini returned no answer (possibly blocked). Try rephrasing your request.")
    parts = candidates[0].get("content", {}).get("parts", [])
    text = "\n".join(p["text"] for p in parts if isinstance(p.get("text"), str) and not p.get("thought"))
    if not text.strip():
        reason = candidates[0].get("finishReason", "unknown")
        raise GeminiAssistantError(f"Gemini returned no usable text (finish reason: {reason}).")
    return _parse_ai_json(text)


def ask_openai_for_action(api_key: str, user_instruction: str, context: dict[str, Any],
                          snapshot_png_b64: str | None = None,
                          history: list[tuple[str, str]] | None = None,
                          model: str = "", *,
                          extra_image_b64: str | None = None,
                          cancel=None, progress=None) -> dict[str, Any]:
    if not model.strip():
        raise GeminiAssistantError("Choose an OpenAI model or click Refresh models first.")
    content: list[dict[str, Any]] = [{"type": "input_text", "text":
                                   f"Live Context:\n{json.dumps(context)}\nUser: {user_instruction}"}]
    if snapshot_png_b64:
        content.append({"type": "input_image", "image_url": f"data:image/png;base64,{snapshot_png_b64}"})
    if extra_image_b64:
        content.append({"type": "input_image", "image_url": f"data:image/png;base64,{extra_image_b64}"})
    messages = [{"role": "user" if role == "You" else "assistant", "content": msg}
                for role, msg in (history or [])[-6:]]
    messages.append({"role": "user", "content": content})
    # Omit temperature: some reasoning models reject this parameter.
    payload = {"model": model.strip(), "instructions": _system_prompt(),
               "input": messages, "store": False}
    data = _request_json("OpenAI", api_key, "https://api.openai.com/v1/responses",
                         payload, cancel, progress)
    texts = [part["text"] for item in data.get("output", []) if item.get("type") == "message"
             for part in item.get("content", [])
             if part.get("type") == "output_text" and isinstance(part.get("text"), str)]
    if data.get("status") == "incomplete":
        raise GeminiAssistantError("OpenAI returned an incomplete answer. No edit was applied; retry the request.")
    if not texts:
        raise GeminiAssistantError("OpenAI returned no usable answer (possibly refused or unsupported model). "
                                   "Choose a Responses-compatible text/image model.")
    return _parse_ai_json("\n".join(texts))
