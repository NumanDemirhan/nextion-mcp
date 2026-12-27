"""Unified stdio MCP server for Nextion Editor automation, assets, and live serial control."""

from __future__ import annotations

import asyncio
import atexit
import json
import logging
import os
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from mcp.server.mcpserver import Image, MCPServer
from mcp.types import ImageContent, TextContent

from nextion_mcp import __version__
from nextion_mcp.assets import (
    AiProvider,
    AssetKind,
    FitMode,
    ImageFormat,
    generate_ai_image,
    generate_ui_asset,
    hex_to_rgb565,
    prepare_image,
    rgb565_to_hex,
)
from nextion_mcp.client import NextionClient, NextionError
from nextion_mcp.editor.backend import EditorError
from nextion_mcp.editor.controller import NextionEditorController
from nextion_mcp.editor.win32_uia import Win32EditorBackend
from nextion_mcp.script_validator import validate_nextion_script

logger = logging.getLogger("nextion_mcp")
if not logger.handlers:
    _handler = logging.StreamHandler(sys.stderr)
    _handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    logger.addHandler(_handler)
    logger.setLevel(logging.INFO)
    logger.propagate = False

_HANDLED_ERRORS = (NextionError, EditorError, FileNotFoundError, ValueError, TypeError, RuntimeError)


def _error_response(exc: Exception) -> dict[str, Any]:
    return {"ok": False, "error": str(exc)}


def load_dotenv_file(dotenv_path: Path | None = None) -> None:
    """Load simple `KEY=VALUE` pairs from a `.env` file without overriding existing env vars."""
    candidates = (
        (dotenv_path,)
        if dotenv_path is not None
        else (Path(__file__).resolve().parents[2] / ".env", Path.cwd() / ".env")
    )
    for path in candidates:
        if not path.is_file():
            continue
        try:
            content = path.read_text(encoding="utf-8")
        except OSError:
            continue
        for raw_line in content.splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, raw_value = line.split("=", 1)
            key = key.strip()
            if key.startswith("export "):
                key = key[7:].strip()
            if not key or not key.replace("_", "").isalnum():
                continue
            value = raw_value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in ('"', "'"):
                value = value[1:-1]
            os.environ.setdefault(key, value)


def create_server(
    client: NextionClient | None = None,
    editor: NextionEditorController | None = None,
) -> MCPServer:
    """Create and configure the unified `nextion-mcp` `MCPServer` instance."""
    active_client = client if client is not None else NextionClient()
    active_editor = (
        editor if editor is not None else NextionEditorController(Win32EditorBackend())
    )

    @asynccontextmanager
    async def lifespan(_server: MCPServer[Any]) -> AsyncIterator[None]:
        try:
            yield
        finally:
            active_client.disconnect()

    server = MCPServer(name="nextion-mcp", version=__version__, lifespan=lifespan)

    # ------------------------------------------------------------------
    # Live Serial (COM) Display Control Tools (12)
    # ------------------------------------------------------------------

    @server.tool()
    async def nextion_list_ports() -> dict[str, Any]:
        """List available serial (COM) ports on the host machine."""
        try:
            ports = await asyncio.to_thread(active_client.list_ports)
            return {"ok": True, "ports": [port.to_dict() for port in ports]}
        except _HANDLED_ERRORS as exc:
            return _error_response(exc)

    @server.tool()
    async def nextion_detect_baud(
        port: str,
        per_baud_timeout: float = 0.25,
        encoding: str = "utf-8",
    ) -> dict[str, Any]:
        """Auto-detect the Nextion baud rate on a serial port using the `comok` handshake."""
        try:
            result = await asyncio.to_thread(
                active_client.detect_baud,
                port=port,
                per_baud_timeout=per_baud_timeout,
                encoding=encoding,
            )
            return {"ok": True, **result.to_dict()}
        except _HANDLED_ERRORS as exc:
            return _error_response(exc)

    @server.tool()
    async def nextion_connect(
        port: str,
        baudrate: int | None = None,
        encoding: str = "utf-8",
        verify_handshake: bool = True,
    ) -> dict[str, Any]:
        """Connect to a Nextion display on `port` (auto-detects baud when `baudrate` is omitted)."""
        try:
            status = await asyncio.to_thread(
                active_client.connect,
                port=port,
                baudrate=baudrate,
                encoding=encoding,
                verify_handshake=verify_handshake,
            )
            return {"ok": True, **status.to_dict()}
        except _HANDLED_ERRORS as exc:
            return _error_response(exc)

    @server.tool()
    async def nextion_disconnect() -> dict[str, Any]:
        """Disconnect from the active Nextion serial port."""
        try:
            await asyncio.to_thread(active_client.disconnect)
            return {"ok": True, "connected": False}
        except _HANDLED_ERRORS as exc:
            return _error_response(exc)

    @server.tool()
    async def nextion_status() -> dict[str, Any]:
        """Return the current serial connection status, device info, and buffered event count."""
        try:
            status = await asyncio.to_thread(active_client.status)
            return {"ok": True, **status.to_dict()}
        except _HANDLED_ERRORS as exc:
            return _error_response(exc)

    @server.tool()
    async def nextion_send_command(command: str, timeout: float = 0.2) -> dict[str, Any]:
        """Send a raw Nextion command string and wait optionally for a status frame."""
        try:
            result = await asyncio.to_thread(active_client.send_command, command, timeout)
            return result.to_dict()
        except _HANDLED_ERRORS as exc:
            return _error_response(exc)

    @server.tool()
    async def nextion_set_component(
        component: str,
        attribute: str,
        value: str | int,
        timeout: float = 0.2,
    ) -> dict[str, Any]:
        """Set a live Nextion component attribute (e.g. `t0`, `txt`, `'Hello'`)."""
        try:
            result = await asyncio.to_thread(
                active_client.set_component,
                component,
                attribute,
                value,
                timeout,
            )
            return result.to_dict()
        except _HANDLED_ERRORS as exc:
            return _error_response(exc)

    @server.tool()
    async def nextion_get_value(target: str, timeout: float = 1.0) -> dict[str, Any]:
        """Read a string or integer value from a live Nextion component or variable via `get`."""
        try:
            result = await asyncio.to_thread(active_client.get_value, target, timeout)
            return result.to_dict()
        except _HANDLED_ERRORS as exc:
            return _error_response(exc)

    @server.tool()
    async def nextion_set_page(page: str | int, timeout: float = 0.2) -> dict[str, Any]:
        """Switch the live Nextion display to a page ID or page name."""
        try:
            result = await asyncio.to_thread(active_client.set_page, page, timeout)
            return result.to_dict()
        except _HANDLED_ERRORS as exc:
            return _error_response(exc)

    @server.tool()
    async def nextion_get_page(timeout: float = 1.0) -> dict[str, Any]:
        """Query the currently active live Nextion page ID via `sendme`."""
        try:
            page_id = await asyncio.to_thread(active_client.get_page, timeout)
            return {"ok": True, "page_id": page_id}
        except _HANDLED_ERRORS as exc:
            return _error_response(exc)

    @server.tool()
    async def nextion_read_events(limit: int = 50, clear: bool = True) -> dict[str, Any]:
        """Read buffered asynchronous Nextion serial events (touch, coordinates, sleep, raw)."""
        try:
            events = await asyncio.to_thread(active_client.read_events, limit, clear)
            return {
                "ok": True,
                "count": len(events),
                "events": [event.to_dict() for event in events],
            }
        except _HANDLED_ERRORS as exc:
            return _error_response(exc)

    @server.tool()
    async def nextion_wait_for_event(
        timeout: float = 10.0,
        event_type: str | None = None,
        page_id: int | None = None,
        component_id: int | None = None,
        consume_buffered: bool = True,
    ) -> dict[str, Any]:
        """Wait until a matching asynchronous serial event arrives or times out."""
        try:
            event = await asyncio.to_thread(
                active_client.wait_for_event,
                timeout,
                event_type,
                page_id,
                component_id,
                consume_buffered,
            )
            return {
                "ok": True,
                "matched": event is not None,
                "event": event.to_dict() if event is not None else None,
            }
        except _HANDLED_ERRORS as exc:
            return _error_response(exc)

    # ------------------------------------------------------------------
    # Script Validation & Image Asset Pipeline Tools (5)
    # ------------------------------------------------------------------

    @server.tool()
    async def nextion_rgb565(color: str | int) -> dict[str, Any]:
        """Convert between `#RRGGBB` hex color strings and Nextion 16-bit RGB565 integers."""
        try:
            if isinstance(color, bool):
                raise TypeError("color must be a '#RRGGBB' string or RGB565 integer, not bool.")
            if isinstance(color, int):
                return {"ok": True, "rgb565": color, "hex": rgb565_to_hex(color)}
            value = hex_to_rgb565(color)
            return {"ok": True, "rgb565": value, "hex": rgb565_to_hex(value)}
        except _HANDLED_ERRORS as exc:
            return _error_response(exc)

    @server.tool()
    async def nextion_validate_script(code: str) -> dict[str, Any]:
        """Statically validate Nextion Editor event script syntax before writing it."""
        try:
            result = await asyncio.to_thread(validate_nextion_script, code)
            return {"ok": True, **result.to_dict()}
        except _HANDLED_ERRORS as exc:
            return _error_response(exc)

    @server.tool()
    async def nextion_asset_prepare_image(
        source_path: str,
        width: int,
        height: int,
        output_path: str | None = None,
        fit: FitMode = "cover",
        background_hex: str = "#000000",
        image_format: ImageFormat = "PNG",
    ) -> dict[str, Any]:
        """Resize, fit, and convert an existing image file for Nextion Picture import."""
        try:
            result = await asyncio.to_thread(
                prepare_image,
                source_path,
                width,
                height,
                output_path,
                fit,
                background_hex,
                image_format,
            )
            return {"ok": True, **result.to_dict()}
        except _HANDLED_ERRORS as exc:
            return _error_response(exc)

    @server.tool()
    async def nextion_asset_generate_ui(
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
    ) -> dict[str, Any]:
        """Generate local Pillow UI assets (background, button, button_pair, card, header)."""
        try:
            result = await asyncio.to_thread(
                generate_ui_asset,
                kind,
                width,
                height,
                primary_color,
                secondary_color,
                border_color,
                text,
                text_color,
                corner_radius,
                border_width,
                output_dir,
                name,
            )
            return {"ok": True, **result.to_dict()}
        except _HANDLED_ERRORS as exc:
            return _error_response(exc)

    @server.tool()
    async def nextion_asset_generate_ai_image(
        prompt: str,
        width: int,
        height: int,
        provider: AiProvider = "auto",
        output_dir: str | None = None,
        name: str = "ai_asset",
        image_format: ImageFormat = "PNG",
    ) -> dict[str, Any]:
        """Generate a custom image via BYOK Gemini/OpenAI APIs and fit it to `width x height`."""
        try:
            result = await asyncio.to_thread(
                generate_ai_image,
                prompt,
                width,
                height,
                provider,
                output_dir,
                name,
                image_format,
            )
            return {"ok": True, **result.to_dict()}
        except _HANDLED_ERRORS as exc:
            return _error_response(exc)

    # ------------------------------------------------------------------
    # Nextion Editor UI Automation Tools (25, Windows)
    # ------------------------------------------------------------------

    @server.tool()
    async def nextion_editor_launch(
        editor_path: str | None = None,
        project_path: str | None = None,
    ) -> dict[str, Any]:
        """Launch Nextion Editor (optionally opening an `.HMI` file) and attach to it."""
        try:
            state = await asyncio.to_thread(active_editor.launch, editor_path, project_path)
            return {"ok": True, **state.to_dict()}
        except _HANDLED_ERRORS as exc:
            return _error_response(exc)

    @server.tool()
    async def nextion_editor_attach(timeout: float = 5.0) -> dict[str, Any]:
        """Attach to an already running Nextion Editor window on Windows."""
        try:
            state = await asyncio.to_thread(active_editor.attach, timeout)
            return {"ok": True, **state.to_dict()}
        except _HANDLED_ERRORS as exc:
            return _error_response(exc)

    @server.tool()
    async def nextion_editor_state() -> dict[str, Any]:
        """Return Nextion Editor attachment status, window title, and detected panel rects."""
        try:
            state = await asyncio.to_thread(active_editor.state)
            return {"ok": True, **state.to_dict()}
        except _HANDLED_ERRORS as exc:
            return _error_response(exc)

    @server.tool()
    async def nextion_editor_inspect_ui(
        panel_name: str | None = None,
        max_depth: int = 4,
    ) -> dict[str, Any]:
        """Dump MSAA UI items inside all panels or a specific panel for diagnostics/calibration."""
        try:
            info = await asyncio.to_thread(active_editor.inspect_ui, panel_name, max_depth)
            return {"ok": True, **info}
        except _HANDLED_ERRORS as exc:
            return _error_response(exc)

    @server.tool()
    async def nextion_editor_open_project(project_path: str) -> dict[str, Any]:
        """Open an existing `.HMI` project file in Nextion Editor."""
        try:
            state = await asyncio.to_thread(active_editor.open_project, project_path)
            return {"ok": True, **state.to_dict()}
        except _HANDLED_ERRORS as exc:
            return _error_response(exc)

    @server.tool()
    async def nextion_editor_new_project(
        project_path: str,
        series_index: int = 0,
        model_index: int = 0,
        direction_index: int = 1,
    ) -> dict[str, Any]:
        """Create a new `.HMI` project (`direction_index`: 0=0°, 1=90°, 2=180°, 3=270°)."""
        try:
            state = await asyncio.to_thread(
                active_editor.new_project,
                project_path,
                series_index,
                model_index,
                direction_index,
            )
            return {"ok": True, **state.to_dict()}
        except _HANDLED_ERRORS as exc:
            return _error_response(exc)

    @server.tool()
    async def nextion_editor_save_project() -> dict[str, Any]:
        """Save the currently open `.HMI` project in Nextion Editor."""
        try:
            result = await asyncio.to_thread(active_editor.save_project)
            return {"ok": True, **result}
        except _HANDLED_ERRORS as exc:
            return _error_response(exc)

    @server.tool()
    async def nextion_editor_compile(wait_seconds: float = 1.5) -> dict[str, Any]:
        """Compile the active project and parse Output panel errors and warnings."""
        try:
            result = await asyncio.to_thread(active_editor.compile, wait_seconds)
            return result.to_dict()
        except _HANDLED_ERRORS as exc:
            return _error_response(exc)

    @server.tool()
    async def nextion_editor_read_output() -> dict[str, Any]:
        """Read text currently shown in Nextion Editor's Output panel."""
        try:
            output = await asyncio.to_thread(active_editor.read_output)
            return {"ok": True, "output": output}
        except _HANDLED_ERRORS as exc:
            return _error_response(exc)

    @server.tool()
    async def nextion_editor_open_simulator() -> dict[str, Any]:
        """Launch the built-in Nextion Editor Debug simulator."""
        try:
            return await asyncio.to_thread(active_editor.open_simulator)
        except _HANDLED_ERRORS as exc:
            return _error_response(exc)

    @server.tool()
    async def nextion_editor_screenshot(
        region: str = "window",
        save_path: str | None = None,
    ) -> list[TextContent | ImageContent]:
        """Capture a PNG screenshot of the Editor window or a named panel via `PrintWindow`."""
        try:
            shot = await asyncio.to_thread(active_editor.screenshot, region, save_path)
            meta = {"ok": True, **shot.to_dict()}
            return [
                TextContent(type="text", text=json.dumps(meta)),
                Image(data=shot.png_bytes, format="png").to_image_content(),
            ]
        except _HANDLED_ERRORS as exc:
            return [TextContent(type="text", text=json.dumps(_error_response(exc)))]

    @server.tool()
    async def nextion_editor_list_components() -> dict[str, Any]:
        """List components on the current page from the Attribute selector dropdown."""
        try:
            components = await asyncio.to_thread(active_editor.list_components)
            return {"ok": True, "components": components}
        except _HANDLED_ERRORS as exc:
            return _error_response(exc)

    @server.tool()
    async def nextion_editor_select_component(name: str) -> dict[str, Any]:
        """Select a component on the active page by exact name or prefix."""
        try:
            selected = await asyncio.to_thread(active_editor.select_component, name)
            return {"ok": True, "selected": selected}
        except _HANDLED_ERRORS as exc:
            return _error_response(exc)

    @server.tool()
    async def nextion_editor_add_component(component_type: str) -> dict[str, Any]:
        """Add a widget from the Toolbox (e.g. `text`, `button`, `number`, `picture`, `slider`)."""
        try:
            result = await asyncio.to_thread(active_editor.add_component, component_type)
            return {"ok": True, **result}
        except _HANDLED_ERRORS as exc:
            return _error_response(exc)

    @server.tool()
    async def nextion_editor_delete_component(component_name: str | None = None) -> dict[str, Any]:
        """Delete the specified component (or the currently selected component)."""
        try:
            result = await asyncio.to_thread(active_editor.delete_component, component_name)
            return {"ok": True, **result}
        except _HANDLED_ERRORS as exc:
            return _error_response(exc)

    @server.tool()
    async def nextion_editor_add_page() -> dict[str, Any]:
        """Add a new page via the Page panel toolbar."""
        try:
            result = await asyncio.to_thread(active_editor.add_page)
            return {"ok": True, **result}
        except _HANDLED_ERRORS as exc:
            return _error_response(exc)

    @server.tool()
    async def nextion_editor_delete_page() -> dict[str, Any]:
        """Delete the currently selected page via the Page panel toolbar."""
        try:
            result = await asyncio.to_thread(active_editor.delete_page)
            return {"ok": True, **result}
        except _HANDLED_ERRORS as exc:
            return _error_response(exc)

    @server.tool()
    async def nextion_editor_select_page(page_index: int) -> dict[str, Any]:
        """Select a page by zero-based row index in the Page panel."""
        try:
            result = await asyncio.to_thread(active_editor.select_page, page_index)
            return {"ok": True, **result}
        except _HANDLED_ERRORS as exc:
            return _error_response(exc)

    @server.tool()
    async def nextion_editor_get_attributes(component: str | None = None) -> dict[str, Any]:
        """Read exposed attribute key/value pairs from the Attribute DataGridView."""
        try:
            entries = await asyncio.to_thread(active_editor.get_attributes, component)
            return {"ok": True, "attributes": [entry.to_dict() for entry in entries]}
        except _HANDLED_ERRORS as exc:
            return _error_response(exc)

    @server.tool()
    async def nextion_editor_set_attributes(
        attributes: dict[str, str | int],
        component: str | None = None,
    ) -> dict[str, Any]:
        """Update component attributes (auto-converts `#RRGGBB` to RGB565 on color fields)."""
        try:
            result = await asyncio.to_thread(active_editor.set_attributes, attributes, component)
            return {"ok": bool(result.get("all_verified", False)), **result}
        except _HANDLED_ERRORS as exc:
            return _error_response(exc)

    @server.tool()
    async def nextion_editor_set_event_code(
        event_tab: str,
        code: str,
        component: str | None = None,
        send_component_id: bool | None = None,
        validate: bool = True,
    ) -> dict[str, Any]:
        """Validate and paste event script code into the selected component's Event editor."""
        try:
            return await asyncio.to_thread(
                active_editor.set_event_code,
                event_tab,
                code,
                component,
                send_component_id,
                validate,
            )
        except _HANDLED_ERRORS as exc:
            return _error_response(exc)

    @server.tool()
    async def nextion_editor_get_event_code(
        event_tab: str,
        component: str | None = None,
    ) -> dict[str, Any]:
        """Read event script code from the selected component's Event tab via clipboard."""
        try:
            result = await asyncio.to_thread(active_editor.get_event_code, event_tab, component)
            return {"ok": True, **result}
        except _HANDLED_ERRORS as exc:
            return _error_response(exc)

    @server.tool()
    async def nextion_editor_import_picture(image_path: str) -> dict[str, Any]:
        """Import a PNG, BMP, or JPEG file into Nextion Editor's Picture library."""
        try:
            result = await asyncio.to_thread(active_editor.import_picture, image_path)
            return {"ok": True, **result}
        except _HANDLED_ERRORS as exc:
            return _error_response(exc)

    @server.tool()
    async def nextion_editor_click_at(
        x: int,
        y: int,
        double_click: bool = False,
    ) -> dict[str, Any]:
        """Click (or double-click) screen coordinates inside Nextion Editor as a fallback."""
        try:
            result = await asyncio.to_thread(active_editor.click_at, x, y, double_click)
            return {"ok": True, **result}
        except _HANDLED_ERRORS as exc:
            return _error_response(exc)

    @server.tool()
    async def nextion_editor_send_keys(keys: str) -> dict[str, Any]:
        """Send a key chord (e.g. `ctrl+s`, `enter`) or Unicode text to the focused control."""
        try:
            result = await asyncio.to_thread(active_editor.send_keys, keys)
            return {"ok": True, **result}
        except _HANDLED_ERRORS as exc:
            return _error_response(exc)

    return server


def main() -> None:
    """Run the unified `nextion-mcp` server over stdio."""
    load_dotenv_file()
    client = NextionClient()
    atexit.register(client.disconnect)
    server = create_server(client=client)
    logger.info("Starting nextion-mcp stdio server")
    server.run(transport="stdio")


if __name__ == "__main__":
    main()
