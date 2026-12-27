"""Offline unit tests for the color, Pillow, and BYOK AI image asset pipeline."""

from __future__ import annotations

import base64
import io
import json
import urllib.error
from pathlib import Path
from typing import Any

import pytest
from PIL import Image

from nextion_mcp.assets import (
    generate_ai_image,
    generate_ui_asset,
    hex_to_rgb,
    hex_to_rgb565,
    prepare_image,
    resolve_asset_dir,
    rgb565_to_hex,
    rgb_to_rgb565,
)


class _FakeResponse:
    def __init__(self, payload: dict[str, Any]) -> None:
        self._data = json.dumps(payload).encode("utf-8")

    def read(self) -> bytes:
        return self._data

    def __enter__(self) -> _FakeResponse:  # noqa: PYI034
        return self

    def __exit__(self, *_args: object) -> None:
        return None


def _tiny_png_bytes(width: int = 64, height: int = 32, color: str = "#38BDF8") -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (width, height), color).save(buf, format="PNG")
    return buf.getvalue()


def test_color_helpers() -> None:
    assert rgb_to_rgb565(255, 0, 0) == 0xF800
    assert rgb_to_rgb565(0, 255, 0) == 0x07E0
    assert rgb_to_rgb565(0, 0, 255) == 0x001F
    assert rgb_to_rgb565(255, 255, 255) == 0xFFFF
    assert rgb_to_rgb565(0, 0, 0) == 0

    assert hex_to_rgb("#1E293B") == (0x1E, 0x29, 0x3B)
    assert hex_to_rgb("38bdf8") == (0x38, 0xBD, 0xF8)
    assert hex_to_rgb565("#FF0000") == 0xF800
    assert rgb565_to_hex(0xF800) == "#FF0000"
    assert rgb565_to_hex(0x07E0) == "#00FF00"
    assert rgb565_to_hex(0x001F) == "#0000FF"

    with pytest.raises(ValueError):
        rgb_to_rgb565(256, 0, 0)
    with pytest.raises(TypeError):
        rgb_to_rgb565(True, 0, 0)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        hex_to_rgb("#12345")
    with pytest.raises(ValueError):
        rgb565_to_hex(70000)
    with pytest.raises(TypeError):
        rgb565_to_hex(False)  # type: ignore[arg-type]


def test_resolve_asset_dir_and_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    explicit = tmp_path / "explicit_assets"
    assert resolve_asset_dir(str(explicit)) == explicit
    assert explicit.is_dir()

    env_dir = tmp_path / "env_assets"
    monkeypatch.setenv("NEXTION_ASSET_DIR", str(env_dir))
    assert resolve_asset_dir() == env_dir
    assert env_dir.is_dir()


def test_prepare_image_modes_and_formats(tmp_path: Path) -> None:
    src = tmp_path / "source.png"
    Image.new("RGBA", (200, 100), (255, 0, 0, 128)).save(src)

    for fit in ("cover", "contain", "stretch"):
        res = prepare_image(
            str(src),
            width=80,
            height=80,
            output_path=str(tmp_path / f"out_{fit}.png"),
            fit=fit,  # type: ignore[arg-type]
        )
        assert res.width == 80 and res.height == 80 and res.format == "PNG"
        assert res.size_bytes > 0
        with Image.open(res.path) as img:
            assert img.size == (80, 80)

    bmp = prepare_image(
        str(src),
        width=64,
        height=48,
        output_path=str(tmp_path / "out.bmp"),
        image_format="BMP",
    )
    assert bmp.format == "BMP"
    with Image.open(bmp.path) as img:
        assert img.mode == "RGB" and img.size == (64, 48)

    jpg = prepare_image(
        str(src),
        width=64,
        height=48,
        output_path=str(tmp_path / "out.jpg"),
        image_format="JPG",  # type: ignore[arg-type]
    )
    assert jpg.format == "JPEG"
    assert jpg.to_dict()["format"] == "JPEG"

    with pytest.raises(FileNotFoundError):
        prepare_image(str(tmp_path / "missing.png"), 32, 32)
    with pytest.raises(ValueError, match="Unsupported image format"):
        prepare_image(str(src), 32, 32, image_format="GIF")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="Unsupported fit mode"):
        prepare_image(str(src), 32, 32, fit="tile")  # type: ignore[arg-type]


def test_generate_ui_asset_all_kinds(tmp_path: Path) -> None:
    for kind in ("background", "button", "card", "header"):
        res = generate_ui_asset(
            kind=kind,  # type: ignore[arg-type]
            width=120,
            height=60,
            text="Start" if kind != "background" else None,
            output_dir=str(tmp_path),
            name=f"ui_{kind}",
        )
        assert Path(res.path).is_file()
        assert res.extra_paths == ()
        with Image.open(res.path) as img:
            assert img.size == (120, 60)

    pair = generate_ui_asset(
        kind="button_pair",
        width=160,
        height=56,
        text="GO",
        output_dir=str(tmp_path),
        name="btn_go",
    )
    assert Path(pair.path).name == "btn_go_normal.png"
    assert len(pair.extra_paths) == 1
    assert Path(pair.extra_paths[0]).name == "btn_go_pressed.png"
    assert Path(pair.extra_paths[0]).is_file()
    assert pair.to_dict()["extra_paths"] == list(pair.extra_paths)


def test_generate_ui_asset_validation(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="Invalid asset name"):
        generate_ui_asset("background", 100, 100, output_dir=str(tmp_path), name="../escape")
    with pytest.raises(ValueError, match="between 1 and"):
        generate_ui_asset("background", 0, 100, output_dir=str(tmp_path))
    with pytest.raises(TypeError):
        generate_ui_asset("background", True, 100, output_dir=str(tmp_path))  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="Unsupported asset kind"):
        generate_ui_asset("invalid", 100, 100, output_dir=str(tmp_path))  # type: ignore[arg-type]


def test_generate_ai_image_missing_key_and_mocked_providers(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)

    with pytest.raises(ValueError, match="generate_ui_asset"):
        generate_ai_image("dark dashboard", 320, 240, output_dir=str(tmp_path))

    b64_img = base64.b64encode(_tiny_png_bytes(80, 60)).decode("ascii")
    captured: list[tuple[str, dict[str, str], dict[str, Any]]] = []

    def fake_opener(req: Any, timeout: int = 60) -> _FakeResponse:
        del timeout
        headers = {k.lower(): v for k, v in req.header_items()}
        body = json.loads(req.data.decode("utf-8"))
        captured.append((req.full_url, headers, body))
        if "generativelanguage" in req.full_url:
            return _FakeResponse({"predictions": [{"bytesBase64Encoded": b64_img}]})
        return _FakeResponse({"data": [{"b64_json": b64_img}]})

    monkeypatch.setenv("GEMINI_API_KEY", "fake-gemini-key")
    gemini_res = generate_ai_image(
        "neon gauge background",
        width=480,
        height=320,
        provider="auto",
        output_dir=str(tmp_path),
        name="bg_gemini",
        http_opener=fake_opener,
    )
    assert gemini_res.width == 480 and gemini_res.height == 320
    assert "generativelanguage.googleapis.com" in captured[0][0]
    assert captured[0][1]["x-goog-api-key"] == "fake-gemini-key"

    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", "fake-openai-key")
    openai_res = generate_ai_image(
        "industrial gauge background",
        width=240,
        height=320,
        provider="openai",
        output_dir=str(tmp_path),
        name="bg_openai",
        image_format="BMP",
        http_opener=fake_opener,
    )
    assert openai_res.width == 240 and openai_res.height == 320 and openai_res.format == "BMP"
    assert captured[1][0] == "https://api.openai.com/v1/images/generations"
    assert captured[1][1]["authorization"] == "Bearer fake-openai-key"
    assert captured[1][2]["size"] == "1024x1536"

    # Sanitized HTTP error does not leak API key
    def fail_opener(_req: Any, timeout: int = 60) -> Any:
        del timeout
        raise urllib.error.HTTPError("https://example.com", 401, "Unauthorized", None, None)  # type: ignore[arg-type]

    with pytest.raises(RuntimeError, match="HTTP 401") as exc_info:
        generate_ai_image(
            "test",
            100,
            100,
            provider="openai",
            output_dir=str(tmp_path),
            http_opener=fail_opener,
        )
    assert "fake-openai-key" not in str(exc_info.value)


def test_generate_ai_image_empty_model_env_falls_back_to_default(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    b64_img = base64.b64encode(_tiny_png_bytes(64, 64)).decode("ascii")
    captured: list[tuple[str, dict[str, Any]]] = []

    def fake_opener(req: Any, timeout: int = 60) -> _FakeResponse:
        del timeout
        captured.append((req.full_url, json.loads(req.data.decode("utf-8"))))
        if "generativelanguage" in req.full_url:
            return _FakeResponse({"predictions": [{"bytesBase64Encoded": b64_img}]})
        return _FakeResponse({"data": [{"b64_json": b64_img}]})

    monkeypatch.setenv("GEMINI_API_KEY", "fake-gemini-key")
    monkeypatch.setenv("NEXTION_GEMINI_IMAGE_MODEL", "   ")
    generate_ai_image("bg", 64, 64, provider="gemini", output_dir=str(tmp_path), http_opener=fake_opener)
    assert "imagen-3.0-generate-002:predict" in captured[0][0]

    monkeypatch.setenv("OPENAI_API_KEY", "fake-openai-key")
    monkeypatch.setenv("NEXTION_OPENAI_IMAGE_MODEL", "")
    generate_ai_image("bg", 64, 64, provider="openai", output_dir=str(tmp_path), http_opener=fake_opener)
    assert captured[1][1]["model"] == "gpt-image-1"
