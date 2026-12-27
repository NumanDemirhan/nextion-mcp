"""Unit tests for NextionEditorController using an in-memory FakeEditorBackend."""

from __future__ import annotations

import io
from pathlib import Path

import pytest
from PIL import Image

from nextion_mcp.editor.backend import (
    AccessibleItem,
    EditorError,
    EditorNotRunningError,
    EditorState,
    PanelRect,
    ScreenshotResult,
)
from nextion_mcp.editor.controller import NextionEditorController


def _make_png(width: int = 120, height: int = 80) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (width, height), (20, 30, 50)).save(buf, format="PNG")
    return buf.getvalue()


class FakeEditorBackend:
    """In-memory mock implementation of `EditorBackend`."""

    def __init__(self) -> None:
        self.attached = False
        self.project_path: str | None = None
        self.editor_path: str | None = "C:/Program Files (x86)/Nextion Editor/Nextion Editor.exe"
        self.components: list[str] = ["page0 (Page)", "t0 (Text)", "b0 (Button)"]
        self.selected_component: str = "t0 (Text)"
        self.attributes: dict[str, str] = {"objname": "t0", "txt": "Ready", "bco": "65535", "x": "10"}
        self.output_text = "Compile Succeeded! 0 Errors, 0 Warnings"
        self.clipboard = ""
        self.event_code: dict[str, str] = {"TabItem2": "page 1"}
        self.active_tab = "TabItem0"
        self.picture_count = 1
        self.checkboxes: dict[tuple[str, str], bool] = {}
        self.fail_picture_import = False
        self.clicked_points: list[tuple[int, int, bool]] = []
        self.sent_keys: list[str] = []
        self.acc_clicks: list[tuple[str, str]] = []
        self.expose_grid_rows = True
        self.dialog_to_return: PanelRect | None = None
        self.fail_toolbar_click: str | None = None

        self.panels: dict[str, PanelRect] = {
            "window": PanelRect("window", 1, 0, 0, 1280, 720),
            "superTabControl1": PanelRect("superTabControl1", 2, 220, 115, 840, 420),
            "Toolbox": PanelRect("Toolbox", 3, 0, 115, 220, 320),
            "Picture": PanelRect("Picture", 4, 0, 435, 220, 280),
            "Page": PanelRect("Page", 5, 1060, 115, 220, 300),
            "Page/list": PanelRect("Page/list", 6, 1060, 145, 220, 270),
            "Attribute": PanelRect("Attribute", 7, 1060, 415, 220, 305),
            "Attribute/DataGridView": PanelRect("Attribute/DataGridView", 8, 1060, 470, 220, 220),
            "Event": PanelRect("Event", 9, 640, 535, 420, 185),
            "Event/editor": PanelRect("Event/editor", 10, 645, 590, 410, 120),
            "Output": PanelRect("Output", 11, 220, 535, 420, 185),
        }

    def launch(self, editor_path: str | None = None, project_path: str | None = None) -> EditorState:
        self.editor_path = editor_path or self.editor_path
        self.project_path = project_path
        self.attached = True
        return self.get_state()

    def attach(self, timeout: float = 5.0) -> EditorState:
        del timeout
        self.attached = True
        return self.get_state()

    def is_attached(self) -> bool:
        return self.attached

    def get_state(self) -> EditorState:
        return EditorState(
            running=self.attached,
            attached=self.attached,
            pid=4321 if self.attached else None,
            window_title="Nextion Editor" if self.attached else None,
            project_path=self.project_path,
            editor_path=self.editor_path,
            panels=tuple(self.panels.values()) if self.attached else (),
        )

    def get_panel_rect(self, panel_name: str) -> PanelRect | None:
        return self.panels.get(panel_name)

    def list_accessible_items(self, panel_name: str, max_depth: int = 4) -> list[AccessibleItem]:
        del max_depth
        if panel_name == "Picture/bar1":
            return [AccessibleItem(str(self.picture_count), "", "0x0", 200, 440, 12, 24)]
        if panel_name == "Attribute/DataGridView" and self.expose_grid_rows:
            items: list[AccessibleItem] = []
            for idx, (k, v) in enumerate(self.attributes.items()):
                items.append(AccessibleItem(k, v, "0x1d", 1065, 480 + idx * 22, 100, 20))
            return items
        return []

    def click_point(self, x: int, y: int) -> None:
        self.clicked_points.append((x, y, False))
        # Simulate adding a widget when clicking Toolbox row
        if 0 <= x <= 220 and 115 <= y <= 435:
            self.components.append(f"t{len(self.components)} (Text)")

    def double_click_point(self, x: int, y: int) -> None:
        self.clicked_points.append((x, y, True))

    def click_accessible_item(self, panel_name: str, item_name: str) -> bool:
        if self.fail_toolbar_click == item_name:
            return False
        self.acc_clicks.append((panel_name, item_name))
        if panel_name == "Event/tabs":
            if item_name.startswith("Touch Press"):
                return False
            self.active_tab = item_name
        if panel_name == "Toolbox":
            self.components.append("n0 (Number)")
        if (
            panel_name == "bar12"
            and item_name == "Delete"
            and self.selected_component in self.components
        ):
            self.components.remove(self.selected_component)
        if panel_name == "Picture/bar1" and item_name == "buttonItem1" and not self.fail_picture_import:
            self.picture_count += 1
        return True

    def set_checkbox(self, panel_name: str, label: str, checked: bool) -> bool:
        self.checkboxes[(panel_name, label)] = bool(checked)
        return True

    def send_keys(self, keys: str) -> None:
        self.sent_keys.append(keys)
        if keys == "ctrl+v" and self.clicked_points:
            lx, ly, _ = self.clicked_points[-1]
            if 645 <= lx <= 1055 and 590 <= ly <= 710:
                self.event_code[self.active_tab] = self.clipboard
            elif 1060 <= lx <= 1280 and 470 <= ly <= 690:
                idx = (ly - 480) // 22
                keys_list = list(self.attributes.keys())
                if 0 <= idx < len(keys_list):
                    self.attributes[keys_list[idx]] = self.clipboard
        if keys == "ctrl+c":
            self.clipboard = self.event_code.get(self.active_tab, "")

    def set_clipboard(self, text: str) -> None:
        self.clipboard = text

    def get_clipboard(self) -> str:
        return self.clipboard

    def read_window_text(self, panel_name: str, class_contains: str | None = None) -> str:
        del panel_name, class_contains
        return self.output_text

    def get_combobox_items(self, panel_name: str) -> list[str]:
        del panel_name
        return list(self.components)

    def select_combobox_item(self, panel_name: str, item_text: str) -> bool:
        del panel_name
        if item_text in self.components:
            self.selected_component = item_text
            return True
        return False

    def capture_region(self, rect: PanelRect, region_name: str) -> ScreenshotResult:
        return ScreenshotResult(
            width=rect.width,
            height=rect.height,
            region=region_name,
            png_bytes=_make_png(min(rect.width, 64), min(rect.height, 64)),
        )

    def wait_for_dialog(
        self,
        title_contains: str | None = None,
        timeout: float = 5.0,
    ) -> PanelRect | None:
        del title_contains, timeout
        dlg = self.dialog_to_return
        self.dialog_to_return = None
        return dlg

    def submit_file_dialog(self, file_path: str, timeout: float = 5.0) -> bool:
        del timeout
        if Path(file_path).suffix.lower() == ".hmi":
            self.project_path = file_path
        return True

    def close_dialog(self, dialog: PanelRect, button_text: str | None = None) -> bool:
        del dialog, button_text
        return True


def test_editor_requires_attach_and_lifecycle(tmp_path: Path) -> None:
    backend = FakeEditorBackend()
    ctrl = NextionEditorController(backend)

    with pytest.raises(EditorNotRunningError):
        ctrl.save_project()

    state = ctrl.launch()
    assert state.attached is True and state.pid == 4321
    assert state.to_dict()["window_title"] == "Nextion Editor"

    with pytest.raises(ValueError):
        ctrl.attach(timeout=0)
    assert ctrl.attach(timeout=1.0).attached is True

    inspected = ctrl.inspect_ui()
    assert "panels" in inspected and "Toolbox" in inspected["panels"]
    single = ctrl.inspect_ui("Picture/bar1", max_depth=2)
    assert single["panel"] == "Picture/bar1" and len(single["items"]) == 1

    proj = tmp_path / "sample.HMI"
    proj.write_bytes(b"hmi")
    assert ctrl.open_project(str(proj)).project_path == str(proj.resolve())
    with pytest.raises(FileNotFoundError):
        ctrl.open_project(str(tmp_path / "missing.HMI"))

    backend.dialog_to_return = PanelRect("Setting", 99, 100, 100, 600, 400)
    created = ctrl.new_project(str(tmp_path / "new.HMI"), series_index=0, model_index=1)
    assert created.attached is True
    assert ctrl.save_project()["saved"] is True
    assert ctrl.open_simulator()["simulator_triggered"] is True


def test_compile_parsing_and_screenshot(tmp_path: Path) -> None:
    backend = FakeEditorBackend()
    ctrl = NextionEditorController(backend)
    ctrl.attach()

    ok_res = ctrl.compile(wait_seconds=0.1)
    assert ok_res.ok is True and ok_res.errors == ()
    assert ok_res.to_dict()["ok"] is True

    backend.output_text = "Error: Invalid instruction on line 2\nWarning: Deprecated call\n"
    err_res = ctrl.compile(wait_seconds=0.1)
    assert err_res.ok is False
    assert len(err_res.errors) == 1
    assert len(err_res.warnings) == 1

    shot_path = tmp_path / "shots" / "editor.png"
    shot = ctrl.screenshot("canvas", save_path=str(shot_path))
    assert shot_path.is_file()
    assert shot.region == "canvas"
    assert shot.to_dict()["saved_path"] == str(shot_path)

    with pytest.raises(ValueError, match="Unsupported screenshot region"):
        ctrl.screenshot("unknown_region")


def test_pages_components_and_attributes() -> None:
    backend = FakeEditorBackend()
    ctrl = NextionEditorController(backend)
    ctrl.attach()

    assert ctrl.add_page()["added"] is True
    backend.dialog_to_return = PanelRect("Confirm", 77, 10, 10, 200, 120)
    assert ctrl.delete_page()["deleted"] is True
    assert ctrl.select_page(1)["page_index"] == 1

    # Add component via MSAA and via calibrated row fallback
    added_acc = ctrl.add_component("btn")
    assert added_acc["component_type"] == "button"
    assert added_acc["method"] == "accessible"

    backend.fail_toolbar_click = "Text"
    added_row = ctrl.add_component("txt")
    assert added_row["method"] == "calibrated_row"
    assert len(added_row["added"]) == 1
    backend.fail_toolbar_click = None

    with pytest.raises(ValueError, match="Unknown component type"):
        ctrl.add_component("spaceship")

    # Select and inspect/update attributes including #RRGGBB -> RGB565 conversion
    assert ctrl.select_component("t0") == "t0 (Text)"
    attrs = ctrl.get_attributes("t0")
    assert any(entry.name == "txt" and entry.value == "Ready" for entry in attrs)

    res = ctrl.set_attributes({"txt": "Hello", "bco": "#FF0000", "missing": "1"}, component="t0")
    assert res["applied"] == {"txt": "Hello", "bco": str(0xF800)}
    assert res["not_found"] == ["missing"]
    assert res["verified"] == {"txt": True, "bco": True}
    assert res["all_verified"] is False
    assert backend.attributes["bco"] == str(0xF800)

    # Graceful fallback note when DataGridView exposes no MSAA rows
    backend.expose_grid_rows = False
    empty_res = ctrl.set_attributes({"x": 20})
    assert empty_res["note"] is not None

    deleted = ctrl.delete_component("b0")
    assert deleted["deleted"] == "b0 (Button)"
    assert "b0 (Button)" not in deleted["components"]


def test_events_picture_import_and_escape_hatches(tmp_path: Path) -> None:
    backend = FakeEditorBackend()
    ctrl = NextionEditorController(backend)
    ctrl.attach()

    bad = ctrl.set_event_code("touch_press", 't0.txt="oops', component="b0")
    assert bad["ok"] is False and bad["validation"]["error_count"] == 1

    good = ctrl.set_event_code(
        "touch_press",
        "page 1",
        component="b0",
        send_component_id=True,
    )
    assert good["ok"] is True and good["event_tab"] in ("Touch Press Event", "TabItem2")
    got = ctrl.get_event_code("press", component="b0")
    assert got["code"] == "page 1"

    override = ctrl.set_event_code("release", 't0.txt="raw', validate=False)
    assert override["ok"] is True and override["validation"] is None

    img_file = tmp_path / "icon.png"
    img_file.write_bytes(_make_png(32, 32))
    imp = ctrl.import_picture(str(img_file))
    assert imp["count_before"] == 1 and imp["count_after"] == 2
    assert imp["picture_id"] == 1

    bad_ext = tmp_path / "icon.gif"
    bad_ext.write_bytes(b"GIF89a")
    with pytest.raises(ValueError, match="Unsupported picture extension"):
        ctrl.import_picture(str(bad_ext))
    with pytest.raises(FileNotFoundError):
        ctrl.import_picture(str(tmp_path / "missing.png"))

    assert ctrl.click_at(100, 200, double_click=True)["double_click"] is True
    assert ctrl.send_keys("ctrl+s")["sent"] == "ctrl+s"
    with pytest.raises(EditorError):
        ctrl.select_component("nonexistent_widget")


def test_regression_fixes(tmp_path: Path) -> None:
    backend = FakeEditorBackend()
    ctrl = NextionEditorController(backend)
    ctrl.attach()

    # 1) Compile summary line does not inflate error count
    backend.output_text = (
        "Warning:Component overlap: page0:t0&n0\r\n"
        "Error:Page:page0 Fail:t0.font InputVal Invalid:Invalid Font ID\r\n"
        "Error:Page:page0 Fail:b0.font InputVal Invalid:Invalid Font ID\r\n"
        "Error:Page:page0 Fail:n0.font InputVal Invalid:Invalid Font ID\r\n"
        "Error:Compile failed! 3 Errors, 1 Warnings,"
    )
    compiled = ctrl.compile(wait_seconds=0.1)
    assert compiled.ok is False
    assert len(compiled.errors) == 3
    assert len(compiled.warnings) == 1

    # 2) open_simulator fails cleanly when compile failed, succeeds when dialog opens
    sim_fail = ctrl.open_simulator()
    assert sim_fail["ok"] is False
    assert sim_fail["simulator_triggered"] is False
    backend.dialog_to_return = PanelRect("Debug", 101, 50, 50, 400, 300)
    sim_ok = ctrl.open_simulator()
    assert sim_ok["ok"] is True and sim_ok["simulator_window"] == "Debug"

    # 3) send_component_id sets exact state idempotently (no blind toggle)
    ctrl.set_event_code("touch_press", "page 1", component="b0", send_component_id=True)
    ctrl.set_event_code("touch_press", "page 1", component="b0", send_component_id=True)
    assert backend.checkboxes[("Event", "Send Component ID")] is True
    ctrl.set_event_code("touch_press", "page 1", component="b0", send_component_id=False)
    assert backend.checkboxes[("Event", "Send Component ID")] is False

    # 4) get_event_code clears clipboard before copying & restores prior clipboard
    backend.clipboard = "USER_CLIPBOARD_DATA"
    empty_code = ctrl.get_event_code("touch_release", component="b0")
    assert empty_code["code"] == ""
    assert backend.clipboard == "USER_CLIPBOARD_DATA"

    # 5) set_attributes preserves clipboard and skips rows outside DataGridView bounds
    backend.attributes["offscreen"] = "1"
    backend.panels["Attribute/DataGridView"] = PanelRect("Attribute/DataGridView", 8, 1060, 470, 220, 60)
    res = ctrl.set_attributes({"offscreen": "2"})
    assert res["all_verified"] is False
    assert backend.attributes["offscreen"] == "1"
    assert backend.clipboard == "USER_CLIPBOARD_DATA"
    assert "grid bounds" in (res["note"] or "")

    # 6) import_picture preserves project_path and fails if picture_count does not rise
    hmi = tmp_path / "keep_me.HMI"
    hmi.write_bytes(b"hmi")
    ctrl.open_project(str(hmi))
    img_file = tmp_path / "asset.png"
    img_file.write_bytes(_make_png(16, 16))
    ctrl.import_picture(str(img_file))
    assert backend.project_path == str(hmi.resolve())

    backend.fail_picture_import = True
    with pytest.raises(EditorError, match="did not increase picture count"):
        ctrl.import_picture(str(img_file))
