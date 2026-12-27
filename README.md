# nextion-mcp

[![CI](https://github.com/NumanDemirhan/nextion-mcp/actions/workflows/ci.yml/badge.svg)](https://github.com/NumanDemirhan/nextion-mcp/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/NumanDemirhan/nextion-mcp)](https://github.com/NumanDemirhan/nextion-mcp/releases)
[![PyPI](https://img.shields.io/pypi/v/nextion-mcp)](https://pypi.org/project/nextion-mcp/)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)](pyproject.toml)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)

**English** | [Türkçe](README.tr.md)

A unified **stdio** Model Context Protocol (MCP) server for:

1. **Nextion Editor UI Automation (Windows)** — Launch/attach to Nextion Editor, manage pages and components, edit attributes (with automatic `#RRGGBB` → RGB565 conversion), write/validate event scripts, import pictures, compile, parse compiler errors, open the Debug simulator, and capture live `PrintWindow` screenshots returned directly as MCP image content.
2. **Asset & Script Pipeline (Cross-platform)** — Resize/convert images, generate modern UI backgrounds/buttons/cards/button pairs locally with Pillow (zero API keys required), optionally generate custom imagery via BYOK Gemini or OpenAI APIs, and statically validate Nextion event scripts.
3. **Live Serial Display Control (Cross-platform)** — Discover COM ports, auto-detect baud rates via Nextion `connect`/`comok`, read/write live components, switch/query pages, and buffer/wait on asynchronous touch and lifecycle events.

> **Why hybrid UI automation?** Nextion Editor (`Nextion Editor.exe`) is a closed-source Windows Forms (DotNetBar) application with no official CLI or scripting API, and `.HMI` project containers use proprietary internal checksums. `nextion-mcp` combines MSAA (`oleacc.dll`), Win32 window messages, clipboard-backed event editing, `PrintWindow` visual feedback, and local/BYOK image asset tooling into a single MCP server.

---

## Requirements

- **Python** 3.10+
- **[`uv`](https://docs.astral.sh/uv/)**
- **Windows** + **Nextion Editor** (calibrated on `v1.68.2`) for `nextion_editor_*` tools
  *(Asset generation, script validation, RGB565 conversion, and live serial control work cross-platform.)*

## Installation

Run directly from [PyPI](https://pypi.org/project/nextion-mcp/) with [`uvx`](https://docs.astral.sh/uv/) (recommended):

```bash
uvx nextion-mcp
```

Or install with `pip`:

```bash
pip install nextion-mcp
```

From source:

```bash
git clone https://github.com/NumanDemirhan/nextion-mcp.git
cd nextion-mcp
uv sync
```

## Environment Variables (Optional)

Copy `.env.example` to `.env` (never commit `.env`) or export variables in your MCP client config:

| Variable | Description |
| --- | --- |
| `NEXTION_EDITOR_PATH` | Explicit path to `Nextion Editor.exe` (auto-checks standard `Program Files` paths if unset). |
| `NEXTION_ASSET_DIR` | Default output folder for generated/prepared images (defaults to a temp folder). |
| `GEMINI_API_KEY` | Optional BYOK key for `nextion_asset_generate_ai_image` (Imagen). |
| `NEXTION_GEMINI_IMAGE_MODEL` | Optional Gemini image model override (default: `imagen-3.0-generate-002`). |
| `OPENAI_API_KEY` | Optional BYOK key for `nextion_asset_generate_ai_image`. |
| `NEXTION_OPENAI_IMAGE_MODEL` | Optional OpenAI image model override (default: `gpt-image-1`). |

If no AI API key is configured, use `nextion_asset_generate_ui` for free local Pillow UI assets.

## MCP Client Configuration

Using PyPI with `uvx` (no clone required). For a local source clone, use `"command": "uv"` with `"args": ["--directory", "C:/path/to/nextion-mcp", "run", "nextion-mcp"]`.

### Antigravity (`~/.gemini/config/mcp_config.json`)

```json
{
  "mcpServers": {
    "nextion": {
      "command": "uvx",
      "args": ["nextion-mcp"]
    }
  }
}
```

### Claude Desktop (`claude_desktop_config.json`)

```json
{
  "mcpServers": {
    "nextion": {
      "command": "uvx",
      "args": ["nextion-mcp"]
    }
  }
}
```

### Cursor (`.cursor/mcp.json`)

```json
{
  "mcpServers": {
    "nextion": {
      "command": "uvx",
      "args": ["nextion-mcp"]
    }
  }
}
```

---

## Tool Reference (42 Tools)

### Nextion Editor Automation (25 Tools — Windows)

| Tool | Description |
| --- | --- |
| `nextion_editor_launch` | Launch Nextion Editor (optionally with an `.HMI` file) and attach. |
| `nextion_editor_attach` | Attach to an already running Nextion Editor window. |
| `nextion_editor_state` | Return attachment status, window title, and detected panel rectangles. |
| `nextion_editor_inspect_ui` | Dump MSAA items for all panels or a single panel (diagnostics / calibration). |
| `nextion_editor_open_project` | Open an existing `.HMI` project file. |
| `nextion_editor_new_project` | Create a new `.HMI` project via New File & Device Setting dialogs. |
| `nextion_editor_save_project` | Save the active project. |
| `nextion_editor_compile` | Compile the active project and return parsed errors and warnings. |
| `nextion_editor_read_output` | Read raw text from the `Output` panel (`RichEdit20W`). |
| `nextion_editor_open_simulator` | Open Nextion Editor's built-in Debug simulator. |
| `nextion_editor_screenshot` | Capture the window or a named panel via `PrintWindow` (returns JSON + PNG image). |
| `nextion_editor_list_components` | List components on the active page from the `Attribute` selector dropdown. |
| `nextion_editor_select_component` | Select a component by exact name or prefix. |
| `nextion_editor_add_component` | Add a widget from the `Toolbox` (e.g. `text`, `button`, `number`, `picture`, `slider`). |
| `nextion_editor_delete_component` | Delete the specified or currently selected component. |
| `nextion_editor_add_page` | Add a new page via the `Page` toolbar. |
| `nextion_editor_delete_page` | Delete the currently selected page. |
| `nextion_editor_select_page` | Select a page by zero-based row index. |
| `nextion_editor_get_attributes` | Read exposed attribute rows from `Attribute/DataGridView`. |
| `nextion_editor_set_attributes` | Set attributes (`#RRGGBB` auto-converts to RGB565 on color properties). |
| `nextion_editor_set_event_code` | Statically validate and paste event script into the selected Event tab. |
| `nextion_editor_get_event_code` | Read event script from an Event tab via clipboard. |
| `nextion_editor_import_picture` | Import a PNG, BMP, or JPEG into the `Picture` library and infer its Picture ID. |
| `nextion_editor_click_at` | Fallback coordinate click/double-click inside Nextion Editor. |
| `nextion_editor_send_keys` | Fallback key chord (`ctrl+s`, `enter`, etc.) or Unicode text sender. |

### Assets & Script Helpers (5 Tools — Cross-Platform)

| Tool | Description |
| --- | --- |
| `nextion_rgb565` | Convert `#RRGGBB` ↔ 16-bit Nextion RGB565 integer. |
| `nextion_validate_script` | Check Nextion event scripts for unclosed quotes/braces, invalid escapes, semicolons, float literals, etc. |
| `nextion_asset_prepare_image` | Resize (`cover`/`contain`/`stretch`) and convert PNG/BMP/JPEG images to exact pixel dimensions. |
| `nextion_asset_generate_ui` | Generate procedural UI assets (`background`, `button`, `button_pair`, `card`, `header`) locally with Pillow. |
| `nextion_asset_generate_ai_image` | Generate custom imagery via BYOK Gemini or OpenAI APIs and fit to target dimensions. |

### Live Serial Display Control (12 Tools — Cross-Platform)

| Tool | Description |
| --- | --- |
| `nextion_list_ports` | List available serial (COM) ports. |
| `nextion_detect_baud` | Auto-detect baud rate via `connect` / `comok` handshake. |
| `nextion_connect` | Connect to a display (auto-baud if `baudrate` is omitted). |
| `nextion_disconnect` | Close the active serial connection and stop the reader thread. |
| `nextion_status` | Return connection status, device info, and buffered event count. |
| `nextion_send_command` | Send a raw Nextion command with optional ACK wait. |
| `nextion_set_component` | Set a live component property (e.g. `t0.txt="Ready"`). |
| `nextion_get_value` | Query a live string or signed 32-bit integer value via `get`. |
| `nextion_set_page` | Switch the live display page (`page`). |
| `nextion_get_page` | Query the active live page ID (`sendme`). |
| `nextion_read_events` | Read buffered asynchronous events (touch, coordinates, sleep/wake, raw). |
| `nextion_wait_for_event` | Wait for an event matching optional type/page/component filters. |

---

## Notes & Troubleshooting

- **Owner-drawn controls & Editor versions**: Nextion Editor `1.68.2` uses custom DevComponents DotNetBar controls. Toolbars, tabs, dialogs, `Output` (`RichEdit20W`), `Attribute` dropdown (`ComboBox`), and `PrintWindow` screenshots are directly accessible; custom-drawn rows inside `Toolbox`, `Page`, `Attribute/DataGridView`, or `Event` code panes may vary across versions or DPI scales. Use `nextion_editor_screenshot` + `nextion_editor_click_at`/`nextion_editor_send_keys` as visual fallbacks when needed (or add a custom `EditorProfile` in `src/nextion_mcp/editor/controller.py`).
- **Serial `bkcmd` mode**: Nextion defaults to `bkcmd=2` (errors only). Send `bkcmd=3` if you want explicit `0x01` ACKs for every command; `ack_received: false` is normal under `bkcmd=0` or `2`.
- **Encoding (Turkish / extended Latin)**: Default is `utf-8`. Set `encoding="cp1254"` (or another codec matching your Nextion font) when needed.
- **Safety**: Back up `.HMI` files before automating bulk edits, run only with trusted AI clients (editor tools drive local desktop UI and clipboard), and never commit `.env`.

## Development

```bash
uv run ruff check src tests
uv run pytest --cov=nextion_mcp --cov-report=term-missing
```

## Trademark & Non-Affiliation Disclaimer

`nextion-mcp` is an independent, unofficial open-source project and is not affiliated with, endorsed by, or sponsored by ITEAD Studio or Nextion. "Nextion" and all other product names and trademarks are the property of their respective owners.

## License

[MIT](LICENSE)
