"""Pure Nextion binary protocol framing, encoding, and validation helpers."""

from __future__ import annotations

import codecs
import re
import struct
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

TERMINATOR = b"\xff\xff\xff"
COMOK_PREFIX = b"comok "
MAX_RX_BUFFER_BYTES = 65536

STANDARD_BAUD_RATES: tuple[int, ...] = (
    9600,
    115200,
    57600,
    38400,
    19200,
    230400,
    256000,
    512000,
    921600,
    4800,
    2400,
    31250,
    250000,
)

STATUS_CODES: dict[int, str] = {
    0x00: "INVALID_INSTRUCTION",
    0x01: "INSTRUCTION_SUCCESSFUL",
    0x02: "INVALID_COMPONENT_ID",
    0x03: "INVALID_PAGE_ID",
    0x04: "INVALID_PICTURE_ID",
    0x05: "INVALID_FONT_ID",
    0x06: "INVALID_FILE_OPERATION",
    0x09: "INVALID_CRC",
    0x11: "INVALID_BAUD_RATE",
    0x12: "INVALID_WAVEFORM_ID_OR_CHANNEL",
    0x1A: "INVALID_VARIABLE_NAME_OR_ATTRIBUTE",
    0x1B: "INVALID_VARIABLE_OPERATION",
    0x1C: "ASSIGNMENT_FAILED",
    0x1D: "EEPROM_OPERATION_FAILED",
    0x1E: "INVALID_PARAMETER_QUANTITY",
    0x1F: "IO_OPERATION_FAILED",
    0x20: "INVALID_ESCAPE_CHARACTER",
    0x23: "VARIABLE_NAME_TOO_LONG",
    0x24: "SERIAL_BUFFER_OVERFLOW",
    0xFD: "TRANSPARENT_DATA_FINISHED",
    0xFE: "TRANSPARENT_DATA_READY",
}

SUCCESS_STATUS_CODES: frozenset[int] = frozenset({0x01, 0xFD, 0xFE})

SYSTEM_EVENT_CODES: dict[int, str] = {
    0x86: "auto_sleep",
    0x87: "auto_wake",
    0x88: "ready",
    0x89: "sd_upgrade",
}

_COMPONENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.\[\]]*$")
_ATTR_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_PAGE_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

_TOUCH_EVENT_OP = 0x65
_PAGE_ID_OP = 0x66
_TOUCH_COORD_AWAKE_OP = 0x67
_TOUCH_COORD_SLEEP_OP = 0x68
_STRING_DATA_OP = 0x70
_NUMERIC_DATA_OP = 0x71
_STARTUP_PREFIX = b"\x00\x00\x00\xff\xff\xff"


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass(frozen=True)
class DeviceInfo:
    """Device identification returned by Nextion `connect` / `comok`."""

    touch: bool
    reserved: str
    model: str
    firmware_version: str
    mcu_code: str
    serial_number: str
    flash_size_bytes: int | None
    raw: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "touch": self.touch,
            "reserved": self.reserved,
            "model": self.model,
            "firmware_version": self.firmware_version,
            "mcu_code": self.mcu_code,
            "serial_number": self.serial_number,
            "flash_size_bytes": self.flash_size_bytes,
            "raw": self.raw,
        }


@dataclass(frozen=True)
class StatusFrame:
    """Single-byte Nextion command status/return code."""

    code: int
    name: str
    ok: bool
    timestamp: str
    event_type: str = "status"

    def to_dict(self) -> dict[str, Any]:
        return {
            "event_type": self.event_type,
            "code": self.code,
            "code_hex": f"0x{self.code:02X}",
            "name": self.name,
            "ok": self.ok,
            "timestamp": self.timestamp,
        }


@dataclass(frozen=True)
class TouchEvent:
    """Component touch press/release event (`0x65`)."""

    page_id: int
    component_id: int
    pressed: bool
    timestamp: str
    event_type: str = "touch_event"

    def to_dict(self) -> dict[str, Any]:
        return {
            "event_type": self.event_type,
            "page_id": self.page_id,
            "component_id": self.component_id,
            "pressed": self.pressed,
            "action": "press" if self.pressed else "release",
            "timestamp": self.timestamp,
        }


@dataclass(frozen=True)
class TouchCoordinateEvent:
    """Raw touch coordinate event (`0x67` awake / `0x68` sleep)."""

    x: int
    y: int
    pressed: bool
    asleep: bool
    timestamp: str
    event_type: str = "touch_coordinate"

    def to_dict(self) -> dict[str, Any]:
        return {
            "event_type": self.event_type,
            "x": self.x,
            "y": self.y,
            "pressed": self.pressed,
            "action": "press" if self.pressed else "release",
            "asleep": self.asleep,
            "timestamp": self.timestamp,
        }


@dataclass(frozen=True)
class PageIdFrame:
    """Active page identifier (`0x66`)."""

    page_id: int
    timestamp: str
    event_type: str = "page_id"

    def to_dict(self) -> dict[str, Any]:
        return {
            "event_type": self.event_type,
            "page_id": self.page_id,
            "timestamp": self.timestamp,
        }


@dataclass(frozen=True)
class StringDataFrame:
    """String return value (`0x70`)."""

    value: str
    timestamp: str
    event_type: str = "string_data"

    def to_dict(self) -> dict[str, Any]:
        return {
            "event_type": self.event_type,
            "value": self.value,
            "timestamp": self.timestamp,
        }


@dataclass(frozen=True)
class NumericDataFrame:
    """Signed 32-bit little-endian numeric return value (`0x71`)."""

    value: int
    timestamp: str
    event_type: str = "numeric_data"

    def to_dict(self) -> dict[str, Any]:
        return {
            "event_type": self.event_type,
            "value": self.value,
            "timestamp": self.timestamp,
        }


@dataclass(frozen=True)
class SystemEvent:
    """Display lifecycle event (`0x00 0x00 0x00`, `0x86`-`0x89`)."""

    code: int
    name: str
    timestamp: str
    event_type: str = ""

    def __post_init__(self) -> None:
        if not self.event_type:
            object.__setattr__(self, "event_type", self.name)

    def to_dict(self) -> dict[str, Any]:
        return {
            "event_type": self.event_type,
            "code": self.code,
            "code_hex": f"0x{self.code:02X}",
            "name": self.name,
            "timestamp": self.timestamp,
        }


@dataclass(frozen=True)
class ConnectAckFrame:
    """Parsed `comok ...` handshake response."""

    device_info: DeviceInfo
    timestamp: str
    event_type: str = "connect_ack"

    def to_dict(self) -> dict[str, Any]:
        return {
            "event_type": self.event_type,
            "device_info": self.device_info.to_dict(),
            "timestamp": self.timestamp,
        }


@dataclass(frozen=True)
class RawFrame:
    """Fallback frame for custom `printh` / `print` or unrecognized payloads."""

    data_hex: str
    text: str
    timestamp: str
    event_type: str = "raw_frame"

    def to_dict(self) -> dict[str, Any]:
        return {
            "event_type": self.event_type,
            "data_hex": self.data_hex,
            "text": self.text,
            "timestamp": self.timestamp,
        }


NextionFrame = (
    StatusFrame
    | TouchEvent
    | TouchCoordinateEvent
    | PageIdFrame
    | StringDataFrame
    | NumericDataFrame
    | SystemEvent
    | ConnectAckFrame
    | RawFrame
)


def validate_encoding(encoding: str) -> str:
    """Validate and return a Python codec name."""
    if not isinstance(encoding, str) or not encoding.strip():
        raise ValueError("Encoding must be a non-empty string.")
    normalized = encoding.strip()
    try:
        codecs.lookup(normalized)
    except LookupError as exc:
        raise ValueError(f"Unsupported encoding: {encoding!r}") from exc
    return normalized


def encode_command(command: str, encoding: str = "utf-8") -> bytes:
    """Encode a Nextion command string and append the `0xFF 0xFF 0xFF` terminator."""
    codec = validate_encoding(encoding)
    if not isinstance(command, str) or not command.strip():
        raise ValueError("Command must be a non-empty string.")
    if "\x00" in command or "\r" in command or "\n" in command:
        raise ValueError("Command must not contain NUL, CR, or LF characters.")
    encoded = command.encode(codec)
    if 0xFF in encoded:
        raise ValueError(f"Encoded command contains forbidden 0xFF byte under encoding {codec!r}.")
    return encoded + TERMINATOR


def format_set_component(component: str, attribute: str, value: str | int) -> str:
    """Build a safe `component.attribute=value` Nextion assignment command."""
    if not _COMPONENT_RE.match(component):
        raise ValueError(f"Invalid component identifier: {component!r}")
    if not _ATTR_RE.match(attribute):
        raise ValueError(f"Invalid attribute identifier: {attribute!r}")
    if isinstance(value, bool):
        raise TypeError("Boolean values are not allowed; pass an int (0/1) or str.")
    if isinstance(value, int):
        return f"{component}.{attribute}={value}"
    if isinstance(value, str):
        if "\x00" in value:
            raise ValueError("String value must not contain NUL bytes.")
        escaped = value.replace("\\", "\\\\").replace('"', '\\"')
        escaped = escaped.replace("\r\n", "\n").replace("\r", "\n").replace("\n", "\\r")
        return f'{component}.{attribute}="{escaped}"'
    raise ValueError(f"Unsupported value type: {type(value).__name__}")


def format_get_value(target: str) -> str:
    """Build a validated `get <target>` command."""
    if not _COMPONENT_RE.match(target):
        raise ValueError(f"Invalid target identifier: {target!r}")
    return f"get {target}"


def format_set_page(page: str | int) -> str:
    """Build a validated `page <id|name>` command."""
    if isinstance(page, bool):
        raise TypeError("Page must be a non-negative int or valid page name, not bool.")
    if isinstance(page, int):
        if page < 0:
            raise ValueError("Page ID must be non-negative.")
        return f"page {page}"
    if isinstance(page, str) and _PAGE_NAME_RE.match(page):
        return f"page {page}"
    raise ValueError(f"Invalid page identifier: {page!r}")


def parse_comok(payload: bytes, encoding: str = "utf-8") -> DeviceInfo | None:
    """Parse a `comok ...` payload (without trailing terminator) into `DeviceInfo`."""
    if not payload.startswith(COMOK_PREFIX):
        return None
    raw = payload.decode(encoding, errors="replace")
    fields = raw[len(COMOK_PREFIX) :].split(",")
    parts = [field.strip() for field in fields]

    def _part(index: int) -> str:
        return parts[index] if index < len(parts) else ""

    flash_raw = _part(6)
    flash_size = int(flash_raw) if flash_raw.isdigit() else None
    return DeviceInfo(
        touch=(_part(0) == "1"),
        reserved=_part(1),
        model=_part(2),
        firmware_version=_part(3),
        mcu_code=_part(4),
        serial_number=_part(5),
        flash_size_bytes=flash_size,
        raw=raw,
    )


class FrameParser:
    """Stateful, opcode-aware streaming parser for Nextion serial frames."""

    def __init__(self, encoding: str = "utf-8", max_buffer_bytes: int = MAX_RX_BUFFER_BYTES) -> None:
        self._encoding = validate_encoding(encoding)
        self._max_buffer_bytes = max_buffer_bytes
        self._buf = bytearray()

    @property
    def encoding(self) -> str:
        return self._encoding

    def clear(self) -> None:
        self._buf.clear()

    def feed(self, chunk: bytes) -> list[NextionFrame]:
        if chunk:
            self._buf.extend(chunk)
            overflow = len(self._buf) - self._max_buffer_bytes
            if overflow > 0:
                del self._buf[:overflow]

        frames: list[NextionFrame] = []
        while self._buf:
            frame = self._parse_next()
            if frame is None:
                break
            frames.append(frame)
        return frames

    def _consume_raw_to_terminator(self) -> NextionFrame | None:
        idx = self._buf.find(TERMINATOR)
        if idx == -1:
            return None
        payload = bytes(self._buf[:idx])
        del self._buf[: idx + 3]
        return RawFrame(
            data_hex=payload.hex(" "),
            text=payload.decode(self._encoding, errors="replace"),
            timestamp=_utc_now_iso(),
        )

    def _parse_next(self) -> NextionFrame | None:
        buf = self._buf
        opcode = buf[0]

        if opcode == 0x00:
            if len(buf) < 4:
                return None
            if buf[1:4] == TERMINATOR:
                del buf[:4]
                return StatusFrame(
                    code=0x00,
                    name=STATUS_CODES[0x00],
                    ok=False,
                    timestamp=_utc_now_iso(),
                )
            if buf[1] == 0x00:
                if len(buf) < 6:
                    return None
                if buf[:6] == _STARTUP_PREFIX:
                    del buf[:6]
                    return SystemEvent(code=0x00, name="startup", timestamp=_utc_now_iso())
            return self._consume_raw_to_terminator()

        if opcode in STATUS_CODES or opcode in SYSTEM_EVENT_CODES:
            if len(buf) < 4:
                return None
            if buf[1:4] == TERMINATOR:
                del buf[:4]
                if opcode in STATUS_CODES:
                    return StatusFrame(
                        code=opcode,
                        name=STATUS_CODES[opcode],
                        ok=(opcode in SUCCESS_STATUS_CODES),
                        timestamp=_utc_now_iso(),
                    )
                return SystemEvent(
                    code=opcode,
                    name=SYSTEM_EVENT_CODES[opcode],
                    timestamp=_utc_now_iso(),
                )
            return self._consume_raw_to_terminator()

        if opcode == _TOUCH_EVENT_OP:
            if len(buf) >= 4 and buf[3] not in (0, 1):
                return self._consume_raw_to_terminator()
            if len(buf) < 7:
                return None
            if buf[4:7] == TERMINATOR:
                page_id = buf[1]
                component_id = buf[2]
                pressed = buf[3] == 1
                del buf[:7]
                return TouchEvent(
                    page_id=page_id,
                    component_id=component_id,
                    pressed=pressed,
                    timestamp=_utc_now_iso(),
                )
            return self._consume_raw_to_terminator()

        if opcode == _PAGE_ID_OP:
            if len(buf) < 5:
                return None
            if buf[2:5] == TERMINATOR:
                page_id = buf[1]
                del buf[:5]
                return PageIdFrame(page_id=page_id, timestamp=_utc_now_iso())
            return self._consume_raw_to_terminator()

        if opcode in (_TOUCH_COORD_AWAKE_OP, _TOUCH_COORD_SLEEP_OP):
            if len(buf) >= 6 and buf[5] not in (0, 1):
                return self._consume_raw_to_terminator()
            if len(buf) < 9:
                return None
            if buf[6:9] == TERMINATOR:
                x = (buf[1] << 8) | buf[2]
                y = (buf[3] << 8) | buf[4]
                pressed = buf[5] == 1
                del buf[:9]
                return TouchCoordinateEvent(
                    x=x,
                    y=y,
                    pressed=pressed,
                    asleep=(opcode == _TOUCH_COORD_SLEEP_OP),
                    timestamp=_utc_now_iso(),
                )
            return self._consume_raw_to_terminator()

        if opcode == _NUMERIC_DATA_OP:
            if len(buf) < 8:
                return None
            if buf[5:8] == TERMINATOR:
                (value,) = struct.unpack("<i", buf[1:5])
                del buf[:8]
                return NumericDataFrame(value=value, timestamp=_utc_now_iso())
            return self._consume_raw_to_terminator()

        if opcode == _STRING_DATA_OP:
            idx = buf.find(TERMINATOR, 1)
            if idx == -1:
                return None
            value = bytes(buf[1:idx]).decode(self._encoding, errors="replace")
            del buf[: idx + 3]
            return StringDataFrame(value=value, timestamp=_utc_now_iso())

        if opcode == COMOK_PREFIX[0]:
            prefix_len = min(len(buf), len(COMOK_PREFIX))
            if bytes(buf[:prefix_len]) == COMOK_PREFIX[:prefix_len]:
                if len(buf) < len(COMOK_PREFIX):
                    return None
                idx = buf.find(TERMINATOR, len(COMOK_PREFIX))
                if idx == -1:
                    return None
                payload = bytes(buf[:idx])
                del buf[: idx + 3]
                info = parse_comok(payload, encoding=self._encoding)
                if info is not None:
                    return ConnectAckFrame(device_info=info, timestamp=_utc_now_iso())
                return RawFrame(
                    data_hex=payload.hex(" "),
                    text=payload.decode(self._encoding, errors="replace"),
                    timestamp=_utc_now_iso(),
                )

        return self._consume_raw_to_terminator()
