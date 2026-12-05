"""Safe local image loading, EXIF orientation, multi-format support, and bounded previews."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageOps, UnidentifiedImageError

MAX_PIXELS_HARD_CAP = 100_000_000
WARN_PIXELS_THRESHOLD = 25_000_000
PREVIEW_MAX_EDGE = 2048
SUPPORTED_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff", ".gif"}


class ImageLoadError(Exception):
    """Raised when a local image cannot be opened or exceeds policy limits."""


@dataclass(frozen=True)
class LoadedImageInfo:
    """Metadata and temporary normalized paths for an opened raster image."""

    source_path: Path
    width: int
    height: int
    normalized_rgba_path: Path
    preview_path: Path
    warning_message: str | None = None

    @property
    def megapixels(self) -> float:
        """Return image size in megapixels."""
        return (self.width * self.height) / 1_000_000.0


def load_and_normalize_image(source_path: Path, work_dir: Path) -> LoadedImageInfo:
    """Load supported local image, enforce pixel limits, apply EXIF orientation.

    Original source bytes are never modified. Multipage/animated inputs use frame 0
    with an explicit warning.
    """
    if not source_path.exists() or not source_path.is_file():
        raise ImageLoadError(f"File not found: {source_path}")

    suffix = source_path.suffix.lower()
    if suffix not in SUPPORTED_EXTENSIONS:
        raise ImageLoadError(
            f"Unsupported format '{suffix or '(none)'}'. Supported: PNG, JPEG, WebP, BMP, TIFF, GIF."
        )

    work_dir.mkdir(parents=True, exist_ok=True)
    old_max = Image.MAX_IMAGE_PIXELS
    Image.MAX_IMAGE_PIXELS = None
    try:
        with Image.open(source_path) as im:
            w, h = im.size
            if w <= 0 or h <= 0:
                raise ImageLoadError("Image has invalid zero dimensions.")
            if w * h > MAX_PIXELS_HARD_CAP:
                mp = (w * h) / 1_000_000.0
                raise ImageLoadError(
                    f"Image is {w}×{h} ({mp:.1f} MP), exceeding the 100 MP safety cap."
                )

            warnings: list[str] = []
            n_frames = getattr(im, "n_frames", 1)
            if n_frames > 1:
                im.seek(0)
                warnings.append(f"Multi-frame/page image ({n_frames} frames): using first frame only.")

            oriented = ImageOps.exif_transpose(im)
            if oriented is None:
                oriented = im
            rgba = oriented.convert("RGBA")
            ow, oh = rgba.size
            if ow * oh > MAX_PIXELS_HARD_CAP:
                mp = (ow * oh) / 1_000_000.0
                raise ImageLoadError(
                    f"Oriented image is {ow}×{oh} ({mp:.1f} MP), exceeding the 100 MP safety cap."
                )

            if ow * oh > WARN_PIXELS_THRESHOLD:
                mp = (ow * oh) / 1_000_000.0
                warnings.append(
                    f"Large image ({ow}×{oh}, {mp:.1f} MP > 25 MP): tracing may take longer."
                )

            normalized_path = work_dir / "source_normalized.png"
            rgba.save(normalized_path, format="PNG")

            preview_img = rgba.copy()
            if max(ow, oh) > PREVIEW_MAX_EDGE:
                preview_img.thumbnail((PREVIEW_MAX_EDGE, PREVIEW_MAX_EDGE), Image.Resampling.LANCZOS)
            preview_path = work_dir / "source_preview.png"
            preview_img.save(preview_path, format="PNG")

            return LoadedImageInfo(
                source_path=source_path,
                width=ow,
                height=oh,
                normalized_rgba_path=normalized_path,
                preview_path=preview_path,
                warning_message=" ".join(warnings) if warnings else None,
            )
    except ImageLoadError:
        raise
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        raise ImageLoadError(f"Could not decode image '{source_path.name}': {exc}") from exc
    finally:
        Image.MAX_IMAGE_PIXELS = old_max
