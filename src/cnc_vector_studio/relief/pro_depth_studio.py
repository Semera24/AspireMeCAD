"""Pro Depth Map Studio for CNC Vector Studio.

Provides a production-grade 16-bit depth-map generation, real-time parametric
shaping, slope limiting, live 3-panel preview (`Original Photo | 16-bit Depth
Map | 3D Clay Relief`), and Aspire/Carveco-ready 16-bit PNG + JSON export.

Supports two depth-estimation backends:
  1. ``offline_poisson`` (default, 100% self-contained): multi-scale LAB
     luminance + CLAHE + surface-normal estimation + 2D DCT Poisson surface
     integration + bilateral macro volume + varnish/grain suppression.
  2. ``depth_anything_v2_onnx`` (optional, opt-in local ONNX via onnxruntime):
     treats AI monocular depth strictly as an editable visual-depth starting
     point, fused with high-frequency surface detail and clamped by physical
     relief depth and wood-safe draft angles.
"""

from __future__ import annotations

import json
import math
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import cv2
import numpy as np
from PIL import Image


DEFAULT_ONNX_MODEL_NAME = "depth_anything_v2_vits.onnx"
DEFAULT_ONNX_MODEL_URL = (
    "https://huggingface.co/onnx-community/depth-anything-v2-small/resolve/main/onnx/model.onnx"
)


@dataclass
class ProDepthParams:
    face: str = "front"
    backend: str = "offline_poisson"  # "offline_poisson" | "depth_anything_v2_onnx"
    relief_depth_mm: float = 4.0      # Physical carving relief depth (mm)
    overall_form: float = 0.55        # Macro volume / bas-relief form weight (0..1)
    fine_detail: float = 0.45         # High-frequency chiseled detail weight (0..1)
    midtones: float = 1.00            # Midtone gamma curve (0.35..2.50, 1.0 = neutral)
    smoothing: float = 0.25           # Edge-preserving wood-safe denoise (0..1)
    black_level: float = 0.03         # Floor clip (0..0.45)
    white_level: float = 0.97         # Peak clip (0.55..1.00)
    invert: bool = False              # Invert height polarity
    max_slope_deg: float = 72.0       # Wood-safe draft angle / steep-wall limiter (40..88 deg)
    onnx_model_path: str = ""         # Optional user-selected/downloaded local ONNX model path

    def clamped(self) -> "ProDepthParams":
        bl = max(0.0, min(0.45, float(self.black_level)))
        wl = max(bl + 0.08, min(1.0, float(self.white_level)))
        return ProDepthParams(
            face="back" if str(self.face).lower() == "back" else "front",
            backend=(
                "depth_anything_v2_onnx"
                if str(self.backend).lower() in ("depth_anything_v2_onnx", "onnx", "ai")
                else "offline_poisson"
            ),
            relief_depth_mm=max(0.5, min(18.0, float(self.relief_depth_mm))),
            overall_form=max(0.0, min(1.0, float(self.overall_form))),
            fine_detail=max(0.0, min(1.0, float(self.fine_detail))),
            midtones=max(0.35, min(2.50, float(self.midtones))),
            smoothing=max(0.0, min(1.0, float(self.smoothing))),
            black_level=bl,
            white_level=wl,
            invert=bool(self.invert),
            max_slope_deg=max(40.0, min(88.0, float(self.max_slope_deg))),
            onnx_model_path=str(self.onnx_model_path or ""),
        )


def get_default_onnx_cache_path() -> Path:
    cache_dir = Path.home() / ".cnc_vector_studio" / "models"
    cache_dir.mkdir(parents=True, exist_ok=True)
    return cache_dir / DEFAULT_ONNX_MODEL_NAME


def check_onnx_backend_status(model_path: str | Path | None = None) -> dict[str, Any]:
    """Check whether onnxruntime and a local Depth Anything V2 ONNX file are available (no download)."""
    try:
        import onnxruntime as ort  # noqa: F401
        ort_ok = True
        providers = list(ort.get_available_providers())
    except Exception:
        ort_ok = False
        providers = []

    p = Path(model_path) if model_path else get_default_onnx_cache_path()
    model_exists = p.exists() and p.is_file() and p.stat().st_size > 1_000_000
    return {
        "onnxruntime_available": ort_ok,
        "providers": providers,
        "model_path": str(p),
        "model_ready": bool(ort_ok and model_exists),
        "model_size_mb": round(p.stat().st_size / (1024 * 1024), 1) if model_exists else 0.0,
    }


def download_depth_anything_v2_onnx_opt_in(
    dest_path: str | Path | None = None,
    url: str = DEFAULT_ONNX_MODEL_URL,
    timeout_sec: int = 120,
) -> Path:
    """Explicit opt-in download of Depth Anything V2 Small ONNX model to local cache."""
    import urllib.request

    out_p = Path(dest_path) if dest_path else get_default_onnx_cache_path()
    out_p.parent.mkdir(parents=True, exist_ok=True)
    tmp_p = out_p.with_suffix(".onnx.part")
    req = urllib.request.Request(url, headers={"User-Agent": "CNCVectorStudio/1.0"})
    with urllib.request.urlopen(req, timeout=timeout_sec) as resp, open(tmp_p, "wb") as f:
        while True:
            chunk = resp.read(1024 * 256)
            if not chunk:
                break
            f.write(chunk)
    tmp_p.replace(out_p)
    return out_p


def _poisson_dct_integrate(gx: np.ndarray, gy: np.ndarray) -> np.ndarray:
    """Solve 2D Neumann Poisson equation div(grad z) = div(gx, gy) via exact 2D DCT (pure OpenCV/NumPy).

    Preserves sharp chiseled ridges and local structural borders without Fourier wrap-around haloing.
    """
    h, w = gx.shape
    # Pad to even dimensions for cv2.dct
    ph = h + (h % 2)
    pw = w + (w % 2)
    gx_p = np.zeros((ph, pw), dtype=np.float32)
    gy_p = np.zeros((ph, pw), dtype=np.float32)
    gx_p[:h, :w] = gx
    gy_p[:h, :w] = gy

    # Backward divergence of (gx, gy)
    div = np.zeros((ph, pw), dtype=np.float32)
    div[:, 0] = gx_p[:, 0]
    div[:, 1:] = gx_p[:, 1:] - gx_p[:, :-1]
    div[0, :] += gy_p[0, :]
    div[1:, :] += gy_p[1:, :] - gy_p[:-1, :]

    dct_div = cv2.dct(div)
    yy, xx = np.meshgrid(
        np.arange(ph, dtype=np.float32),
        np.arange(pw, dtype=np.float32),
        indexing="ij",
    )
    denom = (2.0 * np.cos(math.pi * xx / pw) - 2.0) + (2.0 * np.cos(math.pi * yy / ph) - 2.0)
    denom[0, 0] = 1.0
    dct_z = dct_div / denom
    dct_z[0, 0] = 0.0
    z = cv2.idct(dct_z)[:h, :w]
    return z.astype(np.float32)


def _compute_foreground_mask(rgb: np.ndarray) -> np.ndarray:
    """Detect subject foreground mask using corner-sampled LAB chromaticity + RGB distance."""
    h, w = rgb.shape[:2]
    c_sz = max(4, min(16, h // 12, w // 12))
    corners_rgb = np.concatenate([
        rgb[:c_sz, :c_sz].reshape(-1, 3),
        rgb[:c_sz, -c_sz:].reshape(-1, 3),
        rgb[-c_sz:, :c_sz].reshape(-1, 3),
        rgb[-c_sz:, -c_sz:].reshape(-1, 3),
    ], axis=0).astype(np.float32)
    bg_rgb = np.mean(corners_rgb, axis=0)
    lab = cv2.cvtColor(rgb, cv2.COLOR_RGB2LAB).astype(np.float32)
    corners_lab = np.concatenate([
        lab[:c_sz, :c_sz].reshape(-1, 3),
        lab[:c_sz, -c_sz:].reshape(-1, 3),
        lab[-c_sz:, :c_sz].reshape(-1, 3),
        lab[-c_sz:, -c_sz:].reshape(-1, 3),
    ], axis=0)
    bg_lab = np.mean(corners_lab, axis=0)

    d_rgb = np.linalg.norm(rgb.astype(np.float32) - bg_rgb[None, None, :], axis=2)
    d_ab = np.linalg.norm(lab[:, :, 1:] - bg_lab[None, None, 1:], axis=2)
    fg = ~((d_rgb < 45.0) & (d_ab < 12.5))
    if int(np.count_nonzero(fg)) < max(64, int(0.05 * h * w)):
        fg = np.ones((h, w), dtype=bool)
    return fg


def _estimate_ai_depth_onnx(rgb: np.ndarray, model_path: str | Path) -> np.ndarray | None:
    """Run optional local Depth Anything V2 ONNX model; returns float32 [0..1] depth or None."""
    try:
        import onnxruntime as ort
    except Exception:
        return None
    p = Path(model_path)
    if not p.exists():
        return None
    h, w = rgb.shape[:2]
    sess = ort.InferenceSession(str(p), providers=["CPUExecutionProvider"])
    inp = sess.get_inputs()[0]
    in_size = 518
    im_rs = cv2.resize(rgb, (in_size, in_size), interpolation=cv2.INTER_AREA).astype(np.float32) / 255.0
    mean = np.array([0.485, 0.456, 0.406], dtype=np.float32)
    std = np.array([0.229, 0.224, 0.225], dtype=np.float32)
    im_norm = (im_rs - mean) / std
    tensor = np.transpose(im_norm, (2, 0, 1))[None, :, :, :].astype(np.float32)
    out = sess.run(None, {inp.name: tensor})[0]
    depth = np.squeeze(out).astype(np.float32)
    depth_rs = cv2.resize(depth, (w, h), interpolation=cv2.INTER_CUBIC)
    lo, hi = float(np.percentile(depth_rs, 1.5)), float(np.percentile(depth_rs, 98.5))
    return np.clip((depth_rs - lo) / max(1e-5, hi - lo), 0.0, 1.0).astype(np.float32)


def compute_base_depth_components(
    rgb: np.ndarray,
    backend: str = "offline_poisson",
    onnx_model_path: str = "",
) -> dict[str, Any]:
    """Compute reusable macro-form, Poisson-integrated detail, and foreground mask from an RGB photo.

    Caching these base components makes all real-time slider edits (< 40 ms) instantaneous.
    """
    h, w = rgb.shape[:2]
    fg_mask = _compute_foreground_mask(rgb)
    lab = cv2.cvtColor(rgb, cv2.COLOR_RGB2LAB).astype(np.float32)
    L_u8 = np.clip(lab[:, :, 0], 0, 255).astype(np.uint8)
    fg_med = int(round(float(np.median(L_u8[fg_mask]))))
    L_fill = np.where(fg_mask, L_u8, fg_med).astype(np.uint8)

    # Suppress specular varnish glare spikes on bright hotspots
    hi_p = float(np.percentile(L_fill[fg_mask], 97.5))
    L_glare = np.minimum(L_fill.astype(np.float32), hi_p + 0.25 * np.maximum(0.0, L_fill.astype(np.float32) - hi_p))
    L_glare_u8 = np.clip(L_glare, 0, 255).astype(np.uint8)

    # Foreground-aware CLAHE for consistent local contrast
    clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
    L_clahe = clahe.apply(L_glare_u8).astype(np.float32) / 255.0
    L_raw = L_glare_u8.astype(np.float32) / 255.0
    L_clean = (0.55 * L_raw + 0.45 * L_clahe).astype(np.float32)

    # Multi-scale edge-preserving bilateral decomposition
    k_lg = max(15, int(min(h, w) * 0.08) | 1)
    k_md = max(7, int(min(h, w) * 0.03) | 1)
    L_broad = cv2.bilateralFilter(L_clean, d=9, sigmaColor=0.18, sigmaSpace=float(k_lg))
    L_mid = cv2.bilateralFilter(L_clean, d=7, sigmaColor=0.10, sigmaSpace=float(k_md))

    # Distance-transform convex dome prior inside foreground silhouette
    dist = cv2.distanceTransform(fg_mask.astype(np.uint8), cv2.DIST_L2, 5).astype(np.float32)
    if float(dist.max()) > 1e-3:
        dome = np.power(np.clip(dist / float(dist.max()), 0.0, 1.0), 0.55)
    else:
        dome = np.ones((h, w), dtype=np.float32) * 0.5

    # Surface normal gradients -> 2D DCT Poisson integration (recovers crisp chiseled relief ridges)
    gx = cv2.Sobel(L_mid, cv2.CV_32F, 1, 0, ksize=3) * 0.25
    gy = cv2.Sobel(L_mid, cv2.CV_32F, 0, 1, ksize=3) * 0.25
    # Suppress background gradients so Poisson surface stays flat outside wood
    gx = np.where(fg_mask, gx, 0.0)
    gy = np.where(fg_mask, gy, 0.0)
    z_poisson = _poisson_dct_integrate(gx, gy)
    if np.any(fg_mask):
        p_lo, p_hi = float(np.percentile(z_poisson[fg_mask], 2.0)), float(np.percentile(z_poisson[fg_mask], 98.0))
        z_poisson_n = np.clip((z_poisson - p_lo) / max(1e-5, p_hi - p_lo), 0.0, 1.0)
    else:
        z_poisson_n = np.zeros((h, w), dtype=np.float32)

    # Fine high-frequency chiseled detail layer (zero-mean)
    detail_hp = (L_mid - L_broad).astype(np.float32)
    micro_hp = (L_clean - L_mid).astype(np.float32)
    detail_combined = (0.72 * detail_hp + 0.28 * micro_hp).astype(np.float32)

    # Optional local Depth Anything V2 ONNX macro-depth prior
    used_backend = "offline_poisson"
    ai_depth = None
    if backend == "depth_anything_v2_onnx":
        mpath = onnx_model_path or str(get_default_onnx_cache_path())
        ai_depth = _estimate_ai_depth_onnx(rgb, mpath)
        if ai_depth is None:
            status = check_onnx_backend_status(mpath)
            raise RuntimeError(
                "AI Depth Anything V2 ONNX was selected, but could not run "
                f"(onnxruntime_available={status.get('onnxruntime_available')}, "
                f"model_ready={status.get('model_ready')}, model_path={status.get('model_path')}). "
                "Refusing to silently fall back to offline_poisson."
            )
        used_backend = "depth_anything_v2_onnx"

    if ai_depth is not None:
        # Blend AI visual depth (macro structure) with convex dome & Poisson continuity
        macro_form = (0.68 * ai_depth + 0.20 * L_broad + 0.12 * dome).astype(np.float32)
    else:
        # Self-contained offline sculptural form: broad shading + Poisson relief + convex dome
        macro_form = (0.44 * L_broad + 0.34 * z_poisson_n + 0.22 * dome).astype(np.float32)

    if np.any(fg_mask):
        m_lo, m_hi = float(np.percentile(macro_form[fg_mask], 1.5)), float(np.percentile(macro_form[fg_mask], 98.5))
        macro_form = np.clip((macro_form - m_lo) / max(1e-5, m_hi - m_lo), 0.0, 1.0)

    return {
        "macro_form": macro_form.astype(np.float32),
        "detail_layer": detail_combined.astype(np.float32),
        "fg_mask": fg_mask,
        "used_backend": used_backend,
        "width_px": w,
        "height_px": h,
    }


def _apply_slope_limiter_mm(
    z_mm: np.ndarray,
    pixel_mm: float,
    max_slope_deg: float,
    fg_mask: np.ndarray,
    iterations: int = 8,
) -> np.ndarray:
    """Wood-safe draft-angle / steep-wall limiter in physical mm.

    Iteratively relaxes adjacent pixel height jumps that exceed ``tan(max_slope_deg) * pixel_mm``
    so tapered ball-nose bits carve cleanly without wall tear-out or vertical spikes.
    """
    if max_slope_deg >= 87.5 or pixel_mm <= 1e-4:
        return z_mm
    max_dz = float(math.tan(math.radians(max_slope_deg)) * pixel_mm)
    out = z_mm.copy().astype(np.float32)
    for _ in range(iterations):
        # 4-neighbor height relaxation wherever |dz| > max_dz
        for shift_y, shift_x in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            nb = np.roll(out, shift=(shift_y, shift_x), axis=(0, 1))
            diff = out - nb
            excess = np.maximum(0.0, np.abs(diff) - max_dz)
            step = 0.22 * np.sign(diff) * excess
            out = np.where(fg_mask, out - step, out)
    return out


def shape_depth_map_realtime(
    base_comp: dict[str, Any],
    params: ProDepthParams,
    part_width_mm: float,
    part_height_mm: float,
) -> dict[str, Any]:
    """Apply all real-time sliders to cached base components -> 16-bit depth map & physical Z (mm)."""
    p = params.clamped()
    macro = base_comp["macro_form"]
    detail = base_comp["detail_layer"]
    fg_mask = base_comp["fg_mask"]
    h, w = macro.shape

    # 1. Combine Overall Form (macro) + Fine Detail (micro)
    form_w = 0.35 + 0.65 * p.overall_form
    det_w = 1.15 * p.fine_detail
    raw = (form_w * macro + det_w * detail).astype(np.float32)

    # Normalize inside foreground to [0..1]
    if np.any(fg_mask):
        lo, hi = float(np.percentile(raw[fg_mask], 1.0)), float(np.percentile(raw[fg_mask], 99.0))
        norm = np.clip((raw - lo) / max(1e-5, hi - lo), 0.0, 1.0)
    else:
        norm = np.clip(raw, 0.0, 1.0)

    # 2. Black / White Levels clip
    norm = np.clip((norm - p.black_level) / max(1e-4, p.white_level - p.black_level), 0.0, 1.0)

    # 3. Midtone gamma curve (higher midtones boosts mid-height volume)
    gamma = 1.0 / max(0.35, p.midtones)
    norm = np.power(np.clip(norm, 0.0, 1.0), gamma).astype(np.float32)

    # 4. Invert if requested
    if p.invert:
        norm = 1.0 - norm

    # 5. Wood-safe edge-preserving smoothing
    if p.smoothing > 0.01:
        sig_s = 1.0 + p.smoothing * 7.0
        sig_c = 0.04 + p.smoothing * 0.14
        norm = cv2.bilateralFilter(norm, d=7, sigmaColor=float(sig_c), sigmaSpace=float(sig_s))
        if p.smoothing > 0.45:
            k_g = int(round(3 + (p.smoothing - 0.45) * 6)) | 1
            norm = (0.65 * norm + 0.35 * cv2.GaussianBlur(norm, (k_g, k_g), 0)).astype(np.float32)

    # Keep background cleanly at 0 floor
    norm = np.where(fg_mask, norm, 0.0).astype(np.float32)

    # 6. Physical Z scaling + wood-safe slope limiting
    pixel_mm = 0.5 * (float(part_width_mm) / max(1, w) + float(part_height_mm) / max(1, h))
    z_mm = norm * p.relief_depth_mm
    z_mm = _apply_slope_limiter_mm(z_mm, pixel_mm, p.max_slope_deg, fg_mask, iterations=6)
    z_mm = np.clip(z_mm, 0.0, p.relief_depth_mm)
    norm_final = np.clip(z_mm / max(1e-4, p.relief_depth_mm), 0.0, 1.0).astype(np.float32)
    depth_u16 = np.clip(np.round(norm_final * 65535.0), 0, 65535).astype(np.uint16)

    # Compute max remaining slope angle for diagnostics
    gx_m = cv2.Sobel(z_mm, cv2.CV_32F, 1, 0, ksize=3) / max(1e-4, 8.0 * pixel_mm)
    gy_m = cv2.Sobel(z_mm, cv2.CV_32F, 0, 1, ksize=3) / max(1e-4, 8.0 * pixel_mm)
    grad_mag = np.hypot(gx_m, gy_m)
    max_slope_actual = float(math.degrees(math.atan(float(np.percentile(grad_mag[fg_mask], 99.5))))) if np.any(fg_mask) else 0.0

    return {
        "depth_norm": norm_final,
        "depth_u16": depth_u16,
        "z_mm": z_mm,
        "pixel_mm": round(pixel_mm, 4),
        "max_slope_actual_deg": round(max_slope_actual, 1),
        "used_backend": base_comp["used_backend"],
        "params": asdict(p),
    }


def render_pro_depth_triptych_png(
    orig_rgb: np.ndarray,
    depth_u16: np.ndarray,
    clay_rgb: np.ndarray,
    params: ProDepthParams,
    before_min_web_mm: float,
    after_min_web_mm: float,
    used_backend: str,
    width: int = 1140,
    height: int = 620,
    hole_count: int = 0,
) -> bytes:
    """Render live 3-panel Pro Depth Map Studio view:
    [ORIGINAL PHOTO (Ref)] | [16-BIT DEPTH MAP (0..65535)] | [3D CLAY RELIEF (Live)]
    """
    canvas = np.full((height, width, 3), 241, dtype=np.uint8)
    face_lbl = params.face.upper()
    opp_lbl = "BACK" if face_lbl == "FRONT" else "FRONT"
    engine_lbl = "AI Depth Anything V2 (Editable Prior)" if used_backend == "depth_anything_v2_onnx" else "Offline Poisson + Shading"

    # Header bar
    cv2.rectangle(canvas, (0, 0), (width, 56), (15, 23, 42), -1)
    title = f"PRO DEPTH MAP STUDIO  |  {face_lbl} FACE  |  Depth: {params.relief_depth_mm:.2f} mm  |  Engine: {engine_lbl}"
    cv2.putText(canvas, title, (16, 24), cv2.FONT_HERSHEY_SIMPLEX, 0.48, (255, 255, 255), 1, cv2.LINE_AA)
    web_color = (134, 239, 172) if after_min_web_mm >= 4.0 else (252, 165, 165)
    holes_phrase = f"{hole_count} through-hole{'s' if hole_count != 1 else ''}" if hole_count > 0 else "outer contour"
    sub = (
        f"Remaining Wood Min Web: {before_min_web_mm:.2f} -> {after_min_web_mm:.2f} mm  |  "
        f"{opp_lbl} face & {holes_phrase} preserved  |  Click Apply to commit or Cancel to discard"
    )
    cv2.putText(canvas, sub, (16, 46), cv2.FONT_HERSHEY_SIMPLEX, 0.39, web_color, 1, cv2.LINE_AA)

    # 3 equal panels
    pad = 12
    top_y = 66
    bot_y = height - 42
    panel_h = max(180, bot_y - top_y)
    panel_w = max(180, (width - pad * 4) // 3)

    # Convert 16-bit depth map to visual 8-bit grayscale RGB for display
    depth_vis = cv2.cvtColor((depth_u16 >> 8).astype(np.uint8), cv2.COLOR_GRAY2BGR)
    orig_bgr = cv2.cvtColor(orig_rgb, cv2.COLOR_RGB2BGR)
    clay_bgr = cv2.cvtColor(clay_rgb, cv2.COLOR_RGB2BGR)

    panels = [
        ("1. ORIGINAL PHOTO (Reference Only)", orig_bgr, (226, 232, 240)),
        (f"2. 16-BIT DEPTH MAP (0..{params.relief_depth_mm:.1f} mm)", depth_vis, (30, 41, 59)),
        (f"3. LIVE 3D CLAY RELIEF ({face_lbl})", clay_bgr, (20, 26, 36)),
    ]
    for i, (lbl, img_bgr, bg_col) in enumerate(panels):
        x0 = pad + i * (panel_w + pad)
        cv2.rectangle(canvas, (x0, top_y), (x0 + panel_w, top_y + panel_h), bg_col, -1)
        cv2.rectangle(canvas, (x0, top_y), (x0 + panel_w, top_y + panel_h), (148, 163, 184), 1)
        hdr_txt_col = (248, 250, 252) if i > 0 else (15, 23, 42)
        cv2.putText(canvas, lbl, (x0 + 8, top_y + 18), cv2.FONT_HERSHEY_SIMPLEX, 0.38, hdr_txt_col, 1, cv2.LINE_AA)

        ix0, iy0 = x0 + 6, top_y + 26
        iw, ih = max(20, panel_w - 12), max(20, panel_h - 34)
        sh, sw = img_bgr.shape[:2]
        sc = min(iw / max(1, sw), ih / max(1, sh))
        rw, rh = max(16, int(round(sw * sc))), max(16, int(round(sh * sc)))
        rx, ry = ix0 + (iw - rw) // 2, iy0 + (ih - rh) // 2
        rs = cv2.resize(img_bgr, (rw, rh), interpolation=cv2.INTER_AREA)
        canvas[ry:ry + rh, rx:rx + rw] = rs

    # Footer bar with exact parameter summary
    foot = (
        f"Form: {params.overall_form:.2f} | Detail: {params.fine_detail:.2f} | Midtones: {params.midtones:.2f} | "
        f"Smooth: {params.smoothing:.2f} | Levels: {params.black_level:.2f}..{params.white_level:.2f} | "
        f"Max Slope: {params.max_slope_deg:.0f} deg | Invert: {'ON' if params.invert else 'OFF'}"
    )
    cv2.putText(canvas, foot, (16, height - 15), cv2.FONT_HERSHEY_SIMPLEX, 0.39, (30, 41, 59), 1, cv2.LINE_AA)
    ok, enc = cv2.imencode(".png", canvas)
    return bytes(enc.tobytes()) if ok else b""


def save_genuine_16bit_heightmap(
    depth_u16: np.ndarray,
    out_png_path: str | Path,
    width_mm: float,
    height_mm: float,
    z_min_mm: float,
    z_max_mm: float,
    face: str,
    flip_axis: str,
    open_through_holes: int,
    params: ProDepthParams,
    used_backend: str,
) -> dict[str, Any]:
    """Save a genuine 16-bit single-channel grayscale PNG (0..65535) + companion JSON metadata."""
    out_p = Path(out_png_path)
    out_p.parent.mkdir(parents=True, exist_ok=True)
    # Write genuine 16-bit single-channel PNG via OpenCV (preserves exact uint16 values)
    arr16 = np.ascontiguousarray(depth_u16, dtype=np.uint16)
    ok, enc_buf = cv2.imencode(".png", arr16)
    if not ok:
        raise RuntimeError(f"Failed to encode 16-bit PNG: {out_p}")
    out_p.write_bytes(enc_buf.tobytes())

    meta = {
        "format": "16-bit grayscale PNG (0..65535)",
        "bit_depth": 16,
        "png_path": str(out_p),
        "width_px": int(arr16.shape[1]),
        "height_px": int(arr16.shape[0]),
        "width_mm": round(float(width_mm), 3),
        "height_mm": round(float(height_mm), 3),
        "z_min_mm": round(float(z_min_mm), 3),
        "z_max_mm": round(float(z_max_mm), 3),
        "z_range_mm": round(float(z_max_mm - z_min_mm), 3),
        "face": face,
        "flip_axis": flip_axis,
        "open_through_holes": int(open_through_holes),
        "engine_used": used_backend,
        "aspire_import_note": (
            f"In Vectric Aspire / Carveco: Create job {width_mm:.2f} x {height_mm:.2f} mm, "
            f"import {out_p.name} as 16-bit Bitmap Component, and set Component Shape Height to {z_max_mm - z_min_mm:.2f} mm."
        ),
        "params": asdict(params.clamped()),
    }
    meta_p = out_p.with_suffix(".json")
    meta_p.write_text(json.dumps(meta, indent=2), encoding="utf-8")
    meta["metadata_path"] = str(meta_p)
    return meta


def verify_reimported_16bit_png(png_path: str | Path, json_path: str | Path | None = None) -> dict[str, Any]:
    """Reopen an exported 16-bit PNG + companion JSON from disk and verify bit depth, range, and dimensions."""
    p = Path(png_path)
    raw = cv2.imread(str(p), cv2.IMREAD_UNCHANGED)
    if raw is None:
        raise FileNotFoundError(f"Could not reopen 16-bit PNG: {p}")
    is_16bit = (raw.dtype == np.uint16 and raw.ndim == 2)
    meta_p = Path(json_path) if json_path else p.with_suffix(".json")
    meta = json.loads(meta_p.read_text(encoding="utf-8")) if meta_p.exists() else {}
    unique_levels = int(len(np.unique(raw)))
    return {
        "png_path": str(p),
        "is_genuine_16bit_uint16": is_16bit,
        "dtype": str(raw.dtype),
        "shape_hw": [int(raw.shape[0]), int(raw.shape[1])],
        "min_val": int(raw.min()),
        "max_val": int(raw.max()),
        "unique_gray_levels": unique_levels,
        "width_mm": meta.get("width_mm"),
        "height_mm": meta.get("height_mm"),
        "z_min_mm": meta.get("z_min_mm"),
        "z_max_mm": meta.get("z_max_mm"),
        "z_range_mm": meta.get("z_range_mm"),
    }


def inspect_and_protect_local_pits(
    orig_rgb: np.ndarray,
    z_mm: np.ndarray,
    wood_mask: np.ndarray,
    *,
    roi_norm: tuple[float, float, float, float],
    step_mm: float = 0.5,
    pit_suppress_strength: float = 0.72,
    pit_threshold_mm: float = 0.18,
    envelope_radius_mm: float = 3.2,
) -> dict[str, Any]:
    """Detect dark-pigment / cast-shadow pits (pupils, eyelid creases, nostrils, lips) inside any ROI
    and compute a selective, ridge-preserving local protection pass WITHOUT globally blurring the face.

    `roi_norm` is `(x0, y0, x1, y1)` in top-down image-normalized `[0..1]` coordinates.
    Returns exact before/after height arrays for the ROI, pit mask, cross-section profiles in mm,
    and measured local height & ridge-preservation metrics.
    """
    h, w = z_mm.shape[:2]
    x0_n, y0_n, x1_n, y1_n = [max(0.0, min(1.0, float(v))) for v in roi_norm]
    c0 = max(0, min(w - 4, int(round(min(x0_n, x1_n) * w))))
    c1 = max(c0 + 4, min(w, int(round(max(x0_n, x1_n) * w))))
    r0 = max(0, min(h - 4, int(round(min(y0_n, y1_n) * h))))
    r1 = max(r0 + 4, min(h, int(round(max(y0_n, y1_n) * h))))

    z_roi = z_mm[r0:r1, c0:c1].astype(np.float32).copy()
    m_roi = wood_mask[r0:r1, c0:c1].astype(bool)

    # Align original RGB to the same heightfield grid
    orig_aligned = cv2.resize(orig_rgb, (w, h), interpolation=cv2.INTER_AREA)
    rgb_roi = orig_aligned[r0:r1, c0:c1].copy()
    luma_roi = cv2.cvtColor(rgb_roi, cv2.COLOR_RGB2GRAY).astype(np.float32)

    # 1. Local anatomical surface envelope via morphological closing (bridges narrow pits without lowering eyelid/brow ridges)
    k_rad = max(3, int(round(float(envelope_radius_mm) / max(0.1, float(step_mm)))))
    k_sz = k_rad * 2 + 1
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k_sz, k_sz))
    z_closed = cv2.morphologyEx(z_roi, cv2.MORPH_CLOSE, kernel)
    z_env = cv2.GaussianBlur(z_closed, (0, 0), sigmaX=max(0.8, k_rad * 0.25))

    pit_drop_before = np.where(m_roi, np.maximum(0.0, z_env - z_roi), 0.0).astype(np.float32)

    # 2. Dark-pigment / cast-shadow weight: flag pixels that are BOTH locally recessed AND darker than local luminance
    luma_local = cv2.GaussianBlur(luma_roi, (0, 0), sigmaX=max(2.0, k_rad * 0.9))
    darkness = np.clip((luma_local - luma_roi) / 38.0, 0.0, 1.0)
    abs_dark = np.clip((115.0 - luma_roi) / 70.0, 0.0, 1.0)
    pigment_weight = np.maximum(darkness, 0.65 * abs_dark)

    pit_mask = m_roi & (pit_drop_before >= float(pit_threshold_mm)) & (pigment_weight >= 0.22)
    n_labels, _labels, stats, _ = cv2.connectedComponentsWithStats(pit_mask.astype(np.uint8), connectivity=8)
    pit_count = sum(1 for i in range(1, n_labels) if int(stats[i, cv2.CC_STAT_AREA]) >= 2)

    # 3. Selective local pit protection: lift ONLY flagged pits smoothly (feather 1.2 px), leaving ridges 100% untouched!
    strength = max(0.0, min(0.92, float(pit_suppress_strength)))
    soft_mask = cv2.GaussianBlur(pit_mask.astype(np.float32), (0, 0), sigmaX=1.15)
    soft_mask = np.where(m_roi, np.clip(soft_mask * np.clip(pigment_weight * 1.4, 0.25, 1.0), 0.0, 1.0), 0.0)
    # Leave ~25-30% subtle anatomical contour so eyelids, gaze direction, and expression stay natural and respectful
    lift_mm = pit_drop_before * (strength * soft_mask)
    z_after_roi = (z_roi + lift_mm).astype(np.float32)
    # Gently smooth only the lifted pit interior (0.7 px sigma) so transitions are silky without touching ridges
    z_smooth_pit = cv2.GaussianBlur(z_after_roi, (0, 0), sigmaX=0.75)
    z_after_roi = np.where(soft_mask > 0.12, z_after_roi * (1.0 - 0.55 * soft_mask) + z_smooth_pit * (0.55 * soft_mask), z_roi)

    pit_drop_after = np.where(m_roi, np.maximum(0.0, z_env - z_after_roi), 0.0).astype(np.float32)

    # 4. Measure ridge preservation (non-pit pixels must stay virtually 100% unchanged!)
    non_pit = m_roi & (~pit_mask) & (soft_mask < 0.05)
    ridge_delta_mm = float(np.mean(np.abs(z_after_roi[non_pit] - z_roi[non_pit]))) if np.any(non_pit) else 0.0

    # 5. Horizontal cross-section through the deepest flagged pit (or ROI midpoint)
    if np.any(pit_mask):
        peak_idx = int(np.argmax(pit_drop_before * pit_mask.astype(np.float32)))
        sec_r = peak_idx // z_roi.shape[1]
    else:
        sec_r = z_roi.shape[0] // 2
    x_sec_mm = np.arange(z_roi.shape[1], dtype=np.float32) * float(step_mm)
    z_sec_before = z_roi[sec_r, :].astype(np.float32)
    z_sec_after = z_after_roi[sec_r, :].astype(np.float32)

    flagged_area_mm2 = float(np.sum(pit_mask)) * (float(step_mm) ** 2)
    max_drop_before = float(np.max(pit_drop_before[pit_mask])) if np.any(pit_mask) else 0.0
    max_drop_after = float(np.max(pit_drop_after[pit_mask])) if np.any(pit_mask) else 0.0

    return {
        "roi_px": (r0, r1, c0, c1),
        "rgb_roi": rgb_roi,
        "wood_roi": m_roi,
        "z_before_roi": z_roi,
        "z_after_roi": z_after_roi,
        "pit_mask": pit_mask,
        "pit_count": int(pit_count),
        "flagged_area_mm2": round(flagged_area_mm2, 2),
        "max_pit_drop_before_mm": round(max_drop_before, 3),
        "max_pit_drop_after_mm": round(max_drop_after, 3),
        "pit_reduction_pct": round(100.0 * (1.0 - max_drop_after / max(1e-4, max_drop_before)), 1) if max_drop_before > 1e-4 else 0.0,
        "non_pit_mean_delta_mm": round(ridge_delta_mm, 4),
        "sec_row": int(sec_r),
        "x_sec_mm": x_sec_mm,
        "z_sec_before": z_sec_before,
        "z_sec_after": z_sec_after,
        "step_mm": float(step_mm),
    }


def _render_angled_clay_patch(z_roi: np.ndarray, m_roi: np.ndarray, step_mm: float, out_w: int = 340, out_h: int = 260) -> np.ndarray:
    """Render an angled, raking-light 3D matte clay close-up of a heightfield patch."""
    h, w = z_roi.shape
    up = max(2.0, min(5.0, float(out_w) / max(1.0, float(w))))
    tw, th = max(32, int(round(w * up))), max(32, int(round(h * up)))
    zf = cv2.resize(z_roi.astype(np.float32), (tw, th), interpolation=cv2.INTER_CUBIC)
    mf = cv2.resize(m_roi.astype(np.float32), (tw, th), interpolation=cv2.INTER_LINEAR) >= 0.5
    eff_s = float(step_mm) / up

    # Compute smooth raking-light clay normals
    zf_sm = cv2.GaussianBlur(zf, (0, 0), sigmaX=0.8)
    dx = cv2.Sobel(zf_sm, cv2.CV_32F, 1, 0, ksize=3) / (8.0 * max(1e-4, eff_s)) * 1.4
    dy = cv2.Sobel(zf_sm, cv2.CV_32F, 0, 1, ksize=3) / (8.0 * max(1e-4, eff_s)) * 1.4
    nx, ny, nz = -dx, -dy, np.ones_like(zf)
    inv = 1.0 / (np.sqrt(nx * nx + ny * ny + nz * nz) + 1e-6)
    nx, ny, nz = nx * inv, ny * inv, nz * inv
    ndotl = np.clip(nx * (-0.56) + ny * (-0.46) + nz * 0.69, 0.0, 1.0)
    fill = np.clip(nx * 0.35 + ny * 0.25 + nz * 0.90, 0.0, 1.0)
    lum = np.clip(0.24 + 0.62 * ndotl + 0.14 * fill, 0.10, 0.98)
    b = np.clip(210.0 * lum, 0, 255).astype(np.uint8)
    g = np.clip(218.0 * lum, 0, 255).astype(np.uint8)
    r = np.clip(226.0 * lum, 0, 255).astype(np.uint8)

    # Project with a gentle 3D oblique tilt (32 deg elevation, -24 deg azimuth) so pits and eyelid contours pop
    canvas = np.full((out_h, out_w, 3), (24, 18, 14), dtype=np.uint8)
    gx, gy = np.meshgrid(np.linspace(-w * 0.5, w * 0.5, tw, dtype=np.float32), np.linspace(-h * 0.5, h * 0.5, th, dtype=np.float32))
    z_mid = float(np.median(zf[mf])) if np.any(mf) else 0.0
    ze = (zf - z_mid) * (2.2 / max(0.1, float(step_mm)))  # gentle relief scale for crisp inspection
    az, el = math.radians(-22.0), math.radians(42.0)
    ca, sa, se, ce = math.cos(az), math.sin(az), math.sin(el), math.cos(el)
    rx = gx * ca - gy * sa
    ry = gx * sa + gy * ca
    sx_f = rx
    sy_f = ry * se - ze * ce
    sc = min((out_w - 28.0) / max(1.0, float(np.max(sx_f) - np.min(sx_f))), (out_h - 28.0) / max(1.0, float(np.max(sy_f) - np.min(sy_f))))
    cx = out_w * 0.5 - 0.5 * (float(np.max(sx_f)) + float(np.min(sx_f))) * sc
    cy = out_h * 0.5 - 0.5 * (float(np.max(sy_f)) + float(np.min(sy_f))) * sc
    sxi = np.rint(cx + sx_f[mf] * sc).astype(np.int32)
    syi = np.rint(cy + sy_f[mf] * sc).astype(np.int32)
    inb = (sxi >= 0) & (sxi < out_w) & (syi >= 0) & (syi < out_h)
    sxi, syi = sxi[inb], syi[inb]
    depth = (ry[mf][inb] * ce + ze[mf][inb] * se)
    dq = np.clip(np.rint((depth + 2000.0) * 1024.0), 1, (1 << 36) - 1).astype(np.int64)
    rgb24 = (r[mf][inb].astype(np.int64) << 16) | (g[mf][inb].astype(np.int64) << 8) | b[mf][inb].astype(np.int64)
    zbuf = np.zeros((out_h, out_w), dtype=np.int64)
    packed = (dq << 24) | rgb24
    np.maximum.at(zbuf, (syi, sxi), packed)
    # 2x2 splat to eliminate subpixel gaps
    sxi1 = np.minimum(out_w - 1, sxi + 1)
    syi1 = np.minimum(out_h - 1, syi + 1)
    np.maximum.at(zbuf, (syi, sxi1), packed)
    np.maximum.at(zbuf, (syi1, sxi), packed)
    np.maximum.at(zbuf, (syi1, sxi1), packed)
    hit = zbuf > 0
    if np.any(hit):
        pix = zbuf[hit]
        canvas[hit, 0] = (pix & 0xFF).astype(np.uint8)
        canvas[hit, 1] = ((pix >> 8) & 0xFF).astype(np.uint8)
        canvas[hit, 2] = ((pix >> 16) & 0xFF).astype(np.uint8)
    return canvas


def render_local_pit_inspection_png(
    res: dict[str, Any],
    *,
    title: str = "Local Detail & Pit Inspection",
) -> bytes:
    """Render a 4-panel zoomed comparison + Before/After Cross-Section plot (mm)."""
    pw, ph = 340, 260
    pad = 12
    plot_h = 170
    hdr_h = 54
    total_w = pw * 4 + pad * 5
    total_h = hdr_h + ph + plot_h + pad * 3
    canvas = np.full((total_h, total_w, 3), (28, 20, 15), dtype=np.uint8)

    # Header
    cv2.rectangle(canvas, (0, 0), (total_w, hdr_h), (42, 23, 15), -1)
    cv2.putText(canvas, f"{title}  [NON-DESTRUCTIVE PREVIEW]", (14, 22), cv2.FONT_HERSHEY_SIMPLEX, 0.56, (248, 250, 252), 2, cv2.LINE_AA)
    sub = (
        f"Flagged Dark-Pigment/Shadow Pits: {res['pit_count']} ({res['flagged_area_mm2']:.1f} mm2)  |  "
        f"Max Pit Drop: {res['max_pit_drop_before_mm']:.2f} -> {res['max_pit_drop_after_mm']:.2f} mm (-{res['pit_reduction_pct']:.0f}%)  |  "
        f"Non-Pit Ridge Drift: {res['non_pit_mean_delta_mm']:.4f} mm (Preserved)"
    )
    cv2.putText(canvas, sub, (14, 44), cv2.FONT_HERSHEY_SIMPLEX, 0.42, (125, 211, 252), 1, cv2.LINE_AA)

    # Panel 1: Original Zoom + cross-section line
    p1 = cv2.resize(cv2.cvtColor(res["rgb_roi"], cv2.COLOR_RGB2BGR), (pw, ph), interpolation=cv2.INTER_CUBIC)
    sec_y_px = int(round(res["sec_row"] / max(1.0, float(res["z_before_roi"].shape[0])) * ph))
    cv2.line(p1, (0, sec_y_px), (pw - 1, sec_y_px), (56, 189, 248), 1)

    # Panel 2: Depth Map + Red Pit Flags
    zb = res["z_before_roi"]
    zmin, zmax = float(np.min(zb)), float(np.max(zb))
    dn = np.clip((zb - zmin) / max(1e-4, zmax - zmin) * 255.0, 0, 255).astype(np.uint8)
    p2 = cv2.cvtColor(dn, cv2.COLOR_GRAY2BGR)
    p2[res["pit_mask"]] = (68, 68, 239)  # red pit flag overlay
    p2 = cv2.resize(p2, (pw, ph), interpolation=cv2.INTER_NEAREST)
    cv2.line(p2, (0, sec_y_px), (pw - 1, sec_y_px), (56, 189, 248), 1)

    # Panel 3: Before Angled 3D Clay
    p3 = _render_angled_clay_patch(res["z_before_roi"], res["wood_roi"], res["step_mm"], pw, ph)
    # Panel 4: After Selective Pit-Protected Angled 3D Clay
    p4 = _render_angled_clay_patch(res["z_after_roi"], res["wood_roi"], res["step_mm"], pw, ph)

    labels = [
        "1. Original Photo (Cyan = Section)",
        "2. Depth + Flagged Pits (Red)",
        "3. BEFORE Angled 3D Clay",
        "4. AFTER Local Pit-Protect Clay",
    ]
    for i, (img, lbl) in enumerate(zip((p1, p2, p3, p4), labels)):
        x0 = pad + i * (pw + pad)
        y0 = hdr_h + pad
        canvas[y0:y0 + ph, x0:x0 + pw] = img
        cv2.rectangle(canvas, (x0, y0), (x0 + pw, y0 + ph), (100, 116, 139), 1)
        cv2.rectangle(canvas, (x0, y0), (x0 + pw, y0 + 24), (15, 23, 42), -1)
        cv2.putText(canvas, lbl, (x0 + 8, y0 + 17), cv2.FONT_HERSHEY_SIMPLEX, 0.43, (241, 245, 249), 1, cv2.LINE_AA)

    # Bottom Cross-Section Height Plot (Before red-dashed vs After emerald-solid)
    px0, py0 = pad, hdr_h + ph + pad * 2
    plot_w = total_w - pad * 2
    cv2.rectangle(canvas, (px0, py0), (px0 + plot_w, py0 + plot_h), (24, 30, 44), -1)
    cv2.rectangle(canvas, (px0, py0), (px0 + plot_w, py0 + plot_h), (71, 85, 105), 1)
    cv2.putText(
        canvas,
        "Cross-Section Through Deepest Pit (mm):  RED = Before (Raw Photo Depth)   |   GREEN = After (Selective Pit Protection; Ridges Untouched)",
        (px0 + 12, py0 + 20),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.44,
        (226, 232, 240),
        1,
        cv2.LINE_AA,
    )
    xs = res["x_sec_mm"]
    zb_s = res["z_sec_before"]
    za_s = res["z_sec_after"]
    ylo = min(float(np.min(zb_s)), float(np.min(za_s))) - 0.15
    yhi = max(float(np.max(zb_s)), float(np.max(za_s))) + 0.15
    gx0, gx1 = px0 + 58, px0 + plot_w - 22
    gy0, gy1 = py0 + 34, py0 + plot_h - 24
    # Y ticks
    for frac in (0.0, 0.5, 1.0):
        yy = int(round(gy1 - frac * (gy1 - gy0)))
        val = ylo + frac * (yhi - ylo)
        cv2.line(canvas, (gx0, yy), (gx1, yy), (51, 65, 85), 1)
        cv2.putText(canvas, f"{val:.1f}mm", (px0 + 6, yy + 4), cv2.FONT_HERSHEY_SIMPLEX, 0.36, (148, 163, 184), 1)

    def _to_pts(z_arr: np.ndarray) -> np.ndarray:
        pts = []
        xmax = max(1e-4, float(xs[-1]))
        for xv, zv in zip(xs, z_arr):
            px = int(round(gx0 + (float(xv) / xmax) * (gx1 - gx0)))
            py = int(round(gy1 - ((float(zv) - ylo) / max(1e-4, yhi - ylo)) * (gy1 - gy0)))
            pts.append([px, py])
        return np.array(pts, dtype=np.int32)

    cv2.polylines(canvas, [_to_pts(zb_s)], False, (90, 90, 248), 2, cv2.LINE_AA)
    cv2.polylines(canvas, [_to_pts(za_s)], False, (129, 230, 150), 2, cv2.LINE_AA)

    ok, enc = cv2.imencode(".png", canvas)
    if not ok:
        raise RuntimeError("Failed to encode local pit inspection PNG.")
    return bytes(enc.tobytes())


