"""Platform-independent DTOs, exceptions, and backend protocol for Nextion Editor."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol


class EditorError(Exception):
    """Base exception for Nextion Editor automation errors."""


class EditorNotRunningError(EditorError):
    """Raised when an operation requires a running or attached Nextion Editor window."""


class EditorPlatformError(EditorError):
    """Raised when Windows UI automation is requested on an unsupported platform."""


@dataclass(frozen=True)
class PanelRect:
    """Screen rectangle of a named Nextion Editor panel or window."""

    name: str
    hwnd: int
    x: int
    y: int
    width: int
    height: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "hwnd": self.hwnd,
            "x": self.x,
            "y": self.y,
            "width": self.width,
            "height": self.height,
        }


@dataclass(frozen=True)
class AccessibleItem:
    """Single item exposed via MSAA / UI Automation inside an Editor panel."""

    name: str
    value: str
    role: str
    x: int
    y: int
    width: int
    height: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "value": self.value,
            "role": self.role,
            "x": self.x,
            "y": self.y,
            "width": self.width,
            "height": self.height,
        }


@dataclass(frozen=True)
class EditorState:
    """Current attachment and panel snapshot for Nextion Editor."""

    running: bool
    attached: bool
    pid: int | None
    window_title: str | None
    project_path: str | None
    editor_path: str | None
    panels: tuple[PanelRect, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "running": self.running,
            "attached": self.attached,
            "pid": self.pid,
            "window_title": self.window_title,
            "project_path": self.project_path,
            "editor_path": self.editor_path,
            "panels": [panel.to_dict() for panel in self.panels],
        }


@dataclass(frozen=True)
class CompileResult:
    """Parsed compilation outcome from Nextion Editor's Output panel."""

    ok: bool
    output: str
    errors: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "output": self.output,
            "errors": list(self.errors),
            "warnings": list(self.warnings),
        }


@dataclass(frozen=True)
class AttributeEntry:
    """Single attribute key/value entry from the Attribute inspector."""

    name: str
    value: str

    def to_dict(self) -> dict[str, Any]:
        return {"name": self.name, "value": self.value}


@dataclass(frozen=True)
class ScreenshotResult:
    """Captured PNG screenshot of the Editor window or design canvas."""

    width: int
    height: int
    region: str
    png_bytes: bytes
    saved_path: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "width": self.width,
            "height": self.height,
            "region": self.region,
            "size_bytes": len(self.png_bytes),
            "saved_path": self.saved_path,
        }


class EditorBackend(Protocol):
    """Low-level window, MSAA, Win32, clipboard, and capture primitives."""

    def launch(self, editor_path: str | None = None, project_path: str | None = None) -> EditorState: ...

    def attach(self, timeout: float = 5.0) -> EditorState: ...

    def is_attached(self) -> bool: ...

    def get_state(self) -> EditorState: ...

    def get_panel_rect(self, panel_name: str) -> PanelRect | None: ...

    def list_accessible_items(
        self,
        panel_name: str,
        max_depth: int = 4,
    ) -> list[AccessibleItem]: ...

    def click_point(self, x: int, y: int) -> None: ...

    def double_click_point(self, x: int, y: int) -> None: ...

    def click_accessible_item(self, panel_name: str, item_name: str) -> bool: ...

    def send_keys(self, keys: str) -> None: ...

    def set_clipboard(self, text: str) -> None: ...

    def get_clipboard(self) -> str: ...

    def read_window_text(self, panel_name: str, class_contains: str | None = None) -> str: ...

    def get_combobox_items(self, panel_name: str) -> list[str]: ...

    def select_combobox_item(self, panel_name: str, item_text: str) -> bool: ...

    def capture_region(self, rect: PanelRect, region_name: str) -> ScreenshotResult: ...

    def wait_for_dialog(
        self,
        title_contains: str | None = None,
        timeout: float = 5.0,
    ) -> PanelRect | None: ...

    def submit_file_dialog(self, file_path: str, timeout: float = 5.0) -> bool: ...

    def close_dialog(self, dialog: PanelRect, button_text: str | None = None) -> bool: ...
