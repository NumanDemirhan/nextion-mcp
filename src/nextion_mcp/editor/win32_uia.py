"""Windows Win32 + MSAA (`oleacc.dll`) backend for Nextion Editor automation."""

from __future__ import annotations

import ctypes
import io
import os
import re
import subprocess
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from PIL import Image

from nextion_mcp.editor.backend import (
    AccessibleItem,
    EditorError,
    EditorNotRunningError,
    EditorPlatformError,
    EditorState,
    PanelRect,
    ScreenshotResult,
)

OBJID_CLIENT = 0xFFFFFFFC
CHILDID_SELF = 0
PW_RENDERFULLCONTENT = 2
COMBOBOX_ID_FILENAME_FALLBACK = 1148
CBN_SELCHANGE = 1
CBN_SELENDOK = 9
EN_CHANGE = 0x0300
BM_GETCHECK = 0x00F0
BST_CHECKED = 1
SW_RESTORE = 9
DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
WHEEL_DELTA = 120
_TRAILING_COUNT_RE = re.compile(r"\(\d+\)$")
INPUT_KEYBOARD = 1
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004
MIN_DIALOG_WIDTH = 80
MIN_DIALOG_HEIGHT = 60

IGNORED_DIALOG_CLASSES = frozenset(
    {
        "UAC_InputIndicatorOverlayWnd",
        "UAC Input Indicator",
        "Internet Explorer_Hidden",
    }
)
STANDARD_INSTALL_PATHS: tuple[Path, ...] = (
    Path(r"C:\Program Files (x86)\Nextion Editor\Nextion Editor.exe"),
    Path(r"C:\Program Files\Nextion Editor\Nextion Editor.exe"),
)
TRACKED_PANELS: tuple[str, ...] = (
    "superTabControl1",
    "Toolbox",
    "Picture",
    "Page",
    "Attribute",
    "Event",
    "Output",
    "bar5",
    "bar6",
    "bar10",
    "bar12",
    "bar13",
)
SUBMIT_BUTTON_LABELS = frozenset({"save", "kaydet", "open", "aç", "ok", "tamam"})
VK_MAP: dict[str, int] = {
    "ctrl": 0x11,
    "control": 0x11,
    "shift": 0x10,
    "alt": 0x12,
    "enter": 0x0D,
    "return": 0x0D,
    "escape": 0x1B,
    "esc": 0x1B,
    "tab": 0x09,
    "backspace": 0x08,
    "delete": 0x2E,
    "del": 0x2E,
    "up": 0x26,
    "down": 0x28,
    "left": 0x25,
    "right": 0x27,
    "home": 0x24,
    "end": 0x23,
    "space": 0x20,
    "f5": 0x74,
}


def resolve_editor_path(explicit_path: str | None = None) -> Path | None:
    """Resolve `Nextion Editor.exe` from explicit arg, env var, or standard install paths."""
    if explicit_path is not None and explicit_path.strip():
        candidate = Path(explicit_path.strip())
        return candidate if candidate.is_file() else None
    env_path = os.environ.get("NEXTION_EDITOR_PATH", "").strip()
    if env_path:
        candidate = Path(env_path)
        return candidate if candidate.is_file() else None
    for candidate in STANDARD_INSTALL_PATHS:
        if candidate.is_file():
            return candidate
    return None


def _ensure_windows() -> None:
    if sys.platform != "win32":
        raise EditorPlatformError("Nextion Editor UI automation requires Windows.")


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", ctypes.c_ushort),
        ("wScan", ctypes.c_ushort),
        ("dwFlags", ctypes.c_ulong),
        ("time", ctypes.c_ulong),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", ctypes.c_long),
        ("dy", ctypes.c_long),
        ("mouseData", ctypes.c_ulong),
        ("dwFlags", ctypes.c_ulong),
        ("time", ctypes.c_ulong),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [("ki", _KEYBDINPUT), ("mi", _MOUSEINPUT)]


class _INPUT(ctypes.Structure):
    _fields_ = [("type", ctypes.c_ulong), ("union", _INPUT_UNION)]


def _send_vk(vk_code: int, key_up: bool = False) -> None:
    inp = _INPUT(
        type=INPUT_KEYBOARD,
        union=_INPUT_UNION(
            ki=_KEYBDINPUT(
                wVk=vk_code,
                wScan=0,
                dwFlags=KEYEVENTF_KEYUP if key_up else 0,
                time=0,
                dwExtraInfo=0,
            )
        ),
    )
    ctypes.windll.user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(_INPUT))


def _send_unicode_char(ch: str) -> None:
    code = ord(ch)
    for flags in (KEYEVENTF_UNICODE, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP):
        inp = _INPUT(
            type=INPUT_KEYBOARD,
            union=_INPUT_UNION(
                ki=_KEYBDINPUT(wVk=0, wScan=code, dwFlags=flags, time=0, dwExtraInfo=0)
            ),
        )
        ctypes.windll.user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(_INPUT))


class Win32EditorBackend:
    """Windows backend combining Win32 window messages, MSAA, clipboard, and `PrintWindow`."""

    def __init__(self) -> None:
        self._main_hwnd: int | None = None
        self._pid: int | None = None
        self._editor_path: str | None = None
        self._project_path: str | None = None
        self._win32: dict[str, Any] | None = None
        self._iaccessible_cls: Any = None
        self._iid_iaccessible: Any = None

    def _load_win32(self) -> dict[str, Any]:
        _ensure_windows()
        if self._win32 is None:
            try:
                ctypes.windll.user32.SetProcessDpiAwarenessContext(
                    ctypes.c_void_p(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2)
                )
            except (AttributeError, OSError):
                try:
                    ctypes.windll.user32.SetProcessDPIAware()
                except (AttributeError, OSError):
                    pass
            import comtypes
            import comtypes.client
            import pywintypes
            import win32api
            import win32clipboard
            import win32con
            import win32gui
            import win32process
            import win32ui
            from comtypes.automation import VARIANT

            comtypes.client.GetModule("oleacc.dll")
            from comtypes.gen.Accessibility import IAccessible

            self._iaccessible_cls = IAccessible
            self._iid_iaccessible = comtypes.GUID("{618736e0-3c3d-11cf-810c-00aa00389b71}")
            self._win32 = {
                "comtypes": comtypes,
                "com_errors": (
                    comtypes.COMError,
                    pywintypes.error,
                    OSError,
                    AttributeError,
                    TypeError,
                    ValueError,
                ),
                "VARIANT": VARIANT,
                "win32api": win32api,
                "win32clipboard": win32clipboard,
                "win32con": win32con,
                "win32gui": win32gui,
                "win32process": win32process,
                "win32ui": win32ui,
            }
        return self._win32

    @contextmanager
    def _com_context(self) -> Iterator[None]:
        w = self._load_win32()
        initialized = False
        try:
            w["comtypes"].CoInitialize()
            initialized = True
        except OSError:
            initialized = False
        try:
            yield
        finally:
            if initialized:
                w["comtypes"].CoUninitialize()

    def _require_main_hwnd(self) -> int:
        w = self._load_win32()
        if self._main_hwnd is None or not w["win32gui"].IsWindow(self._main_hwnd):
            self._main_hwnd = None
            raise EditorNotRunningError(
                "Not attached to a running Nextion Editor window. "
                "Call nextion_editor_launch or nextion_editor_attach first."
            )
        return self._main_hwnd

    def _enum_top_windows(self, pid: int | None = None) -> list[int]:
        w = self._load_win32()
        found: list[int] = []

        def callback(hwnd: int, _lparam: int) -> bool:
            if not w["win32gui"].IsWindowVisible(hwnd):
                return True
            if pid is not None:
                _, win_pid = w["win32process"].GetWindowThreadProcessId(hwnd)
                if win_pid != pid:
                    return True
            found.append(hwnd)
            return True

        w["win32gui"].EnumWindows(callback, 0)
        return found

    def _enum_child_windows(self, parent_hwnd: int) -> list[int]:
        w = self._load_win32()
        children: list[int] = []

        def callback(hwnd: int, _lparam: int) -> bool:
            children.append(hwnd)
            return True

        w["win32gui"].EnumChildWindows(parent_hwnd, callback, 0)
        return children

    def _panel_rect_from_hwnd(self, name: str, hwnd: int) -> PanelRect:
        w = self._load_win32()
        left, top, right, bottom = w["win32gui"].GetWindowRect(hwnd)
        return PanelRect(
            name=name,
            hwnd=hwnd,
            x=left,
            y=top,
            width=max(0, right - left),
            height=max(0, bottom - top),
        )

    def _get_iaccessible(self, hwnd: int) -> Any:
        self._load_win32()
        ptr = ctypes.POINTER(self._iaccessible_cls)()
        res = ctypes.windll.oleacc.AccessibleObjectFromWindow(
            ctypes.c_void_p(hwnd),
            ctypes.c_uint(OBJID_CLIENT),
            ctypes.byref(self._iid_iaccessible),
            ctypes.byref(ptr),
        )
        if res != 0 or not ptr:
            return None
        return ptr

    def _acc_children(self, acc: Any) -> list[tuple[Any, int]]:
        w = self._load_win32()
        com_errors = w["com_errors"]
        try:
            count = int(acc.accChildCount)
        except com_errors:
            return []
        if count <= 0 or count > 300:
            return []
        arr = (w["VARIANT"] * count)()
        obtained = ctypes.c_long(0)
        res = ctypes.windll.oleacc.AccessibleChildren(acc, 0, count, arr, ctypes.byref(obtained))
        # S_OK (0) and S_FALSE (1) are both valid when obtained.value > 0
        if res not in (0, 1) or obtained.value <= 0:
            return []
        out: list[tuple[Any, int]] = []
        for idx in range(obtained.value):
            val = arr[idx].value
            if isinstance(val, int):
                out.append((acc, val))
            elif val is not None:
                try:
                    out.append((val.QueryInterface(self._iaccessible_cls), CHILDID_SELF))
                except com_errors:
                    pass
        return out

    def _acc_info(self, acc: Any, child_id: int) -> tuple[str, str, int, tuple[int, int, int, int]]:
        w = self._load_win32()
        com_errors = w["com_errors"]
        vid = w["VARIANT"](child_id)
        try:
            name = str(acc.accName(vid) or "")
        except com_errors:
            name = ""
        try:
            value = str(acc.accValue(vid) or "")
        except com_errors:
            value = ""
        try:
            role = int(acc.accRole(vid) or 0)
        except com_errors:
            role = 0
        try:
            x, y, width, height = acc.accLocation(vid)
            rect = (int(x), int(y), int(width), int(height))
        except com_errors:
            rect = (0, 0, 0, 0)
        return name, value, role, rect

    def _collect_acc_items(
        self,
        acc: Any,
        max_depth: int,
        out: list[AccessibleItem],
        depth: int = 0,
    ) -> None:
        if depth > max_depth:
            return
        for kid_acc, kid_id in self._acc_children(acc):
            name, value, role, (x, y, width, height) = self._acc_info(kid_acc, kid_id)
            if name or value:
                out.append(
                    AccessibleItem(
                        name=name,
                        value=value,
                        role=f"0x{role:x}",
                        x=x,
                        y=y,
                        width=width,
                        height=height,
                    )
                )
            if kid_id == CHILDID_SELF and depth < max_depth:
                self._collect_acc_items(kid_acc, max_depth, out, depth + 1)

    def _find_acc_target(
        self,
        acc: Any,
        item_name: str,
        max_depth: int = 5,
    ) -> tuple[Any, int, tuple[int, int, int, int]] | None:
        target = item_name.strip().lower()

        def _matches(raw_name: str, raw_val: str) -> bool:
            norm_name = raw_name.strip().lower()
            base_name = _TRAILING_COUNT_RE.sub("", norm_name).strip()
            norm_val = raw_val.strip().lower()
            return target in (norm_name, base_name, norm_val)

        name, value, _role, rect = self._acc_info(acc, CHILDID_SELF)
        if _matches(name, value) and rect[2] > 0 and rect[3] > 0:
            return acc, CHILDID_SELF, rect
        if max_depth <= 0:
            return None
        for kid_acc, kid_id in self._acc_children(acc):
            if kid_id != CHILDID_SELF:
                kn, kv, _kr, krect = self._acc_info(kid_acc, kid_id)
                if _matches(kn, kv) and krect[2] > 0 and krect[3] > 0:
                    return kid_acc, kid_id, krect
            else:
                nested = self._find_acc_target(kid_acc, item_name, max_depth - 1)
                if nested is not None:
                    return nested
        return None

    def _find_main_toolbar_hwnd(self, main_hwnd: int) -> int | None:
        w = self._load_win32()
        with self._com_context():
            for child in self._enum_child_windows(main_hwnd):
                if w["win32gui"].GetWindowText(child) != "bar6":
                    continue
                acc = self._get_iaccessible(child)
                if acc is None:
                    continue
                items: list[AccessibleItem] = []
                self._collect_acc_items(acc, max_depth=2, out=items)
                names = {item.name for item in items}
                if "Open" in names and "Compile" in names:
                    return child
        return None

    def _find_named_child(
        self,
        parent_hwnd: int,
        title: str,
        require_visible: bool = False,
    ) -> int | None:
        w = self._load_win32()
        for child in self._enum_child_windows(parent_hwnd):
            if w["win32gui"].GetWindowText(child) != title:
                continue
            if require_visible and not w["win32gui"].IsWindowVisible(child):
                continue
            return child
        return None

    def _find_panel_hwnd(self, panel_name: str) -> int | None:
        main_hwnd = self._require_main_hwnd()
        self._load_win32()
        key = panel_name.strip()

        if key in ("window", "main"):
            return main_hwnd
        if key == "canvas":
            key = "superTabControl1"
        if key in ("main_toolbar", "bar6"):
            return self._find_main_toolbar_hwnd(main_hwnd)

        if "/" in key:
            parent_name, sub_name = key.split("/", 1)
            parent_hwnd = self._find_named_child(main_hwnd, parent_name)
            if parent_hwnd is None:
                return None
            if sub_name == "ComboBox":
                if parent_name == "Attribute":
                    return self._find_attribute_combobox_hwnd(parent_hwnd)
                return self._find_child_by_class(parent_hwnd, "COMBOBOX")
            if sub_name == "RichEdit":
                return self._find_child_by_class(parent_hwnd, "RICHEDIT")
            if sub_name == "Edit":
                return self._find_child_by_class(parent_hwnd, "EDIT")
            if sub_name == "DataGridView":
                return self._find_datagridview_hwnd(parent_hwnd)
            if sub_name == "tabs":
                return self._find_event_tabs_hwnd(parent_hwnd)
            if sub_name == "editor":
                return self._find_event_editor_hwnd(parent_hwnd)
            if sub_name == "list":
                return self._find_largest_blank_child(parent_hwnd)
            return self._find_named_child(parent_hwnd, sub_name)

        return self._find_named_child(main_hwnd, key)

    def _find_child_by_class(self, parent_hwnd: int, class_substr: str) -> int | None:
        w = self._load_win32()
        needle = class_substr.upper()
        for child in self._enum_child_windows(parent_hwnd):
            cls = w["win32gui"].GetClassName(child).upper()
            if needle in cls:
                return child
        return None

    def _is_descendant(self, hwnd: int, ancestor_hwnd: int) -> bool:
        w = self._load_win32()
        current = hwnd
        while current:
            if current == ancestor_hwnd:
                return True
            current = w["win32gui"].GetParent(current)
        return False

    def _find_attribute_combobox_hwnd(self, attribute_hwnd: int) -> int | None:
        """Find the top component-selector ComboBox, ignoring inline DataGridView editors."""
        w = self._load_win32()
        dgv_hwnd = self._find_datagridview_hwnd(attribute_hwnd)
        dgv_top: int | None = None
        if dgv_hwnd is not None:
            _, dgv_top, _, _ = w["win32gui"].GetWindowRect(dgv_hwnd)

        candidates: list[tuple[int, int, int, int]] = []
        for child in self._enum_child_windows(attribute_hwnd):
            cls = w["win32gui"].GetClassName(child).upper()
            if "COMBOBOX" not in cls:
                continue
            if dgv_hwnd is not None and self._is_descendant(child, dgv_hwnd):
                continue
            left, top, right, _bottom = w["win32gui"].GetWindowRect(child)
            if dgv_top is not None and top >= dgv_top:
                continue
            visible_rank = 0 if w["win32gui"].IsWindowVisible(child) else 1
            width = max(0, right - left)
            candidates.append((visible_rank, top, -width, child))
        if not candidates:
            return None
        candidates.sort()
        return candidates[0][3]

    def _find_datagridview_hwnd(self, attribute_hwnd: int) -> int | None:
        with self._com_context():
            for child in self._enum_child_windows(attribute_hwnd):
                acc = self._get_iaccessible(child)
                if acc is None:
                    continue
                _, _, role, _ = self._acc_info(acc, CHILDID_SELF)
                if role == 0x18:
                    return child
                for kid_acc, kid_id in self._acc_children(acc):
                    _, _, kr, _ = self._acc_info(kid_acc, kid_id)
                    if kr == 0x18:
                        return child
        return None

    def _find_event_tabs_hwnd(self, event_hwnd: int) -> int | None:
        with self._com_context():
            for child in self._enum_child_windows(event_hwnd):
                acc = self._get_iaccessible(child)
                if acc is None:
                    continue
                items: list[AccessibleItem] = []
                self._collect_acc_items(acc, max_depth=2, out=items)
                if any("Event(" in item.name or item.name == "TabItem0" for item in items):
                    return child
        return None

    def _find_event_editor_hwnd(self, event_hwnd: int) -> int | None:
        w = self._load_win32()
        best_hwnd: int | None = None
        best_area = 0
        for child in self._enum_child_windows(event_hwnd):
            cls = w["win32gui"].GetClassName(child)
            txt = w["win32gui"].GetWindowText(child)
            if "BUTTON" in cls.upper() or "STATIC" in cls.upper() or txt in ("bar6", "superTabControl2"):
                continue
            if self._enum_child_windows(child):
                continue
            left, top, right, bottom = w["win32gui"].GetWindowRect(child)
            width, height = right - left, bottom - top
            # Exclude narrow scrollbars
            if width < 100 or height < 40:
                continue
            area = width * height
            if area > best_area:
                best_area = area
                best_hwnd = child
        return best_hwnd

    def _find_largest_blank_child(self, parent_hwnd: int) -> int | None:
        w = self._load_win32()
        best_hwnd: int | None = None
        best_area = 0
        for child in self._enum_child_windows(parent_hwnd):
            if w["win32gui"].GetWindowText(child):
                continue
            if self._enum_child_windows(child):
                continue
            left, top, right, bottom = w["win32gui"].GetWindowRect(child)
            width, height = right - left, bottom - top
            if width < 60 or height < 60:
                continue
            area = width * height
            if area > best_area:
                best_area = area
                best_hwnd = child
        return best_hwnd

    def _is_real_dialog(self, hwnd: int, main_hwnd: int) -> bool:
        w = self._load_win32()
        if hwnd == main_hwnd:
            return False
        cls = w["win32gui"].GetClassName(hwnd)
        if cls in IGNORED_DIALOG_CLASSES:
            return False
        left, top, right, bottom = w["win32gui"].GetWindowRect(hwnd)
        if (right - left) < MIN_DIALOG_WIDTH or (bottom - top) < MIN_DIALOG_HEIGHT:
            return False
        return cls == "#32770" or bool(w["win32gui"].GetWindowText(hwnd).strip())

    def _build_state(self) -> EditorState:
        w = self._load_win32()
        if self._main_hwnd is None or not w["win32gui"].IsWindow(self._main_hwnd):
            return EditorState(
                running=False,
                attached=False,
                pid=None,
                window_title=None,
                project_path=self._project_path,
                editor_path=self._editor_path,
                panels=(),
            )
        panels: list[PanelRect] = []
        for name in TRACKED_PANELS:
            ph = self._find_panel_hwnd(name)
            if ph is not None:
                panels.append(self._panel_rect_from_hwnd(name, ph))
        return EditorState(
            running=True,
            attached=True,
            pid=self._pid,
            window_title=w["win32gui"].GetWindowText(self._main_hwnd),
            project_path=self._project_path,
            editor_path=self._editor_path,
            panels=tuple(panels),
        )

    def launch(
        self,
        editor_path: str | None = None,
        project_path: str | None = None,
    ) -> EditorState:
        _ensure_windows()
        resolved = resolve_editor_path(editor_path)
        if resolved is None:
            raise EditorError(
                "Could not find Nextion Editor executable. "
                "Pass editor_path or set NEXTION_EDITOR_PATH."
            )
        args = [str(resolved)]
        if project_path is not None and project_path.strip():
            proj = Path(project_path.strip())
            if not proj.is_file():
                raise FileNotFoundError(f"Project file not found: {project_path}")
            args.append(str(proj))
            self._project_path = str(proj)

        proc = subprocess.Popen(args)
        self._pid = proc.pid
        self._editor_path = str(resolved)
        return self.attach(timeout=15.0)

    def attach(self, timeout: float = 5.0) -> EditorState:
        w = self._load_win32()
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            candidates = self._enum_top_windows(pid=self._pid)
            if not candidates and self._pid is not None:
                candidates = self._enum_top_windows(pid=None)
            for hwnd in candidates:
                title = w["win32gui"].GetWindowText(hwnd)
                cls = w["win32gui"].GetClassName(hwnd)
                if "Nextion Editor" in title and cls.startswith("WindowsForms10.Window"):
                    self._main_hwnd = hwnd
                    _, win_pid = w["win32process"].GetWindowThreadProcessId(hwnd)
                    self._pid = win_pid
                    state = self._build_state()
                    # Wait for DotNetBar dock panels and main toolbar to finish initializing
                    while (
                        not any(p.name == "bar6" for p in state.panels)
                        and time.monotonic() < deadline
                    ):
                        time.sleep(0.25)
                        state = self._build_state()
                    return state
            time.sleep(0.25)
        raise EditorNotRunningError(
            f"No visible 'Nextion Editor' window found within {timeout:.1f}s."
        )

    def is_attached(self) -> bool:
        if sys.platform != "win32" or self._main_hwnd is None:
            return False
        w = self._load_win32()
        return bool(w["win32gui"].IsWindow(self._main_hwnd))

    def get_state(self) -> EditorState:
        _ensure_windows()
        return self._build_state()

    def get_panel_rect(self, panel_name: str) -> PanelRect | None:
        hwnd = self._find_panel_hwnd(panel_name)
        if hwnd is None:
            return None
        return self._panel_rect_from_hwnd(panel_name, hwnd)

    def list_accessible_items(
        self,
        panel_name: str,
        max_depth: int = 4,
    ) -> list[AccessibleItem]:
        hwnd = self._find_panel_hwnd(panel_name)
        if hwnd is None:
            return []
        items: list[AccessibleItem] = []
        with self._com_context():
            acc = self._get_iaccessible(hwnd)
            if acc is not None:
                self._collect_acc_items(acc, max_depth=max_depth, out=items)
        return items

    def _post_click(self, hwnd: int, screen_x: int, screen_y: int, double: bool = False) -> None:
        w = self._load_win32()
        cx, cy = w["win32gui"].ScreenToClient(hwnd, (screen_x, screen_y))
        lparam = w["win32api"].MAKELONG(cx, cy)
        w["win32gui"].PostMessage(hwnd, w["win32con"].WM_MOUSEMOVE, 0, lparam)
        time.sleep(0.02)
        w["win32gui"].PostMessage(hwnd, w["win32con"].WM_LBUTTONDOWN, w["win32con"].MK_LBUTTON, lparam)
        time.sleep(0.03)
        w["win32gui"].PostMessage(hwnd, w["win32con"].WM_LBUTTONUP, 0, lparam)
        if double:
            time.sleep(0.03)
            w["win32gui"].PostMessage(
                hwnd,
                w["win32con"].WM_LBUTTONDBLCLK,
                w["win32con"].MK_LBUTTON,
                lparam,
            )
            time.sleep(0.03)
            w["win32gui"].PostMessage(hwnd, w["win32con"].WM_LBUTTONUP, 0, lparam)

    def _try_foreground_window(self) -> None:
        if self._main_hwnd is None:
            return
        w = self._load_win32()
        attached = False
        cur_tid = 0
        fg_tid = 0
        try:
            user32 = ctypes.windll.user32
            if user32.IsIconic(self._main_hwnd):
                user32.ShowWindow(self._main_hwnd, SW_RESTORE)
            fg_hwnd = user32.GetForegroundWindow()
            cur_tid = ctypes.windll.kernel32.GetCurrentThreadId()
            if fg_hwnd and fg_hwnd != self._main_hwnd:
                fg_tid = user32.GetWindowThreadProcessId(fg_hwnd, None)
                if fg_tid and fg_tid != cur_tid:
                    attached = bool(user32.AttachThreadInput(cur_tid, fg_tid, True))
            user32.BringWindowToTop(self._main_hwnd)
            user32.SetForegroundWindow(self._main_hwnd)
        except w["com_errors"]:
            pass
        finally:
            if attached and cur_tid and fg_tid:
                try:
                    ctypes.windll.user32.AttachThreadInput(cur_tid, fg_tid, False)
                except w["com_errors"]:
                    pass

    def _try_interactive_click(self, x: int, y: int, double: bool = False) -> bool:
        w = self._load_win32()
        try:
            w["win32api"].SetCursorPos((x, y))
            time.sleep(0.02)
            w["win32api"].mouse_event(w["win32con"].MOUSEEVENTF_LEFTDOWN, x, y, 0, 0)
            time.sleep(0.03)
            w["win32api"].mouse_event(w["win32con"].MOUSEEVENTF_LEFTUP, x, y, 0, 0)
            if double:
                time.sleep(0.04)
                w["win32api"].mouse_event(w["win32con"].MOUSEEVENTF_LEFTDOWN, x, y, 0, 0)
                time.sleep(0.03)
                w["win32api"].mouse_event(w["win32con"].MOUSEEVENTF_LEFTUP, x, y, 0, 0)
            return True
        except w["com_errors"]:
            return False

    def click_point(self, x: int, y: int) -> None:
        w = self._load_win32()
        self._try_foreground_window()
        if self._try_interactive_click(x, y, double=False):
            return
        target = w["win32gui"].WindowFromPoint((x, y)) or self._require_main_hwnd()
        self._post_click(target, x, y, double=False)

    def double_click_point(self, x: int, y: int) -> None:
        w = self._load_win32()
        self._try_foreground_window()
        if self._try_interactive_click(x, y, double=True):
            return
        target = w["win32gui"].WindowFromPoint((x, y)) or self._require_main_hwnd()
        self._post_click(target, x, y, double=True)

    def click_accessible_item(self, panel_name: str, item_name: str) -> bool:
        hwnd = self._find_panel_hwnd(panel_name)
        if hwnd is None:
            return False
        w = self._load_win32()
        with self._com_context():
            acc = self._get_iaccessible(hwnd)
            if acc is None:
                return False
            match = self._find_acc_target(acc, item_name, max_depth=5)
            if match is None:
                return False
            target_acc, child_id, (x, y, width, height) = match
            # DotNetBar superTabControl2 tabs ignore accDoDefaultAction; click the innermost tab strip.
            if panel_name.strip() == "Event/tabs":
                tx, ty = x + width // 2, y + height // 2
                target_hwnd = hwnd
                for child in self._enum_child_windows(hwnd):
                    left, top, right, bottom = w["win32gui"].GetWindowRect(child)
                    if left <= tx <= right and top <= ty <= bottom and (bottom - top) <= 45:
                        target_hwnd = child
                self._post_click(target_hwnd, tx, ty)
                return True
            try:
                target_acc.accDoDefaultAction(w["VARIANT"](child_id))
                return True
            except w["com_errors"]:
                self._post_click(hwnd, x + width // 2, y + height // 2)
                return True

    def send_keys(self, keys: str) -> None:
        _ensure_windows()
        if not keys:
            return
        self._try_foreground_window()
        lower = keys.strip().lower()
        if "+" in lower and all(part.strip() in VK_MAP or len(part.strip()) == 1 for part in lower.split("+")):
            parts = [part.strip() for part in lower.split("+")]
            vks = [VK_MAP[p] if p in VK_MAP else ord(p.upper()) for p in parts]
            for vk in vks:
                _send_vk(vk, key_up=False)
                time.sleep(0.01)
            for vk in reversed(vks):
                _send_vk(vk, key_up=True)
                time.sleep(0.01)
            return
        if lower in VK_MAP:
            vk = VK_MAP[lower]
            _send_vk(vk, key_up=False)
            time.sleep(0.01)
            _send_vk(vk, key_up=True)
            return
        for ch in keys:
            _send_unicode_char(ch)
            time.sleep(0.005)

    def set_clipboard(self, text: str) -> None:
        w = self._load_win32()
        cb = w["win32clipboard"]
        last_exc: Exception | None = None
        for _ in range(3):
            try:
                cb.OpenClipboard()
                try:
                    cb.EmptyClipboard()
                    cb.SetClipboardText(text, w["win32con"].CF_UNICODETEXT)
                finally:
                    cb.CloseClipboard()
                return
            except w["com_errors"] as exc:
                last_exc = exc
                time.sleep(0.05)
        raise EditorError(f"Failed to write clipboard: {last_exc}") from last_exc

    def get_clipboard(self) -> str:
        w = self._load_win32()
        cb = w["win32clipboard"]
        last_exc: Exception | None = None
        for _ in range(3):
            try:
                cb.OpenClipboard()
                try:
                    if not cb.IsClipboardFormatAvailable(w["win32con"].CF_UNICODETEXT):
                        return ""
                    return str(cb.GetClipboardData(w["win32con"].CF_UNICODETEXT) or "")
                finally:
                    cb.CloseClipboard()
            except w["com_errors"] as exc:
                last_exc = exc
                time.sleep(0.05)
        raise EditorError(f"Failed to read clipboard: {last_exc}") from last_exc

    def read_window_text(self, panel_name: str, class_contains: str | None = None) -> str:
        w = self._load_win32()
        hwnd = self._find_panel_hwnd(panel_name)
        if hwnd is None:
            return ""
        if class_contains:
            nested = self._find_child_by_class(hwnd, class_contains)
            if nested is not None:
                hwnd = nested
        length = w["win32gui"].SendMessage(hwnd, w["win32con"].WM_GETTEXTLENGTH, 0, 0)
        if length <= 0:
            return ""
        buf = ctypes.create_unicode_buffer(length + 2)
        w["win32gui"].SendMessage(hwnd, w["win32con"].WM_GETTEXT, length + 1, buf)
        return buf.value

    def get_combobox_items(self, panel_name: str) -> list[str]:
        w = self._load_win32()
        hwnd = self._find_panel_hwnd(panel_name)
        if hwnd is None:
            return []
        if "COMBOBOX" not in w["win32gui"].GetClassName(hwnd).upper():
            nested = self._find_child_by_class(hwnd, "COMBOBOX")
            if nested is None:
                return []
            hwnd = nested
        count = w["win32gui"].SendMessage(hwnd, w["win32con"].CB_GETCOUNT, 0, 0)
        items: list[str] = []
        for idx in range(max(0, count)):
            length = w["win32gui"].SendMessage(hwnd, w["win32con"].CB_GETLBTEXTLEN, idx, 0)
            if length < 0:
                continue
            buf = ctypes.create_unicode_buffer(length + 2)
            w["win32gui"].SendMessage(hwnd, w["win32con"].CB_GETLBTEXT, idx, buf)
            items.append(buf.value)
        return items

    def select_combobox_item(self, panel_name: str, item_text: str) -> bool:
        w = self._load_win32()
        hwnd = self._find_panel_hwnd(panel_name)
        if hwnd is None:
            return False
        if "COMBOBOX" not in w["win32gui"].GetClassName(hwnd).upper():
            nested = self._find_child_by_class(hwnd, "COMBOBOX")
            if nested is None:
                return False
            hwnd = nested
        items = self.get_combobox_items(panel_name)
        match_idx = next(
            (i for i, text in enumerate(items) if text.strip().lower() == item_text.strip().lower()),
            None,
        )
        if match_idx is None:
            return False
        w["win32gui"].SendMessage(hwnd, w["win32con"].CB_SETCURSEL, match_idx, 0)
        parent = w["win32gui"].GetParent(hwnd)
        ctrl_id = w["win32gui"].GetDlgCtrlID(hwnd)
        if parent:
            # WinForms ComboBox requires CBN_SELENDOK (9) before CBN_SELCHANGE (1)
            for code in (CBN_SELENDOK, CBN_SELCHANGE):
                wparam = w["win32api"].MAKELONG(ctrl_id, code)
                w["win32gui"].SendMessage(parent, w["win32con"].WM_COMMAND, wparam, hwnd)
        return True

    def capture_region(self, rect: PanelRect, region_name: str) -> ScreenshotResult:
        w = self._load_win32()
        main_hwnd = self._require_main_hwnd()
        win_left, win_top, win_right, win_bottom = w["win32gui"].GetWindowRect(main_hwnd)
        win_w, win_h = win_right - win_left, win_bottom - win_top
        if win_w <= 0 or win_h <= 0:
            raise EditorError("Nextion Editor window has zero size; restore it before capturing.")

        hwnd_dc = w["win32gui"].GetWindowDC(main_hwnd)
        mfc_dc = w["win32ui"].CreateDCFromHandle(hwnd_dc)
        save_dc = mfc_dc.CreateCompatibleDC()
        bitmap = w["win32ui"].CreateBitmap()
        bitmap.CreateCompatibleBitmap(mfc_dc, win_w, win_h)
        save_dc.SelectObject(bitmap)
        try:
            res = ctypes.windll.user32.PrintWindow(
                main_hwnd,
                save_dc.GetSafeHdc(),
                PW_RENDERFULLCONTENT,
            )
            if res != 1:
                raise EditorError("PrintWindow failed to capture Nextion Editor window.")
            info = bitmap.GetInfo()
            bits = bitmap.GetBitmapBits(True)
            img = Image.frombuffer(
                "RGB",
                (info["bmWidth"], info["bmHeight"]),
                bits,
                "raw",
                "BGRX",
                0,
                1,
            )
        finally:
            w["win32gui"].DeleteObject(bitmap.GetHandle())
            save_dc.DeleteDC()
            mfc_dc.DeleteDC()
            w["win32gui"].ReleaseDC(main_hwnd, hwnd_dc)

        if region_name not in ("window", "main"):
            crop_left = max(0, rect.x - win_left)
            crop_top = max(0, rect.y - win_top)
            crop_right = min(img.width, crop_left + rect.width)
            crop_bottom = min(img.height, crop_top + rect.height)
            if crop_right > crop_left and crop_bottom > crop_top:
                img = img.crop((crop_left, crop_top, crop_right, crop_bottom))

        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return ScreenshotResult(
            width=img.width,
            height=img.height,
            region=region_name,
            png_bytes=buf.getvalue(),
        )

    def wait_for_dialog(
        self,
        title_contains: str | None = None,
        timeout: float = 5.0,
    ) -> PanelRect | None:
        w = self._load_win32()
        main_hwnd = self._require_main_hwnd()
        needle = title_contains.strip().lower() if title_contains else None
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            for hwnd in self._enum_top_windows(pid=self._pid):
                if not self._is_real_dialog(hwnd, main_hwnd):
                    continue
                title = w["win32gui"].GetWindowText(hwnd)
                if needle is None or needle in title.lower():
                    return self._panel_rect_from_hwnd(title or "#32770", hwnd)
            time.sleep(0.15)
        return None

    def _find_file_dialog_edit(self, dlg_hwnd: int) -> int | None:
        w = self._load_win32()
        for child in self._enum_child_windows(dlg_hwnd):
            if w["win32gui"].GetClassName(child) != "Edit":
                continue
            parent1 = w["win32gui"].GetParent(child)
            parent2 = w["win32gui"].GetParent(parent1) if parent1 else 0
            # Strictly target FloatNotifySink -> ComboBox -> Edit (never ComboBoxEx32 Address bar!)
            if (
                parent1
                and parent2
                and w["win32gui"].GetClassName(parent1) == "ComboBox"
                and w["win32gui"].GetClassName(parent2) == "FloatNotifySink"
            ):
                return child
        fallback = w["win32gui"].GetDlgItem(dlg_hwnd, COMBOBOX_ID_FILENAME_FALLBACK)
        return fallback or None

    def submit_file_dialog(self, file_path: str, timeout: float = 5.0) -> bool:
        w = self._load_win32()
        main_hwnd = self._require_main_hwnd()
        deadline = time.monotonic() + timeout
        dlg_hwnd: int | None = None
        while time.monotonic() < deadline:
            for hwnd in self._enum_top_windows(pid=self._pid):
                if hwnd != main_hwnd and w["win32gui"].GetClassName(hwnd) == "#32770":
                    dlg_hwnd = hwnd
                    break
            if dlg_hwnd is not None:
                break
            time.sleep(0.15)
        if dlg_hwnd is None:
            return False

        edit_hwnd = self._find_file_dialog_edit(dlg_hwnd)
        if edit_hwnd is None:
            return False

        w["win32gui"].SendMessage(edit_hwnd, w["win32con"].WM_SETTEXT, 0, file_path)
        time.sleep(0.2)

        ok_btn = w["win32gui"].GetDlgItem(dlg_hwnd, 1)
        if not ok_btn:
            for child in self._enum_child_windows(dlg_hwnd):
                if w["win32gui"].GetClassName(child) == "Button":
                    label = w["win32gui"].GetWindowText(child).replace("&", "").strip().lower()
                    if label in SUBMIT_BUTTON_LABELS:
                        ok_btn = child
                        break

        if ok_btn:
            w["win32gui"].PostMessage(ok_btn, w["win32con"].BM_CLICK, 0, 0)
        else:
            w["win32gui"].PostMessage(edit_hwnd, w["win32con"].WM_KEYDOWN, w["win32con"].VK_RETURN, 0)
            w["win32gui"].PostMessage(edit_hwnd, w["win32con"].WM_KEYUP, w["win32con"].VK_RETURN, 0)

        close_deadline = time.monotonic() + timeout
        while time.monotonic() < close_deadline:
            if not w["win32gui"].IsWindow(dlg_hwnd) or not w["win32gui"].IsWindowVisible(dlg_hwnd):
                if Path(file_path).suffix.lower() == ".hmi":
                    self._project_path = file_path
                return True
            time.sleep(0.15)
        return False

    def read_dialog_text(self, dialog: PanelRect) -> str:
        """Read text from a modal dialog's `RichEdit20W` or `STATIC` child controls."""
        w = self._load_win32()
        if not w["win32gui"].IsWindow(dialog.hwnd):
            return ""
        parts: list[str] = []
        for child in self._enum_child_windows(dialog.hwnd):
            cls = w["win32gui"].GetClassName(child).upper()
            if "RICHEDIT" not in cls:
                continue
            length = w["win32gui"].SendMessage(child, w["win32con"].WM_GETTEXTLENGTH, 0, 0)
            if length > 0:
                buf = ctypes.create_unicode_buffer(length + 2)
                w["win32gui"].SendMessage(child, w["win32con"].WM_GETTEXT, length + 1, buf)
                if buf.value.strip():
                    parts.append(buf.value.strip())
        if parts:
            return "\n".join(parts)
        for child in self._enum_child_windows(dialog.hwnd):
            cls = w["win32gui"].GetClassName(child).upper()
            if "STATIC" in cls:
                text = w["win32gui"].GetWindowText(child).strip()
                if text and text not in ("Nextion Editor", "X"):
                    parts.append(text)
        return "\n".join(parts)

    def close_dialog(self, dialog: PanelRect, button_text: str | None = None) -> bool:
        w = self._load_win32()
        if not w["win32gui"].IsWindow(dialog.hwnd):
            return True
        if button_text:
            target = button_text.replace("&", "").strip().lower()
            for child in self._enum_child_windows(dialog.hwnd):
                label = w["win32gui"].GetWindowText(child).replace("&", "").strip().lower()
                if label == target:
                    if w["win32gui"].GetClassName(child) == "Button":
                        w["win32gui"].PostMessage(child, w["win32con"].BM_CLICK, 0, 0)
                    else:
                        left, top, right, bottom = w["win32gui"].GetWindowRect(child)
                        self._post_click(child, (left + right) // 2, (top + bottom) // 2)
                    return True
            with self._com_context():
                acc = self._get_iaccessible(dialog.hwnd)
                if acc is not None:
                    match = self._find_acc_target(acc, button_text, max_depth=4)
                    if match is not None:
                        target_acc, child_id, (x, y, width, height) = match
                        try:
                            target_acc.accDoDefaultAction(w["VARIANT"](child_id))
                            return True
                        except w["com_errors"]:
                            self._post_click(dialog.hwnd, x + width // 2, y + height // 2)
                            return True
            return False
        w["win32gui"].PostMessage(dialog.hwnd, w["win32con"].WM_CLOSE, 0, 0)
        return True

    def _collect_acc_buttons(
        self,
        acc: Any,
        max_depth: int = 4,
    ) -> list[tuple[Any, int, str, tuple[int, int, int, int]]]:
        out: list[tuple[Any, int, str, tuple[int, int, int, int]]] = []

        def rec(node: Any, depth: int) -> None:
            if depth > max_depth:
                return
            for kid_acc, kid_id in self._acc_children(node):
                name, _val, role, rect = self._acc_info(kid_acc, kid_id)
                if role == 0x2B and rect[2] > 0 and rect[3] > 0:
                    out.append((kid_acc, kid_id, name, rect))
                elif kid_id == CHILDID_SELF:
                    rec(kid_acc, depth + 1)

        rec(acc, 0)
        return out

    def configure_new_project_dialog(
        self,
        series_index: int = 0,
        model_index: int = 0,
        direction_index: int = 1,
        timeout: float = 5.0,
    ) -> bool:
        """Select device series, model, and display orientation in Nextion's `Setting` dialog."""
        w = self._load_win32()
        dlg = self.wait_for_dialog("Setting", timeout=timeout)
        if dlg is None:
            return False

        with self._com_context():
            # 1) Select series button inside itemPanel1
            panel1 = self._find_named_child(dlg.hwnd, "itemPanel1")
            if panel1 is not None:
                acc1 = self._get_iaccessible(panel1)
                if acc1 is not None:
                    kids1 = self._acc_children(acc1)
                    if 0 <= series_index < len(kids1):
                        k_acc, k_id = kids1[series_index]
                        try:
                            k_acc.accDoDefaultAction(w["VARIANT"](k_id))
                        except w["com_errors"]:
                            _, _, _, (kx, ky, kw, kh) = self._acc_info(k_acc, k_id)
                            self._post_click(panel1, kx + kw // 2, ky + kh // 2)
                        time.sleep(0.3)

            # 2) Select model button recursively inside itemPanel4 (wrapped in role=0x14 container)
            panel4 = self._find_named_child(dlg.hwnd, "itemPanel4")
            if panel4 is not None:
                acc4 = self._get_iaccessible(panel4)
                if acc4 is not None:
                    model_btns = self._collect_acc_buttons(acc4, max_depth=4)
                    if 0 <= model_index < len(model_btns):
                        m_acc, m_id, _nm, (mx, my, mw, mh) = model_btns[model_index]
                        try:
                            m_acc.accDoDefaultAction(w["VARIANT"](m_id))
                        except w["com_errors"]:
                            self._post_click(panel4, mx + mw // 2, my + mh // 2)
                        time.sleep(0.3)

            # 3) Switch Setting tab strip from Device -> Display via direct PostMessage click
            dacc = self._get_iaccessible(dlg.hwnd)
            if dacc is not None:
                disp = self._find_acc_target(dacc, "Display", max_depth=6)
                if disp is not None:
                    _, _, (tx, ty, tw, th) = disp
                    for ch in self._enum_child_windows(dlg.hwnd):
                        left, top, right, bottom = w["win32gui"].GetWindowRect(ch)
                        if left <= tx + 10 <= right and top <= ty + 10 <= bottom and (right - left) < 120:
                            self._post_click(ch, tx + tw // 2, ty + th // 2)
                            break
                    time.sleep(0.4)

            # 4) Select display direction (0=0°, 1=90°, 2=180°, 3=270°) inside itemPanel3
            panel3 = self._find_named_child(dlg.hwnd, "itemPanel3")
            if panel3 is not None:
                acc3 = self._get_iaccessible(panel3)
                if acc3 is not None:
                    dir_btns = self._collect_acc_buttons(acc3, max_depth=4)
                    if 0 <= direction_index < len(dir_btns):
                        o_acc, o_id, _onm, (ox, oy, ow, oh) = dir_btns[direction_index]
                        self._post_click(panel3, ox + ow // 2, oy + oh // 2)
                        try:
                            o_acc.accDoDefaultAction(w["VARIANT"](o_id))
                        except w["com_errors"]:
                            pass
                        time.sleep(0.3)

        self.close_dialog(dlg, button_text="OK")
        close_deadline = time.monotonic() + timeout
        while time.monotonic() < close_deadline:
            if not w["win32gui"].IsWindow(dlg.hwnd) or not w["win32gui"].IsWindowVisible(dlg.hwnd):
                return True
            time.sleep(0.15)
        return False

    def _find_dgv_row_and_cell(
        self,
        attr_name: str,
    ) -> tuple[AccessibleItem | None, AccessibleItem | None]:
        target = attr_name.strip().lower()
        items = self.list_accessible_items("Attribute/DataGridView", max_depth=4)
        row = next(
            (
                item
                for item in items
                if item.role.lower() == "0x1c"
                and ";" in item.value
                and item.value.split(";", 1)[0].strip().lower() == target
            ),
            None,
        )
        if row is None:
            row = next(
                (item for item in items if item.name.strip().lower() == target),
                None,
            )
        if row is None or row.width <= 0 or row.height <= 0:
            return None, None
        cell = next(
            (
                candidate
                for candidate in items
                if candidate.role.lower() == "0x1d"
                and abs(candidate.y - row.y) <= 2
                and candidate.x > row.x + 10
            ),
            None,
        )
        return row, cell

    def _find_inline_dgv_editor(
        self,
        attribute_hwnd: int,
        dgv_rect: PanelRect,
    ) -> tuple[int | None, int | None]:
        """Locate visible inline ComboBox/Edit controls spawned inside the Attribute panel."""
        w = self._load_win32()
        cb_hwnd: int | None = None
        ed_hwnd: int | None = None
        for child in self._enum_child_windows(attribute_hwnd):
            if not w["win32gui"].IsWindowVisible(child):
                continue
            cls = w["win32gui"].GetClassName(child).upper()
            if "COMBOBOX" not in cls and "EDIT" not in cls:
                continue
            _left, top, _right, _bottom = w["win32gui"].GetWindowRect(child)
            if top < dgv_rect.y or top > dgv_rect.y + dgv_rect.height:
                continue
            if "COMBOBOX" in cls and cb_hwnd is None:
                cb_hwnd = child
            elif "EDIT" in cls and ed_hwnd is None:
                ed_hwnd = child
        return cb_hwnd, ed_hwnd

    def _read_combobox_hwnd_items(self, combo_hwnd: int) -> list[str]:
        w = self._load_win32()
        count = w["win32gui"].SendMessage(combo_hwnd, w["win32con"].CB_GETCOUNT, 0, 0)
        items: list[str] = []
        for idx in range(max(0, count)):
            length = w["win32gui"].SendMessage(combo_hwnd, w["win32con"].CB_GETLBTEXTLEN, idx, 0)
            if length < 0:
                continue
            buf = ctypes.create_unicode_buffer(length + 2)
            w["win32gui"].SendMessage(combo_hwnd, w["win32con"].CB_GETLBTEXT, idx, buf)
            items.append(buf.value)
        return items

    def _scroll_dgv_row_into_view(
        self,
        dgv_hwnd: int,
        attr_name: str,
    ) -> tuple[AccessibleItem | None, AccessibleItem | None]:
        w = self._load_win32()
        dgv_rect = self._panel_rect_from_hwnd("Attribute/DataGridView", dgv_hwnd)
        for _ in range(12):
            row, cell = self._find_dgv_row_and_cell(attr_name)
            if row is None:
                return None, None
            ref = cell if cell is not None else row
            top_ok = ref.y >= dgv_rect.y + 2
            bottom_ok = ref.y + ref.height <= dgv_rect.y + dgv_rect.height - 2
            if top_ok and bottom_ok:
                return row, cell
            delta = WHEEL_DELTA * 2 if not top_ok else -WHEEL_DELTA * 2
            center_x = dgv_rect.x + dgv_rect.width // 2
            center_y = dgv_rect.y + dgv_rect.height // 2
            wparam = (delta & 0xFFFF) << 16
            lparam = (center_y << 16) | (center_x & 0xFFFF)
            w["win32gui"].SendMessage(dgv_hwnd, w["win32con"].WM_MOUSEWHEEL, wparam, lparam)
            time.sleep(0.08)
        row, cell = self._find_dgv_row_and_cell(attr_name)
        if row is None:
            return None, None
        ref = cell if cell is not None else row
        if ref.y < dgv_rect.y or ref.y + ref.height > dgv_rect.y + dgv_rect.height:
            return row, None
        return row, cell

    def edit_attribute_cell(self, attr_name: str, value: str) -> bool | None:
        """Scroll, edit, and commit a cell inside `Attribute/DataGridView` via Win32 messages.

        Returns `None` if the attribute row does not exist, `True` if edited, or `False`
        if the row exists but could not be scrolled into view or committed.
        """
        w = self._load_win32()
        attr_hwnd = self._find_panel_hwnd("Attribute")
        dgv_hwnd = self._find_panel_hwnd("Attribute/DataGridView")
        if attr_hwnd is None or dgv_hwnd is None:
            return None

        row, cell = self._scroll_dgv_row_into_view(dgv_hwnd, attr_name)
        if row is None:
            return None
        dgv_rect = self._panel_rect_from_hwnd("Attribute/DataGridView", dgv_hwnd)
        if cell is None:
            if row.y < dgv_rect.y or row.y + row.height > dgv_rect.y + dgv_rect.height:
                return False
            click_x = dgv_rect.x + int(dgv_rect.width * 0.72)
            click_y = row.y + row.height // 2
        else:
            click_x = cell.x + cell.width // 2
            click_y = cell.y + cell.height // 2

        self._post_click(dgv_hwnd, click_x, click_y, double=False)
        time.sleep(0.12)
        cb_hwnd, ed_hwnd = self._find_inline_dgv_editor(attr_hwnd, dgv_rect)
        if cb_hwnd is None and ed_hwnd is None:
            self._post_click(dgv_hwnd, click_x, click_y, double=True)
            time.sleep(0.12)
            cb_hwnd, ed_hwnd = self._find_inline_dgv_editor(attr_hwnd, dgv_rect)

        if cb_hwnd is not None and ed_hwnd is None:
            options = self._read_combobox_hwnd_items(cb_hwnd)
            match_idx = next(
                (i for i, opt in enumerate(options) if opt.strip().lower() == value.strip().lower()),
                None,
            )
            if match_idx is None:
                w["win32gui"].PostMessage(
                    cb_hwnd, w["win32con"].WM_KEYDOWN, w["win32con"].VK_ESCAPE, 0
                )
                return False
            w["win32gui"].SendMessage(cb_hwnd, w["win32con"].CB_SETCURSEL, match_idx, 0)
            parent = w["win32gui"].GetParent(cb_hwnd)
            ctrl_id = w["win32gui"].GetDlgCtrlID(cb_hwnd)
            if parent:
                for code in (CBN_SELENDOK, CBN_SELCHANGE):
                    wparam = w["win32api"].MAKELONG(ctrl_id, code)
                    w["win32gui"].SendMessage(parent, w["win32con"].WM_COMMAND, wparam, cb_hwnd)
            w["win32gui"].PostMessage(cb_hwnd, w["win32con"].WM_KEYDOWN, w["win32con"].VK_RETURN, 0)
            w["win32gui"].PostMessage(cb_hwnd, w["win32con"].WM_KEYUP, w["win32con"].VK_RETURN, 0)
            time.sleep(0.15)
            return True

        target = ed_hwnd or cb_hwnd
        if target is None:
            return False
        w["win32gui"].SendMessage(target, w["win32con"].WM_SETTEXT, 0, value)
        parent = w["win32gui"].GetParent(target)
        ctrl_id = w["win32gui"].GetDlgCtrlID(target)
        if parent:
            wparam = w["win32api"].MAKELONG(ctrl_id, EN_CHANGE)
            w["win32gui"].SendMessage(parent, w["win32con"].WM_COMMAND, wparam, target)
        w["win32gui"].PostMessage(target, w["win32con"].WM_KEYDOWN, w["win32con"].VK_RETURN, 0)
        w["win32gui"].PostMessage(target, w["win32con"].WM_KEYUP, w["win32con"].VK_RETURN, 0)
        time.sleep(0.15)
        return True

    def _read_checkbox_state(self, hwnd: int) -> bool:
        """Read WinForms/Win32 checkbox state via MSAA `STATE_SYSTEM_CHECKED` with BM_GETCHECK fallback."""
        w = self._load_win32()
        with self._com_context():
            acc = self._get_iaccessible(hwnd)
            if acc is not None:
                try:
                    state = int(acc.accState(w["VARIANT"](CHILDID_SELF)) or 0)
                    return bool(state & 0x10)
                except w["com_errors"]:
                    pass
        return bool(w["win32gui"].SendMessage(hwnd, BM_GETCHECK, 0, 0) == BST_CHECKED)

    def set_checkbox(self, panel_name: str, label: str, checked: bool) -> bool:
        """Set a Win32/WinForms BUTTON checkbox inside `panel_name` to `checked` idempotently."""
        w = self._load_win32()
        panel_hwnd = self._find_panel_hwnd(panel_name)
        if panel_hwnd is None:
            return False
        target = label.replace("&", "").strip().lower()
        for child in self._enum_child_windows(panel_hwnd):
            cls = w["win32gui"].GetClassName(child).upper()
            if "BUTTON" not in cls:
                continue
            text = w["win32gui"].GetWindowText(child).replace("&", "").strip().lower()
            if text != target:
                continue
            current = self._read_checkbox_state(child)
            if current != bool(checked):
                w["win32gui"].SendMessage(child, w["win32con"].BM_CLICK, 0, 0)
                time.sleep(0.08)
            updated = self._read_checkbox_state(child)
            return updated == bool(checked)
        return False

    def write_event_code(self, code: str) -> bool:
        """Write script text into `Event/editor`, working both foreground and headless."""
        w = self._load_win32()
        ev_hwnd = self._find_panel_hwnd("Event/editor")
        if ev_hwnd is None:
            return False
        left, top, right, bottom = w["win32gui"].GetWindowRect(ev_hwnd)
        self._try_foreground_window()
        if ctypes.windll.user32.GetForegroundWindow() == self._main_hwnd:
            self._post_click(ev_hwnd, left + min(40, max(10, (right - left) // 4)), top + 12)
            time.sleep(0.05)
            self.set_clipboard(code)
            self.send_keys("ctrl+a")
            self.send_keys("ctrl+v")
            time.sleep(0.1)
            return True

        # Non-foreground fallback: SendInput cannot target background windows,
        # so clear via posted navigation/backspace and type with WM_CHAR + VK_RETURN.
        self._post_click(ev_hwnd, max(left + 4, right - 12), max(top + 4, bottom - 12))
        time.sleep(0.05)
        for _ in range(40):
            w["win32gui"].PostMessage(ev_hwnd, w["win32con"].WM_KEYDOWN, w["win32con"].VK_DOWN, 0)
            w["win32gui"].PostMessage(ev_hwnd, w["win32con"].WM_KEYUP, w["win32con"].VK_DOWN, 0)
        w["win32gui"].PostMessage(ev_hwnd, w["win32con"].WM_KEYDOWN, w["win32con"].VK_END, 0)
        w["win32gui"].PostMessage(ev_hwnd, w["win32con"].WM_KEYUP, w["win32con"].VK_END, 0)
        for _ in range(400):
            w["win32gui"].PostMessage(ev_hwnd, w["win32con"].WM_KEYDOWN, w["win32con"].VK_BACK, 0)
            w["win32gui"].PostMessage(ev_hwnd, w["win32con"].WM_KEYUP, w["win32con"].VK_BACK, 0)
        time.sleep(0.08)

        normalized = code.replace("\r\n", "\n").replace("\r", "\n")
        for ch in normalized:
            if ch == "\n":
                w["win32gui"].PostMessage(
                    ev_hwnd, w["win32con"].WM_KEYDOWN, w["win32con"].VK_RETURN, 0
                )
                w["win32gui"].PostMessage(
                    ev_hwnd, w["win32con"].WM_KEYUP, w["win32con"].VK_RETURN, 0
                )
            else:
                w["win32gui"].PostMessage(ev_hwnd, w["win32con"].WM_CHAR, ord(ch), 0)
            time.sleep(0.004)
        time.sleep(0.12)
        return True

    def close_editor(self) -> None:
        """Close the attached Nextion Editor process cleanly (best effort)."""
        if sys.platform != "win32" or self._pid is None:
            return
        w = self._load_win32()
        if self._main_hwnd and w["win32gui"].IsWindow(self._main_hwnd):
            w["win32gui"].PostMessage(self._main_hwnd, w["win32con"].WM_CLOSE, 0, 0)
            time.sleep(0.5)
        try:
            handle = w["win32api"].OpenProcess(w["win32con"].PROCESS_TERMINATE, False, self._pid)
            w["win32api"].TerminateProcess(handle, 0)
            w["win32api"].CloseHandle(handle)
        except w["com_errors"]:
            pass
        self._main_hwnd = None
        self._pid = None
