"""Unit and end-to-end stdio JSON-RPC tests for the unified `nextion-mcp` server."""

from __future__ import annotations

import json
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

import pytest
from PIL import Image

from nextion_mcp import __version__
from nextion_mcp.editor.controller import NextionEditorController
from nextion_mcp.protocol import TERMINATOR
from nextion_mcp.server import create_server, load_dotenv_file
from tests.test_client import FakeNextionDevice, _make_client
from tests.test_editor import FakeEditorBackend

EXPECTED_SERIAL_TOOLS = {
    "nextion_list_ports",
    "nextion_detect_baud",
    "nextion_connect",
    "nextion_disconnect",
    "nextion_status",
    "nextion_send_command",
    "nextion_set_component",
    "nextion_get_value",
    "nextion_set_page",
    "nextion_get_page",
    "nextion_read_events",
    "nextion_wait_for_event",
}
EXPECTED_ASSET_SCRIPT_TOOLS = {
    "nextion_rgb565",
    "nextion_validate_script",
    "nextion_asset_prepare_image",
    "nextion_asset_generate_ui",
    "nextion_asset_generate_ai_image",
}
EXPECTED_EDITOR_TOOLS = {
    "nextion_editor_launch",
    "nextion_editor_attach",
    "nextion_editor_state",
    "nextion_editor_inspect_ui",
    "nextion_editor_open_project",
    "nextion_editor_new_project",
    "nextion_editor_save_project",
    "nextion_editor_compile",
    "nextion_editor_read_output",
    "nextion_editor_open_simulator",
    "nextion_editor_screenshot",
    "nextion_editor_list_components",
    "nextion_editor_select_component",
    "nextion_editor_add_component",
    "nextion_editor_delete_component",
    "nextion_editor_add_page",
    "nextion_editor_delete_page",
    "nextion_editor_select_page",
    "nextion_editor_get_attributes",
    "nextion_editor_set_attributes",
    "nextion_editor_set_event_code",
    "nextion_editor_get_event_code",
    "nextion_editor_import_picture",
    "nextion_editor_click_at",
    "nextion_editor_send_keys",
}
EXPECTED_TOOLS = EXPECTED_SERIAL_TOOLS | EXPECTED_ASSET_SCRIPT_TOOLS | EXPECTED_EDITOR_TOOLS


async def _call(server: Any, name: str, args: dict[str, Any] | None = None) -> dict[str, Any]:
    result = await server.call_tool(name, args or {})
    assert result.is_error is False
    data = result.structured_content
    assert isinstance(data, dict)
    return data


@pytest.mark.asyncio
async def test_all_42_tools_registered_and_serial_happy_path() -> None:
    device = FakeNextionDevice(baudrate=115200, bkcmd=3)
    client = _make_client(device)
    editor = NextionEditorController(FakeEditorBackend())
    server = create_server(client=client, editor=editor)

    tools = await server.list_tools()
    assert len(tools) == 42
    assert {tool.name for tool in tools} == EXPECTED_TOOLS

    try:
        ports_res = await _call(server, "nextion_list_ports")
        assert ports_res["ok"] is True and ports_res["ports"][0]["device"] == "COM3"

        detect_res = await _call(
            server,
            "nextion_detect_baud",
            {"port": "COM3", "per_baud_timeout": 0.1},
        )
        assert detect_res["ok"] is True and detect_res["baudrate"] == 115200

        conn_res = await _call(server, "nextion_connect", {"port": "COM3"})
        assert conn_res["ok"] is True and conn_res["connected"] is True

        status_res = await _call(server, "nextion_status")
        assert status_res["ok"] is True and status_res["baudrate"] == 115200

        cmd_res = await _call(server, "nextion_send_command", {"command": "bkcmd=3"})
        assert cmd_res["ok"] is True and cmd_res["ack_received"] is True

        assert (
            await _call(
                server,
                "nextion_set_component",
                {"component": "t0", "attribute": "txt", "value": "Test"},
            )
        )["ok"] is True
        get_res = await _call(server, "nextion_get_value", {"target": "t0.txt"})
        assert get_res["ok"] is True and get_res["value"] == "Test"

        assert (await _call(server, "nextion_set_page", {"page": 3}))["ok"] is True
        assert (await _call(server, "nextion_get_page")) == {"ok": True, "page_id": 3}

        device.last_open_ports[-1].push_rx(bytes([0x65, 3, 1, 1]) + TERMINATOR)
        wait_res = await _call(
            server,
            "nextion_wait_for_event",
            {"timeout": 1.0, "event_type": "touch_event", "page_id": 3, "component_id": 1},
        )
        assert wait_res["matched"] is True and wait_res["event"]["action"] == "press"
        assert (await _call(server, "nextion_read_events"))["count"] == 0
        assert (await _call(server, "nextion_disconnect")) == {"ok": True, "connected": False}
    finally:
        client.disconnect()


@pytest.mark.asyncio
async def test_asset_script_and_editor_tools(tmp_path: Path) -> None:
    editor_backend = FakeEditorBackend()
    server = create_server(
        client=_make_client(FakeNextionDevice()),
        editor=NextionEditorController(editor_backend),
    )

    # Color & script tools
    c1 = await _call(server, "nextion_rgb565", {"color": "#FF0000"})
    assert c1 == {"ok": True, "rgb565": 0xF800, "hex": "#FF0000"}
    c2 = await _call(server, "nextion_rgb565", {"color": 0x07E0})
    assert c2 == {"ok": True, "rgb565": 0x07E0, "hex": "#00FF00"}

    val_res = await _call(server, "nextion_validate_script", {"code": "page 1"})
    assert val_res["ok"] is True and val_res["valid"] is True

    # Local Pillow asset generation & prepare
    gen_res = await _call(
        server,
        "nextion_asset_generate_ui",
        {
            "kind": "button_pair",
            "width": 120,
            "height": 48,
            "text": "OK",
            "output_dir": str(tmp_path),
            "name": "ok_btn",
        },
    )
    assert gen_res["ok"] is True and Path(gen_res["path"]).is_file()
    src_img = tmp_path / "src.png"
    Image.new("RGB", (64, 64), "#123456").save(src_img)
    prep_res = await _call(
        server,
        "nextion_asset_prepare_image",
        {
            "source_path": str(src_img),
            "width": 32,
            "height": 32,
            "output_path": str(tmp_path / "resized.png"),
        },
    )
    assert prep_res["ok"] is True and prep_res["width"] == 32

    # Editor attach, screenshot (TextContent + ImageContent), attrs, event, compile, import
    assert (await _call(server, "nextion_editor_attach"))["attached"] is True
    assert (await _call(server, "nextion_editor_state"))["running"] is True

    shot_call = await server.call_tool("nextion_editor_screenshot", {"region": "canvas"})
    assert shot_call.is_error is False
    assert len(shot_call.content) == 2
    assert shot_call.content[1].type == "image"
    assert shot_call.content[1].mime_type == "image/png"
    shot_meta = json.loads(shot_call.content[0].text)
    assert shot_meta["ok"] is True and shot_meta["region"] == "canvas"

    attr_res = await _call(
        server,
        "nextion_editor_set_attributes",
        {"component": "t0", "attributes": {"txt": "Live", "bco": "#0000FF"}},
    )
    assert attr_res["ok"] is True and attr_res["applied"]["bco"] == str(0x001F)

    ev_res = await _call(
        server,
        "nextion_editor_set_event_code",
        {"event_tab": "touch_press", "code": "page 1", "component": "b0"},
    )
    assert ev_res["ok"] is True

    comp_res = await _call(server, "nextion_editor_compile", {"wait_seconds": 0.1})
    assert comp_res["ok"] is True

    imp_res = await _call(server, "nextion_editor_import_picture", {"image_path": str(src_img)})
    assert imp_res["ok"] is True and imp_res["picture_id"] == 1

    proj = tmp_path / "demo.HMI"
    proj.write_bytes(b"hmi")
    assert (await _call(server, "nextion_editor_launch"))["attached"] is True
    assert (await _call(server, "nextion_editor_inspect_ui"))["ok"] is True
    assert (await _call(server, "nextion_editor_open_project", {"project_path": str(proj)}))["ok"]
    assert (await _call(server, "nextion_editor_new_project", {"project_path": str(proj)}))["ok"]
    assert (await _call(server, "nextion_editor_save_project"))["ok"] is True
    assert (await _call(server, "nextion_editor_read_output"))["ok"] is True
    assert (await _call(server, "nextion_editor_open_simulator"))["ok"] is True
    assert (await _call(server, "nextion_editor_list_components"))["ok"] is True
    assert (await _call(server, "nextion_editor_select_component", {"name": "t0"}))["ok"] is True
    assert (await _call(server, "nextion_editor_add_component", {"component_type": "btn"}))["ok"]
    assert (await _call(server, "nextion_editor_add_page"))["ok"] is True
    assert (await _call(server, "nextion_editor_select_page", {"page_index": 0}))["ok"] is True
    assert (await _call(server, "nextion_editor_delete_page"))["ok"] is True
    assert (await _call(server, "nextion_editor_get_attributes", {"component": "t0"}))["ok"]
    assert (
        await _call(
            server,
            "nextion_editor_get_event_code",
            {"event_tab": "touch_press", "component": "b0"},
        )
    )["ok"] is True
    assert (await _call(server, "nextion_editor_delete_component", {"component_name": "b0"}))["ok"]
    assert (await _call(server, "nextion_editor_click_at", {"x": 10, "y": 20}))["ok"] is True
    assert (await _call(server, "nextion_editor_send_keys", {"keys": "ctrl+s"}))["ok"] is True
    ai_missing = await _call(
        server,
        "nextion_asset_generate_ai_image",
        {"prompt": "bg", "width": 64, "height": 64},
    )
    assert ai_missing["ok"] is False


@pytest.mark.asyncio
async def test_server_returns_clean_error_dicts() -> None:
    server = create_server(
        client=_make_client(FakeNextionDevice()),
        editor=NextionEditorController(FakeEditorBackend()),
    )

    assert (await _call(server, "nextion_send_command", {"command": "page 0"}))["ok"] is False
    assert (await _call(server, "nextion_set_page", {"page": -1}))["ok"] is False
    assert (await _call(server, "nextion_get_value", {"target": "bad;cmd"}))["ok"] is False
    assert (await _call(server, "nextion_editor_save_project"))["ok"] is False
    bad_shot = await server.call_tool("nextion_editor_screenshot", {"region": "invalid"})
    assert json.loads(bad_shot.content[0].text)["ok"] is False


def test_stdio_jsonrpc_smoke() -> None:
    repo_root = Path(__file__).resolve().parent.parent
    init_req = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2024-11-05",
            "capabilities": {},
            "clientInfo": {"name": "pytest-smoke", "version": "0.1.0"},
        },
    }
    initialized_notif = {"jsonrpc": "2.0", "method": "notifications/initialized"}
    list_req = {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}

    with subprocess.Popen(
        [sys.executable, "-m", "nextion_mcp.server"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        cwd=repo_root,
    ) as proc:
        assert proc.stdin is not None and proc.stdout is not None and proc.stderr is not None
        watchdog = threading.Timer(15.0, proc.kill)
        watchdog.start()
        try:
            proc.stdin.write(json.dumps(init_req) + "\n")
            proc.stdin.flush()
            init_line = proc.stdout.readline().strip()
            assert init_line, "Missing initialize response from stdio server"

            proc.stdin.write(json.dumps(initialized_notif) + "\n")
            proc.stdin.write(json.dumps(list_req) + "\n")
            proc.stdin.flush()
            list_line = proc.stdout.readline().strip()
            assert list_line, "Missing tools/list response from stdio server"

            proc.stdin.close()
            stderr = proc.stderr.read()
            returncode = proc.wait(timeout=15)
        finally:
            watchdog.cancel()
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)

    assert returncode == 0, f"stderr: {stderr}"

    init_msg = json.loads(init_line)
    list_msg = json.loads(list_line)
    assert init_msg["id"] == 1
    assert init_msg["result"]["serverInfo"]["name"] == "nextion-mcp"
    assert init_msg["result"]["serverInfo"]["version"] == __version__
    assert list_msg["id"] == 2
    tool_names = {tool["name"] for tool in list_msg["result"]["tools"]}
    assert tool_names == EXPECTED_TOOLS


@pytest.mark.asyncio
async def test_server_surfaces_unverified_attrs_sim_failure_and_dotenv(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    backend = FakeEditorBackend()
    backend.attach()
    backend.expose_grid_rows = False
    backend.output_text = "Error:Page:page0 Fail:t0.font\nError:Compile failed! 1 Errors, 0 Warnings,"
    server = create_server(
        client=_make_client(FakeNextionDevice()),
        editor=NextionEditorController(backend),
    )

    attr_res = await _call(server, "nextion_editor_set_attributes", {"attributes": {"txt": "X"}})
    assert attr_res["ok"] is False and attr_res["all_verified"] is False

    sim_res = await _call(server, "nextion_editor_open_simulator")
    assert sim_res["ok"] is False and sim_res["simulator_triggered"] is False

    env_file = tmp_path / ".env"
    env_file.write_text(
        '# comment\nNEXTION_TEST_NEW="hello"\nNEXTION_TEST_EXISTING=override\n',
        encoding="utf-8",
    )
    monkeypatch.delenv("NEXTION_TEST_NEW", raising=False)
    monkeypatch.setenv("NEXTION_TEST_EXISTING", "original")
    load_dotenv_file(env_file)
    import os

    assert os.environ["NEXTION_TEST_NEW"] == "hello"
    assert os.environ["NEXTION_TEST_EXISTING"] == "original"
