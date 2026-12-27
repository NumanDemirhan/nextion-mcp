"""High-level Nextion Editor workflows built on top of `EditorBackend`."""

from __future__ import annotations

import re
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from nextion_mcp.assets import hex_to_rgb565
from nextion_mcp.editor.backend import (
    AttributeEntry,
    CompileResult,
    EditorBackend,
    EditorError,
    EditorNotRunningError,
    EditorState,
    PanelRect,
    ScreenshotResult,
)
from nextion_mcp.script_validator import validate_nextion_script

ALLOWED_PICTURE_EXTENSIONS = frozenset({".png", ".bmp", ".jpg", ".jpeg"})
SCREENSHOT_REGION_MAP: dict[str, str] = {
    "window": "window",
    "canvas": "superTabControl1",
    "toolbox": "Toolbox",
    "picture": "Picture",
    "page": "Page",
    "attribute": "Attribute",
    "event": "Event",
    "output": "Output",
}
_HEX_COLOR_RE = re.compile(r"^#?[0-9A-Fa-f]{6}$")
_ZERO_ERRORS_RE = re.compile(r"\b0\s+error", re.IGNORECASE)
_COMPILE_FAILED_SUMMARY_RE = re.compile(r"compile\s+failed!", re.IGNORECASE)
_LEGACY_TAB_FALLBACK: dict[str, str] = {
    "Preinitialize Event": "TabItem0",
    "Postinitialize Event": "TabItem1",
    "Touch Press Event": "TabItem2",
    "Touch Release Event": "TabItem3",
    "Touch Move Event": "TabItem4",
    "Page Exit Event": "superTabItem5",
    "Timer Event": "TabItem0",
}


@dataclass(frozen=True)
class EditorProfile:
    """Version-specific UI control mappings for Nextion Editor (default: v1.68.x)."""

    version: str = "1.68.x"
    toolbox_widgets: tuple[str, ...] = (
        "text",
        "scrolling_text",
        "number",
        "xfloat",
        "button",
        "progress_bar",
        "picture",
        "crop",
        "hotspot",
        "touchcap",
        "gauge",
        "waveform",
        "slider",
        "timer",
        "variable",
        "dual_state_button",
        "checkbox",
        "radio",
        "qrcode",
    )
    toolbox_aliases: dict[str, str] = field(
        default_factory=lambda: {
            "txt": "text",
            "scrolling text": "scrolling_text",
            "btn": "button",
            "num": "number",
            "pic": "picture",
            "progbar": "progress_bar",
            "progress bar": "progress_bar",
            "var": "variable",
            "dsbutton": "dual_state_button",
            "dual-state button": "dual_state_button",
            "dual state button": "dual_state_button",
            "touch cap": "touchcap",
            "qr": "qrcode",
        }
    )
    toolbox_row_height: int = 24
    page_row_height: int = 22
    event_tab_aliases: dict[str, str] = field(
        default_factory=lambda: {
            "preinitialize": "Preinitialize Event",
            "preinit": "Preinitialize Event",
            "postinitialize": "Postinitialize Event",
            "postinit": "Postinitialize Event",
            "touch_press": "Touch Press Event",
            "touch press": "Touch Press Event",
            "press": "Touch Press Event",
            "touch_release": "Touch Release Event",
            "touch release": "Touch Release Event",
            "release": "Touch Release Event",
            "touch_move": "Touch Move Event",
            "touch move": "Touch Move Event",
            "move": "Touch Move Event",
            "page_exit": "Page Exit Event",
            "exit": "Page Exit Event",
            "timer": "Timer Event",
        }
    )
    color_attributes: frozenset[str] = frozenset(
        {"bco", "bco0", "bco1", "bco2", "pco", "pco0", "pco1", "pco2"}
    )


def _parse_compile_output(output: str) -> CompileResult:
    lines = [line.strip() for line in output.splitlines() if line.strip()]
    errors: list[str] = []
    warnings: list[str] = []
    summary_failure: str | None = None
    for line in lines:
        lower = line.lower()
        if "error" in lower and not _ZERO_ERRORS_RE.search(line):
            if _COMPILE_FAILED_SUMMARY_RE.search(line):
                summary_failure = line
            else:
                errors.append(line)
        elif "warning" in lower and not re.search(r"\b0\s+warning", lower):
            warnings.append(line)
    if summary_failure is not None and not errors:
        errors.append(summary_failure)
    return CompileResult(
        ok=(not errors and summary_failure is None),
        output=output,
        errors=tuple(errors),
        warnings=tuple(warnings),
    )


class NextionEditorController:
    """High-level orchestration layer for Nextion Editor UI automation."""

    def __init__(
        self,
        backend: EditorBackend,
        profile: EditorProfile | None = None,
    ) -> None:
        self._backend = backend
        self._profile = profile if profile is not None else EditorProfile()

    @property
    def profile(self) -> EditorProfile:
        return self._profile

    def _require_attached(self) -> None:
        if not self._backend.is_attached():
            raise EditorNotRunningError(
                "Nextion Editor is not attached. Call launch() or attach() first."
            )

    @contextmanager
    def _preserve_clipboard(self) -> Iterator[None]:
        saved: str | None = None
        try:
            saved = self._backend.get_clipboard()
        except EditorError:
            saved = None
        try:
            yield
        finally:
            if saved is not None:
                try:
                    self._backend.set_clipboard(saved)
                except EditorError:
                    pass

    def _normalize_widget(self, component_type: str) -> str:
        raw = component_type.strip().lower()
        canonical = self._profile.toolbox_aliases.get(raw, raw.replace(" ", "_").replace("-", "_"))
        if canonical not in self._profile.toolbox_widgets:
            allowed = ", ".join(self._profile.toolbox_widgets)
            raise ValueError(
                f"Unknown component type {component_type!r}. Supported types: {allowed}"
            )
        return canonical

    def _resolve_event_tab(self, event_tab: str) -> str:
        raw = event_tab.strip()
        if not raw:
            raise ValueError("event_tab must be a non-empty string.")
        return self._profile.event_tab_aliases.get(raw.lower(), raw)

    def _select_event_tab(self, event_tab: str) -> str:
        tab_name = self._resolve_event_tab(event_tab)
        if self._backend.click_accessible_item("Event/tabs", tab_name):
            return tab_name
        fallback = _LEGACY_TAB_FALLBACK.get(tab_name)
        if fallback and self._backend.click_accessible_item("Event/tabs", fallback):
            return fallback
        raise EditorError(f"Could not select event tab {event_tab!r} ({tab_name}).")

    def _read_picture_count(self) -> int | None:
        items = self._backend.list_accessible_items("Picture/bar1", max_depth=3)
        for item in items:
            if item.name.strip().isdigit():
                return int(item.name.strip())
        return None

    def launch(
        self,
        editor_path: str | None = None,
        project_path: str | None = None,
    ) -> EditorState:
        return self._backend.launch(editor_path=editor_path, project_path=project_path)

    def attach(self, timeout: float = 5.0) -> EditorState:
        if isinstance(timeout, bool) or timeout <= 0:
            raise ValueError("timeout must be a positive number of seconds.")
        return self._backend.attach(timeout=timeout)

    def state(self) -> EditorState:
        return self._backend.get_state()

    def inspect_ui(
        self,
        panel_name: str | None = None,
        max_depth: int = 4,
    ) -> dict[str, Any]:
        self._require_attached()
        if isinstance(max_depth, bool) or max_depth < 1 or max_depth > 8:
            raise ValueError("max_depth must be an integer between 1 and 8.")
        if panel_name is not None and panel_name.strip():
            target = panel_name.strip()
            rect = self._backend.get_panel_rect(target)
            items = self._backend.list_accessible_items(target, max_depth=max_depth)
            return {
                "panel": target,
                "rect": rect.to_dict() if rect else None,
                "items": [item.to_dict() for item in items],
            }
        current = self._backend.get_state()
        summary: dict[str, Any] = {}
        for panel in current.panels:
            items = self._backend.list_accessible_items(panel.name, max_depth=max_depth)
            summary[panel.name] = {
                "rect": panel.to_dict(),
                "item_count": len(items),
                "sample_items": [item.to_dict() for item in items[:25]],
            }
        return {"window_title": current.window_title, "panels": summary}

    def open_project(self, project_path: str) -> EditorState:
        self._require_attached()
        path = Path(project_path)
        if not path.is_file():
            raise FileNotFoundError(f"HMI project file not found: {project_path}")
        if not self._backend.click_accessible_item("main_toolbar", "Open"):
            raise EditorError("Could not click toolbar 'Open' button.")
        if not self._backend.submit_file_dialog(str(path.resolve()), timeout=5.0):
            raise EditorError("Failed to submit Open File dialog.")
        time.sleep(0.5)
        return self._backend.get_state()

    def new_project(
        self,
        project_path: str,
        series_index: int = 0,
        model_index: int = 0,
        direction_index: int = 1,
    ) -> EditorState:
        self._require_attached()
        if isinstance(series_index, bool) or series_index < 0:
            raise ValueError("series_index must be a non-negative integer.")
        if isinstance(model_index, bool) or model_index < 0:
            raise ValueError("model_index must be a non-negative integer.")
        if isinstance(direction_index, bool) or direction_index not in (0, 1, 2, 3):
            raise ValueError("direction_index must be 0 (0°), 1 (90°), 2 (180°), or 3 (270°).")
        target = Path(project_path).resolve()
        if not self._backend.click_accessible_item("main_toolbar", "New"):
            raise EditorError("Could not click toolbar 'New' button.")
        if not self._backend.submit_file_dialog(str(target), timeout=5.0):
            raise EditorError("Failed to submit New Project Save dialog.")

        configure_fn = getattr(self._backend, "configure_new_project_dialog", None)
        if callable(configure_fn):
            if not configure_fn(
                series_index=series_index,
                model_index=model_index,
                direction_index=direction_index,
                timeout=5.0,
            ):
                raise EditorError("Failed to complete the 'Setting' new project dialog.")
            time.sleep(0.5)
            return self._backend.get_state()

        setting_dlg = self._backend.wait_for_dialog("Setting", timeout=5.0)
        if setting_dlg is not None:
            self._backend.close_dialog(setting_dlg, button_text="OK")
            time.sleep(0.4)
        return self._backend.get_state()

    def save_project(self) -> dict[str, Any]:
        self._require_attached()
        if not self._backend.click_accessible_item("main_toolbar", "Save"):
            raise EditorError("Could not click toolbar 'Save' button.")
        time.sleep(0.25)
        return {"saved": True}

    def compile(self, wait_seconds: float = 1.5) -> CompileResult:
        self._require_attached()
        if isinstance(wait_seconds, bool) or wait_seconds < 0.1 or wait_seconds > 30.0:
            raise ValueError("wait_seconds must be between 0.1 and 30.0.")
        if not self._backend.click_accessible_item("main_toolbar", "Compile"):
            raise EditorError("Could not click toolbar 'Compile' button.")
        time.sleep(wait_seconds)
        output = self.read_output()
        return _parse_compile_output(output)

    def read_output(self) -> str:
        self._require_attached()
        return self._backend.read_window_text("Output/RichEdit", class_contains="RICHEDIT")

    def open_simulator(self) -> dict[str, Any]:
        self._require_attached()
        if not self._backend.click_accessible_item("main_toolbar", "Debug"):
            raise EditorError("Could not click toolbar 'Debug' button.")
        dlg = self._backend.wait_for_dialog(timeout=2.0)
        if dlg is not None:
            return {"ok": True, "simulator_triggered": True, "simulator_window": dlg.name}
        parsed = _parse_compile_output(self.read_output())
        if not parsed.ok:
            return {
                "ok": False,
                "simulator_triggered": False,
                "error": "Simulator did not open because compilation failed.",
                "compile_errors": list(parsed.errors),
            }
        return {"ok": True, "simulator_triggered": True, "simulator_window": None}

    def screenshot(
        self,
        region: str = "window",
        save_path: str | None = None,
    ) -> ScreenshotResult:
        self._require_attached()
        key = region.strip().lower()
        panel_name = SCREENSHOT_REGION_MAP.get(key)
        if panel_name is None:
            allowed = ", ".join(SCREENSHOT_REGION_MAP)
            raise ValueError(f"Unsupported screenshot region {region!r}. Allowed: {allowed}")
        rect = self._backend.get_panel_rect(panel_name)
        if rect is None:
            raise EditorError(f"Editor region {region!r} ({panel_name}) is not available.")
        shot = self._backend.capture_region(rect, region_name=key)
        if save_path is not None and save_path.strip():
            dest = Path(save_path.strip())
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(shot.png_bytes)
            return ScreenshotResult(
                width=shot.width,
                height=shot.height,
                region=shot.region,
                png_bytes=shot.png_bytes,
                saved_path=str(dest),
            )
        return shot

    def list_components(self) -> list[str]:
        self._require_attached()
        items = self._backend.get_combobox_items("Attribute/ComboBox")
        return [item for item in items if item.strip()]

    def select_component(self, name: str) -> str:
        self._require_attached()
        target = name.strip()
        if not target:
            raise ValueError("Component name must be non-empty.")
        items = self.list_components()
        chosen = next(
            (item for item in items if item.strip().lower() == target.lower()),
            None,
        )
        if chosen is None:
            chosen = next(
                (item for item in items if item.strip().lower().startswith(target.lower())),
                None,
            )
        if chosen is None:
            raise EditorError(f"Component {name!r} not found. Available: {items}")
        if not self._backend.select_combobox_item("Attribute/ComboBox", chosen):
            raise EditorError(f"Failed to select component {chosen!r}.")
        time.sleep(0.1)
        return chosen

    def add_component(self, component_type: str) -> dict[str, Any]:
        self._require_attached()
        canonical = self._normalize_widget(component_type)
        before = set(self.list_components())

        label_guess = canonical.replace("_", " ").title()
        clicked = self._backend.click_accessible_item("Toolbox", label_guess)
        if not clicked:
            tb_rect = self._backend.get_panel_rect("Toolbox")
            if tb_rect is None:
                raise EditorError("Toolbox panel not found.")
            row_idx = self._profile.toolbox_widgets.index(canonical)
            click_x = tb_rect.x + min(70, max(20, tb_rect.width // 3))
            click_y = tb_rect.y + 38 + row_idx * self._profile.toolbox_row_height
            self._backend.click_point(click_x, click_y)

        time.sleep(0.25)
        after = self.list_components()
        added = [item for item in after if item not in before]
        return {
            "component_type": canonical,
            "added": added,
            "components": after,
            "method": "accessible" if clicked else "calibrated_row",
        }

    def delete_component(self, component_name: str | None = None) -> dict[str, Any]:
        self._require_attached()
        selected = self.select_component(component_name) if component_name else None
        if not self._backend.click_accessible_item("bar12", "Delete"):
            raise EditorError("Could not click toolbar 'Delete' button.")
        time.sleep(0.2)
        return {"deleted": selected or "current_selection", "components": self.list_components()}

    def add_page(self) -> dict[str, Any]:
        self._require_attached()
        if not self._backend.click_accessible_item("Page/bar1", "buttonItem1"):
            raise EditorError("Could not click Page toolbar Add button.")
        time.sleep(0.25)
        return {"added": True}

    def delete_page(self) -> dict[str, Any]:
        self._require_attached()
        if not self._backend.click_accessible_item("Page/bar1", "buttonItem2"):
            raise EditorError("Could not click Page toolbar Delete button.")
        dlg = self._backend.wait_for_dialog(timeout=1.0)
        if dlg is not None and not self._backend.close_dialog(dlg, button_text="Yes"):
            self._backend.close_dialog(dlg, button_text="OK")
        time.sleep(0.2)
        return {"deleted": True}

    def select_page(self, page_index: int) -> dict[str, Any]:
        self._require_attached()
        if isinstance(page_index, bool) or page_index < 0:
            raise ValueError("page_index must be a non-negative integer.")
        list_rect = self._backend.get_panel_rect("Page/list")
        if list_rect is None:
            list_rect = self._backend.get_panel_rect("Page")
        if list_rect is None:
            raise EditorError("Page panel not found.")
        offset_y = 12 if list_rect.name == "Page/list" else 44
        self._backend.click_point(
            list_rect.x + min(60, max(20, list_rect.width // 3)),
            list_rect.y + offset_y + page_index * self._profile.page_row_height,
        )
        time.sleep(0.2)
        return {"page_index": page_index, "components": self.list_components()}

    def get_attributes(self, component: str | None = None) -> list[AttributeEntry]:
        self._require_attached()
        if component:
            self.select_component(component)
        items = self._backend.list_accessible_items("Attribute/DataGridView", max_depth=4)
        # WinForms DataGridView exposes locale-independent row items (role 0x1c)
        # whose value is formatted as "<attr_name>;<attr_value>".
        row_entries: list[AttributeEntry] = []
        for item in items:
            if item.role.lower() == "0x1c" and ";" in item.value:
                name, value = item.value.split(";", 1)
                row_entries.append(AttributeEntry(name=name.strip(), value=value.strip()))
        if row_entries:
            return row_entries

        entries: list[AttributeEntry] = []
        pending_name: str | None = None
        for item in items:
            if not item.name and not item.value:
                continue
            if item.value and item.name:
                entries.append(AttributeEntry(name=item.name, value=item.value))
                pending_name = None
            elif pending_name is None:
                pending_name = item.name
            else:
                entries.append(AttributeEntry(name=pending_name, value=item.name))
                pending_name = None
        return entries

    def _convert_attr_value(self, attr_name: str, value: str | int) -> str:
        if isinstance(value, bool):
            raise TypeError(f"Boolean value not allowed for attribute {attr_name!r}.")
        if (
            isinstance(value, str)
            and attr_name.lower() in self._profile.color_attributes
            and _HEX_COLOR_RE.match(value.strip())
        ):
            return str(hex_to_rgb565(value.strip()))
        return str(value)

    def set_attributes(
        self,
        attributes: dict[str, str | int],
        component: str | None = None,
    ) -> dict[str, Any]:
        self._require_attached()
        if not attributes:
            raise ValueError("attributes must contain at least one key/value pair.")
        selected = self.select_component(component) if component else None
        grid_rect = self._backend.get_panel_rect("Attribute/DataGridView")
        if grid_rect is None:
            raise EditorError("Attribute DataGridView is not available.")

        grid_items = self._backend.list_accessible_items("Attribute/DataGridView", max_depth=4)
        edit_cell_fn = getattr(self._backend, "edit_attribute_cell", None)
        applied: dict[str, str] = {}
        not_found: list[str] = []
        out_of_view: list[str] = []

        with self._preserve_clipboard():
            for raw_key, raw_value in attributes.items():
                key = raw_key.strip()
                formatted = self._convert_attr_value(key, raw_value)
                if callable(edit_cell_fn):
                    edit_status = edit_cell_fn(key, formatted)
                    if edit_status is None:
                        not_found.append(key)
                    elif edit_status:
                        applied[key] = formatted
                    else:
                        out_of_view.append(key)
                    continue

                # Prefer WinForms DataGridView row items (role 0x1c, value "<name>;<val>")
                row_item = next(
                    (
                        item
                        for item in grid_items
                        if item.role.lower() == "0x1c"
                        and ";" in item.value
                        and item.value.split(";", 1)[0].strip().lower() == key.lower()
                    ),
                    None,
                )
                if row_item is None:
                    row_item = next(
                        (item for item in grid_items if item.name.strip().lower() == key.lower()),
                        None,
                    )
                if row_item is None or row_item.width <= 0 or row_item.height <= 0:
                    not_found.append(key)
                    continue
                value_cell = next(
                    (
                        cell
                        for cell in grid_items
                        if cell.role.lower() == "0x1d"
                        and abs(cell.y - row_item.y) <= 2
                        and cell.x > row_item.x + 10
                    ),
                    None,
                )
                if value_cell is not None:
                    value_y_top = value_cell.y
                    value_y_bottom = value_cell.y + value_cell.height
                    value_x = value_cell.x + value_cell.width // 2
                    value_y = value_cell.y + value_cell.height // 2
                else:
                    value_y_top = row_item.y
                    value_y_bottom = row_item.y + row_item.height
                    value_x = grid_rect.x + int(grid_rect.width * 0.72)
                    value_y = row_item.y + row_item.height // 2
                if (
                    value_y_top < grid_rect.y
                    or value_y_bottom > grid_rect.y + grid_rect.height
                ):
                    out_of_view.append(key)
                    continue
                self._backend.double_click_point(value_x, value_y)
                time.sleep(0.08)
                self._backend.set_clipboard(formatted)
                self._backend.send_keys("ctrl+a")
                self._backend.send_keys("ctrl+v")
                self._backend.send_keys("enter")
                time.sleep(0.08)
                applied[key] = formatted

        after_map = {
            entry.name.strip().lower(): entry.value.strip() for entry in self.get_attributes()
        }
        verified = {
            key: (after_map.get(key.lower()) == val.strip()) for key, val in applied.items()
        }
        all_verified = (
            bool(applied) and all(verified.values()) and not not_found and not out_of_view
        )

        note = None
        if not_found and not grid_items:
            note = (
                "Attribute DataGridView exposed no MSAA rows for this editor view; "
                "use nextion_editor_screenshot('attribute') with click_at/send_keys as fallback."
            )
        elif out_of_view:
            note = (
                f"Attribute row(s) could not be scrolled/edited within grid bounds: {out_of_view}."
            )
        elif applied and not all(verified.values()):
            note = (
                "Some DataGridView edits did not commit after synthetic input "
                "(typically requires an interactive foreground Windows desktop session)."
            )
        return {
            "component": selected or "current_selection",
            "applied": applied,
            "verified": verified,
            "all_verified": all_verified,
            "not_found": not_found,
            "note": note,
        }

    def set_event_code(
        self,
        event_tab: str,
        code: str,
        component: str | None = None,
        send_component_id: bool | None = None,
        validate: bool = True,
    ) -> dict[str, Any]:
        self._require_attached()
        validation_dict: dict[str, Any] | None = None
        if validate:
            validation = validate_nextion_script(code)
            validation_dict = validation.to_dict()
            if not validation.valid:
                return {
                    "ok": False,
                    "error": "Event script validation failed.",
                    "validation": validation_dict,
                }

        selected = self.select_component(component) if component else None
        tab_name = self._select_event_tab(event_tab)
        time.sleep(0.1)

        if send_component_id is not None:
            set_checkbox_fn = getattr(self._backend, "set_checkbox", None)
            if callable(set_checkbox_fn):
                set_checkbox_fn("Event", "Send Component ID", bool(send_component_id))
            else:
                self._backend.click_accessible_item("Event", "Send Component ID")

        editor_rect: PanelRect | None = self._backend.get_panel_rect("Event/editor")
        if editor_rect is None:
            raise EditorError("Event code editor area not found.")
        with self._preserve_clipboard():
            write_fn = getattr(self._backend, "write_event_code", None)
            if callable(write_fn) and write_fn(code):
                pass
            else:
                self._backend.click_point(
                    editor_rect.x + min(40, max(10, editor_rect.width // 4)),
                    editor_rect.y + min(24, max(10, editor_rect.height // 4)),
                )
                time.sleep(0.05)
                self._backend.set_clipboard(code)
                self._backend.send_keys("ctrl+a")
                self._backend.send_keys("ctrl+v")
                time.sleep(0.1)
        return {
            "ok": True,
            "component": selected or "current_selection",
            "event_tab": tab_name,
            "length": len(code),
            "validation": validation_dict,
        }

    def get_event_code(
        self,
        event_tab: str,
        component: str | None = None,
    ) -> dict[str, Any]:
        self._require_attached()
        selected = self.select_component(component) if component else None
        tab_name = self._select_event_tab(event_tab)
        time.sleep(0.1)
        editor_rect = self._backend.get_panel_rect("Event/editor")
        if editor_rect is None:
            raise EditorError("Event code editor area not found.")
        self._backend.click_point(
            editor_rect.x + min(40, max(10, editor_rect.width // 4)),
            editor_rect.y + min(24, max(10, editor_rect.height // 4)),
        )
        time.sleep(0.05)
        with self._preserve_clipboard():
            self._backend.set_clipboard("")
            self._backend.send_keys("ctrl+a")
            self._backend.send_keys("ctrl+c")
            time.sleep(0.08)
            code = self._backend.get_clipboard()
        return {
            "component": selected or "current_selection",
            "event_tab": tab_name,
            "code": code,
        }

    def import_picture(self, image_path: str) -> dict[str, Any]:
        self._require_attached()
        path = Path(image_path)
        if not path.is_file():
            raise FileNotFoundError(f"Image file not found: {image_path}")
        if path.suffix.lower() not in ALLOWED_PICTURE_EXTENSIONS:
            allowed = ", ".join(sorted(ALLOWED_PICTURE_EXTENSIONS))
            raise ValueError(f"Unsupported picture extension {path.suffix!r}. Use: {allowed}")

        self._backend.click_accessible_item("Picture", "Picture")
        time.sleep(0.1)
        count_before = self._read_picture_count()
        if not self._backend.click_accessible_item("Picture/bar1", "buttonItem1"):
            raise EditorError("Could not click Picture toolbar Add ('+') button.")
        if not self._backend.submit_file_dialog(str(path.resolve()), timeout=5.0):
            raise EditorError("Failed to submit Picture import file dialog.")

        msg_text: str | None = None
        msg_dlg = self._backend.wait_for_dialog("MessageForm", timeout=2.0)
        if msg_dlg is not None:
            reader = getattr(self._backend, "read_dialog_text", None)
            if callable(reader):
                msg_text = str(reader(msg_dlg) or "").strip() or None
            self._backend.close_dialog(msg_dlg, button_text="OK")
            time.sleep(0.25)
            if msg_text:
                lower = msg_text.lower()
                if ("fail" in lower or "error" in lower) and "success" not in lower:
                    raise EditorError(f"Nextion Editor rejected picture import: {msg_text}")
        else:
            time.sleep(0.4)

        count_after = self._read_picture_count()
        if count_before is not None and count_after is not None and count_after <= count_before:
            raise EditorError(
                f"Picture import did not increase picture count ({count_before} -> {count_after})."
            )
        inferred_id = (
            count_after - 1 if count_after is not None and count_after > 0 else None
        )
        return {
            "imported": str(path.resolve()),
            "count_before": count_before,
            "count_after": count_after,
            "picture_id": inferred_id,
            "message": msg_text,
        }

    def click_at(self, x: int, y: int, double_click: bool = False) -> dict[str, Any]:
        self._require_attached()
        if double_click:
            self._backend.double_click_point(x, y)
        else:
            self._backend.click_point(x, y)
        return {"x": x, "y": y, "double_click": double_click}

    def send_keys(self, keys: str) -> dict[str, Any]:
        self._require_attached()
        if not isinstance(keys, str) or not keys:
            raise ValueError("keys must be a non-empty string.")
        self._backend.send_keys(keys)
        return {"sent": keys}
