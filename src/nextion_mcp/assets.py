"""Color conversion, image preparation, procedural UI, and optional BYOK AI asset generation."""

from __future__ import annotations

import base64
import io
import json
import os
import re
import tempfile
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from PIL import Image, ImageDraw, ImageFont, ImageOps

ImageFormat = Literal["PNG", "BMP", "JPEG"]
FitMode = Literal["cover", "contain", "stretch"]
AssetKind = Literal["background", "button", "button_pair", "card", "header"]
AiProvider = Literal["auto", "gemini", "openai"]

MAX_DIMENSION = 4096
_HEX_RE = re.compile(r"^#?([0-9A-Fa-f]{6})$")
_NAME_RE = re.compile(r"^[A-Za-z0-9_-]+$")
_FORMAT_EXT: dict[str, str] = {"PNG": ".png", "BMP": ".bmp", "JPEG": ".jpg"}
_DEFAULT_GEMINI_MODEL = "imagen-3.0-generate-002"
_DEFAULT_OPENAI_MODEL = "gpt-image-1"
_FONT_CANDIDATES: tuple[str, ...] = (
    "DejaVuSans-Bold.ttf",
    "DejaVuSans.ttf",
    "arialbd.ttf",
    "arial.ttf",
    "C:/Windows/Fonts/arialbd.ttf",
    "C:/Windows/Fonts/arial.ttf",
)


@dataclass(frozen=True)
class AssetResult:
    """Metadata describing generated or prepared image file(s)."""

    path: str
    width: int
    height: int
    format: str
    size_bytes: int
    extra_paths: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "width": self.width,
            "height": self.height,
            "format": self.format,
            "size_bytes": self.size_bytes,
            "extra_paths": list(self.extra_paths),
        }


def _validate_channel(value: int, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{name} must be an integer between 0 and 255.")
    if value < 0 or value > 255:
        raise ValueError(f"{name} must be between 0 and 255.")
    return value


def _validate_dimension(value: int, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{name} must be an integer.")
    if value < 1 or value > MAX_DIMENSION:
        raise ValueError(f"{name} must be between 1 and {MAX_DIMENSION}.")
    return value


def _validate_name(name: str) -> str:
    if not isinstance(name, str) or not _NAME_RE.match(name):
        raise ValueError(
            f"Invalid asset name {name!r}; use only ASCII letters, digits, '_' and '-'."
        )
    return name


def _validate_format(image_format: str) -> ImageFormat:
    normalized = image_format.strip().upper()
    if normalized == "JPG":
        normalized = "JPEG"
    if normalized not in _FORMAT_EXT:
        raise ValueError(f"Unsupported image format: {image_format!r}. Use PNG, BMP, or JPEG.")
    return normalized  # type: ignore[return-value]


def rgb_to_rgb565(r: int, g: int, b: int) -> int:
    """Convert 8-bit RGB channels into a Nextion 16-bit RGB565 integer."""
    rc = _validate_channel(r, "r")
    gc = _validate_channel(g, "g")
    bc = _validate_channel(b, "b")
    return ((rc & 0xF8) << 8) | ((gc & 0xFC) << 3) | (bc >> 3)


def hex_to_rgb(color: str) -> tuple[int, int, int]:
    """Parse `#RRGGBB` or `RRGGBB` into an `(r, g, b)` tuple."""
    if not isinstance(color, str):
        raise TypeError("Hex color must be a string.")
    match = _HEX_RE.match(color.strip())
    if match is None:
        raise ValueError(f"Invalid hex color {color!r}; expected '#RRGGBB'.")
    digits = match.group(1)
    return (int(digits[0:2], 16), int(digits[2:4], 16), int(digits[4:6], 16))


def hex_to_rgb565(color: str) -> int:
    """Convert `#RRGGBB` hex color into a Nextion 16-bit RGB565 integer."""
    r, g, b = hex_to_rgb(color)
    return rgb_to_rgb565(r, g, b)


def rgb565_to_hex(value: int) -> str:
    """Convert a Nextion 16-bit RGB565 integer into `#RRGGBB` hex notation."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError("RGB565 value must be an integer between 0 and 65535.")
    if value < 0 or value > 0xFFFF:
        raise ValueError("RGB565 value must be between 0 and 65535.")
    r5 = (value >> 11) & 0x1F
    g6 = (value >> 5) & 0x3F
    b5 = value & 0x1F
    r = (r5 << 3) | (r5 >> 2)
    g = (g6 << 2) | (g6 >> 4)
    b = (b5 << 3) | (b5 >> 2)
    return f"#{r:02X}{g:02X}{b:02X}"


def resolve_asset_dir(output_dir: str | None = None) -> Path:
    """Resolve and create the target directory for generated image assets."""
    if output_dir is not None and output_dir.strip():
        target = Path(output_dir.strip())
    else:
        env_dir = os.environ.get("NEXTION_ASSET_DIR", "").strip()
        target = Path(env_dir) if env_dir else Path(tempfile.gettempdir()) / "nextion_mcp_assets"
    target.mkdir(parents=True, exist_ok=True)
    return target


def _load_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    font_size = max(10, size)
    for candidate in _FONT_CANDIDATES:
        try:
            return ImageFont.truetype(candidate, size=font_size)
        except OSError:
            continue
    return ImageFont.load_default()


def _resize_image(
    img: Image.Image,
    width: int,
    height: int,
    fit: FitMode,
    background_rgb: tuple[int, int, int],
) -> Image.Image:
    if fit == "cover":
        return ImageOps.fit(img, (width, height), method=Image.Resampling.LANCZOS)
    if fit == "contain":
        return ImageOps.pad(
            img,
            (width, height),
            method=Image.Resampling.LANCZOS,
            color=(*background_rgb, 255) if img.mode == "RGBA" else background_rgb,
        )
    if fit == "stretch":
        return img.resize((width, height), resample=Image.Resampling.LANCZOS)
    raise ValueError(f"Unsupported fit mode: {fit!r}. Use 'cover', 'contain', or 'stretch'.")


def _save_image(
    img: Image.Image,
    target_path: Path,
    image_format: ImageFormat,
    background_rgb: tuple[int, int, int] = (0, 0, 0),
) -> AssetResult:
    target_path.parent.mkdir(parents=True, exist_ok=True)
    out = img
    if image_format in ("BMP", "JPEG") and out.mode != "RGB":
        if out.mode in ("RGBA", "LA") or (out.mode == "P" and "transparency" in out.info):
            rgba = out.convert("RGBA")
            canvas = Image.new("RGB", rgba.size, background_rgb)
            canvas.paste(rgba, mask=rgba.split()[3])
            out = canvas
        else:
            out = out.convert("RGB")
    save_kwargs: dict[str, Any] = {"quality": 95} if image_format == "JPEG" else {}
    out.save(target_path, format=image_format, **save_kwargs)
    return AssetResult(
        path=str(target_path),
        width=out.width,
        height=out.height,
        format=image_format,
        size_bytes=target_path.stat().st_size,
    )


def prepare_image(
    source_path: str,
    width: int,
    height: int,
    output_path: str | None = None,
    fit: FitMode = "cover",
    background_hex: str = "#000000",
    image_format: ImageFormat = "PNG",
) -> AssetResult:
    """Resize, fit, and convert an existing image for Nextion import."""
    w = _validate_dimension(width, "width")
    h = _validate_dimension(height, "height")
    fmt = _validate_format(image_format)
    bg_rgb = hex_to_rgb(background_hex)

    src = Path(source_path)
    if not src.is_file():
        raise FileNotFoundError(f"Source image not found: {source_path}")

    with Image.open(src) as opened:
        base = opened.convert("RGBA") if fmt == "PNG" else opened.convert("RGB")
        resized = _resize_image(base, w, h, fit=fit, background_rgb=bg_rgb)

    if output_path is not None and output_path.strip():
        target = Path(output_path.strip())
    else:
        safe_stem = re.sub(r"[^A-Za-z0-9_-]+", "_", src.stem).strip("_") or "image"
        target = resolve_asset_dir() / f"{safe_stem}_{w}x{h}{_FORMAT_EXT[fmt]}"

    return _save_image(resized, target, fmt, background_rgb=bg_rgb)


def _scale_rgb(rgb: tuple[int, int, int], factor: float) -> tuple[int, int, int]:
    return (
        max(0, min(255, int(rgb[0] * factor))),
        max(0, min(255, int(rgb[1] * factor))),
        max(0, min(255, int(rgb[2] * factor))),
    )


def _make_gradient(
    width: int,
    height: int,
    top_rgb: tuple[int, int, int],
    bottom_rgb: tuple[int, int, int],
) -> Image.Image:
    img = Image.new("RGB", (width, height))
    draw = ImageDraw.Draw(img)
    denom = max(1, height - 1)
    for y in range(height):
        t = y / denom
        color = (
            int(top_rgb[0] + (bottom_rgb[0] - top_rgb[0]) * t),
            int(top_rgb[1] + (bottom_rgb[1] - top_rgb[1]) * t),
            int(top_rgb[2] + (bottom_rgb[2] - top_rgb[2]) * t),
        )
        draw.line([(0, y), (width - 1, y)], fill=color)
    return img


def _render_surface(
    width: int,
    height: int,
    top_rgb: tuple[int, int, int],
    bottom_rgb: tuple[int, int, int],
    border_rgb: tuple[int, int, int] | None,
    border_width: int,
    corner_radius: int,
    text: str | None,
    text_rgb: tuple[int, int, int],
) -> Image.Image:
    gradient = _make_gradient(width, height, top_rgb, bottom_rgb).convert("RGBA")
    mask = Image.new("L", (width, height), 0)
    mask_draw = ImageDraw.Draw(mask)
    radius = max(0, min(corner_radius, min(width, height) // 2))
    mask_draw.rounded_rectangle([(0, 0), (width - 1, height - 1)], radius=radius, fill=255)

    canvas = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    canvas.paste(gradient, mask=mask)

    draw = ImageDraw.Draw(canvas)
    if border_rgb is not None and border_width > 0:
        draw.rounded_rectangle(
            [(0, 0), (width - 1, height - 1)],
            radius=radius,
            outline=(*border_rgb, 255),
            width=border_width,
        )

    if text:
        font = _load_font(int(height * 0.36))
        bbox = draw.textbbox((0, 0), text, font=font)
        text_w = bbox[2] - bbox[0]
        text_h = bbox[3] - bbox[1]
        tx = (width - text_w) // 2 - bbox[0]
        ty = (height - text_h) // 2 - bbox[1]
        draw.text((tx, ty), text, fill=(*text_rgb, 255), font=font)

    return canvas


def generate_ui_asset(
    kind: AssetKind,
    width: int,
    height: int,
    primary_color: str = "#1E293B",
    secondary_color: str = "#0F172A",
    border_color: str | None = "#38BDF8",
    text: str | None = None,
    text_color: str = "#F8FAFC",
    corner_radius: int = 12,
    border_width: int = 2,
    output_dir: str | None = None,
    name: str = "asset",
) -> AssetResult:
    """Generate procedural Nextion UI images locally with Pillow (no API key required)."""
    w = _validate_dimension(width, "width")
    h = _validate_dimension(height, "height")
    safe_name = _validate_name(name)
    top_rgb = hex_to_rgb(primary_color)
    bottom_rgb = hex_to_rgb(secondary_color)
    border_rgb = hex_to_rgb(border_color) if border_color is not None else None
    text_rgb = hex_to_rgb(text_color)
    out_dir = resolve_asset_dir(output_dir)

    if kind == "background":
        img = _make_gradient(w, h, top_rgb, bottom_rgb)
        return _save_image(img, out_dir / f"{safe_name}.png", "PNG")

    if kind in ("card", "header", "button"):
        surface = _render_surface(
            w,
            h,
            top_rgb,
            bottom_rgb,
            border_rgb,
            border_width,
            corner_radius if kind != "header" else min(corner_radius, 8),
            text,
            text_rgb,
        )
        return _save_image(surface, out_dir / f"{safe_name}.png", "PNG")

    if kind == "button_pair":
        normal = _render_surface(
            w, h, top_rgb, bottom_rgb, border_rgb, border_width, corner_radius, text, text_rgb
        )
        pressed_border = _scale_rgb(border_rgb, 1.25) if border_rgb is not None else None
        pressed = _render_surface(
            w,
            h,
            _scale_rgb(bottom_rgb, 0.72),
            _scale_rgb(top_rgb, 0.72),
            pressed_border,
            max(border_width, 2),
            corner_radius,
            text,
            text_rgb,
        )
        normal_res = _save_image(normal, out_dir / f"{safe_name}_normal.png", "PNG")
        pressed_res = _save_image(pressed, out_dir / f"{safe_name}_pressed.png", "PNG")
        return AssetResult(
            path=normal_res.path,
            width=normal_res.width,
            height=normal_res.height,
            format=normal_res.format,
            size_bytes=normal_res.size_bytes,
            extra_paths=(pressed_res.path,),
        )

    raise ValueError(
        f"Unsupported asset kind: {kind!r}. "
        "Use 'background', 'button', 'button_pair', 'card', or 'header'."
    )


def _select_openai_size(width: int, height: int) -> str:
    if width > height * 1.15:
        return "1536x1024"
    if height > width * 1.15:
        return "1024x1536"
    return "1024x1024"


def _resolve_ai_provider(provider: AiProvider) -> tuple[Literal["gemini", "openai"], str]:
    gemini_key = os.environ.get("GEMINI_API_KEY", "").strip()
    openai_key = os.environ.get("OPENAI_API_KEY", "").strip()
    if provider == "gemini":
        if not gemini_key:
            raise ValueError(
                "GEMINI_API_KEY is not set. Export it to use Gemini image generation, "
                "or call generate_ui_asset for local Pillow assets."
            )
        return "gemini", gemini_key
    if provider == "openai":
        if not openai_key:
            raise ValueError(
                "OPENAI_API_KEY is not set. Export it to use OpenAI image generation, "
                "or call generate_ui_asset for local Pillow assets."
            )
        return "openai", openai_key
    if provider == "auto":
        if gemini_key:
            return "gemini", gemini_key
        if openai_key:
            return "openai", openai_key
        raise ValueError(
            "No AI image API key configured (GEMINI_API_KEY or OPENAI_API_KEY). "
            "Set one in your environment or use generate_ui_asset for free local UI assets."
        )
    raise ValueError(f"Unsupported provider: {provider!r}. Use 'auto', 'gemini', or 'openai'.")


def _post_json(
    url: str,
    headers: dict[str, str],
    body: dict[str, Any],
    http_opener: Callable[..., Any],
) -> dict[str, Any]:
    req = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json", **headers},
        method="POST",
    )
    try:
        with http_opener(req, timeout=60) as resp:
            raw = resp.read()
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"Image generation API returned HTTP {exc.code}.") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Image generation API request failed: {exc.reason}") from exc
    try:
        parsed = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RuntimeError("Image generation API returned invalid JSON.") from exc
    if not isinstance(parsed, dict):
        raise TypeError("Image generation API returned an unexpected payload.")
    return parsed


def generate_ai_image(
    prompt: str,
    width: int,
    height: int,
    provider: AiProvider = "auto",
    output_dir: str | None = None,
    name: str = "ai_asset",
    image_format: ImageFormat = "PNG",
    http_opener: Callable[..., Any] | None = None,
) -> AssetResult:
    """Generate an image via BYOK Gemini/OpenAI APIs and fit it to `width x height`."""
    if not isinstance(prompt, str) or not prompt.strip():
        raise ValueError("Prompt must be a non-empty string.")
    w = _validate_dimension(width, "width")
    h = _validate_dimension(height, "height")
    safe_name = _validate_name(name)
    fmt = _validate_format(image_format)
    selected_provider, api_key = _resolve_ai_provider(provider)
    opener = http_opener if http_opener is not None else urllib.request.urlopen

    if selected_provider == "gemini":
        model = os.environ.get("NEXTION_GEMINI_IMAGE_MODEL", "").strip() or _DEFAULT_GEMINI_MODEL
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:predict"
        payload = _post_json(
            url,
            headers={"x-goog-api-key": api_key},
            body={
                "instances": [{"prompt": prompt.strip()}],
                "parameters": {"sampleCount": 1},
            },
            http_opener=opener,
        )
        try:
            b64_data = payload["predictions"][0]["bytesBase64Encoded"]
        except (KeyError, IndexError, TypeError) as exc:
            raise RuntimeError("Gemini response did not include image bytes.") from exc
    else:
        model = os.environ.get("NEXTION_OPENAI_IMAGE_MODEL", "").strip() or _DEFAULT_OPENAI_MODEL
        url = "https://api.openai.com/v1/images/generations"
        payload = _post_json(
            url,
            headers={"Authorization": f"Bearer {api_key}"},
            body={
                "model": model,
                "prompt": prompt.strip(),
                "n": 1,
                "size": _select_openai_size(w, h),
            },
            http_opener=opener,
        )
        try:
            b64_data = payload["data"][0]["b64_json"]
        except (KeyError, IndexError, TypeError) as exc:
            raise RuntimeError("OpenAI response did not include image bytes.") from exc

    img_bytes = base64.b64decode(b64_data)
    with Image.open(io.BytesIO(img_bytes)) as opened:
        base = opened.convert("RGBA") if fmt == "PNG" else opened.convert("RGB")
        resized = _resize_image(base, w, h, fit="cover", background_rgb=(0, 0, 0))

    target = resolve_asset_dir(output_dir) / f"{safe_name}{_FORMAT_EXT[fmt]}"
    return _save_image(resized, target, fmt)
