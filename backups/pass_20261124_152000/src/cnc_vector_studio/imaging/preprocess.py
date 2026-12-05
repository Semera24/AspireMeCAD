"""Deterministic image preparation (white compositing, tone, denoise, sharpen, threshold/palette)."""

from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np
from PIL import Image

from cnc_vector_studio.domain.models import PrepSettings


def prepare_image_for_tracing(
    normalized_rgba_path: Path,
    output_path: Path,
    settings: PrepSettings,
) -> Path:
    """Prepare a normalized RGBA image into a clean PNG for binary or color tracing."""
    with Image.open(normalized_rgba_path) as im:
        rgba = im.convert("RGBA")
        white_bg = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
        composited = Image.alpha_composite(white_bg, rgba).convert("RGB")

    rgb = np.asarray(composited, dtype=np.float32)

    # 1. Brightness & contrast
    if settings.brightness != 0 or abs(settings.contrast - 1.0) > 1e-3:
        rgb = (rgb - 127.5) * float(settings.contrast) + 127.5 + float(settings.brightness)
        rgb = np.clip(rgb, 0.0, 255.0)

    # 2. Gamma
    if abs(settings.gamma - 1.0) > 1e-3:
        inv_g = 1.0 / max(0.1, float(settings.gamma))
        rgb = 255.0 * np.power(rgb / 255.0, inv_g)
        rgb = np.clip(rgb, 0.0, 255.0)

    rgb_u8 = rgb.astype(np.uint8)

    # 3. Denoise (bilateral filter preserves edges)
    if settings.denoise > 0:
        d = min(15, 3 + int(settings.denoise))
        sigma = 15.0 + int(settings.denoise) * 6.0
        rgb_u8 = cv2.bilateralFilter(rgb_u8, d=d, sigmaColor=sigma, sigmaSpace=sigma)

    # 4. Sharpen (unsharp mask)
    if settings.sharpen > 1e-3:
        blurred = cv2.GaussianBlur(rgb_u8, (0, 0), sigmaX=1.2)
        amt = float(settings.sharpen)
        rgb_u8 = cv2.addWeighted(rgb_u8, 1.0 + amt, blurred, -amt, 0)

    output_path.parent.mkdir(parents=True, exist_ok=True)

    if settings.mode == "color":
        if settings.invert:
            rgb_u8 = cv2.bitwise_not(rgb_u8)
        pil_rgb = Image.fromarray(rgb_u8, mode="RGB")
        if 2 <= int(settings.palette_colors) <= 64:
            pil_rgb = pil_rgb.quantize(
                colors=int(settings.palette_colors), method=Image.Quantize.MEDIANCUT
            ).convert("RGB")
        pil_rgb.save(output_path, format="PNG")
        return output_path

    # Binary / Photo-BW pipeline
    gray = cv2.cvtColor(rgb_u8, cv2.COLOR_RGB2GRAY)
    thresh_val = max(0, min(255, int(settings.threshold)))
    _, binary = cv2.threshold(gray, thresh_val, 255, cv2.THRESH_BINARY)

    if settings.invert:
        binary = cv2.bitwise_not(binary)

    min_area = max(0, int(settings.despeckle_min_area))
    if min_area > 0:
        fg_mask = (binary == 0).astype(np.uint8)
        num_labels, labels, stats, _ = cv2.connectedComponentsWithStats(fg_mask, connectivity=8)
        if num_labels > 1:
            areas = stats[:, cv2.CC_STAT_AREA]
            remove_labels = np.where(areas < min_area)[0]
            remove_labels = remove_labels[remove_labels != 0]
            if remove_labels.size > 0:
                binary[np.isin(labels, remove_labels)] = 255

    Image.fromarray(binary, mode="L").save(output_path, format="PNG")
    return output_path


def prepare_binary_image(
    normalized_rgba_path: Path,
    output_path: Path,
    settings: PrepSettings,
) -> Path:
    """Backward-compatible alias for binary image preparation."""
    return prepare_image_for_tracing(normalized_rgba_path, output_path, settings)
