"""Threaded serial client for live Nextion HMI display control."""

from __future__ import annotations

import threading
import time
from collections import deque
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol

import serial
from serial.tools import list_ports

from nextion_mcp.protocol import (
    STANDARD_BAUD_RATES,
    TERMINATOR,
    ConnectAckFrame,
    DeviceInfo,
    FrameParser,
    NextionFrame,
    NumericDataFrame,
    PageIdFrame,
    StatusFrame,
    StringDataFrame,
    TouchEvent,
    encode_command,
    format_get_value,
    format_set_component,
    format_set_page,
    validate_encoding,
)

MAX_EVENT_QUEUE_SIZE = 500
READ_CHUNK_SIZE = 256
SERIAL_READ_TIMEOUT = 0.05
MIN_TIMEOUT_SECONDS = 0.05
MAX_TIMEOUT_SECONDS = 60.0
DEFAULT_SETTLE_DELAY = 0.02
CONNECT_SYNC_COMMAND = TERMINATOR + b"connect" + TERMINATOR


class NextionError(Exception):
    """Base error for Nextion transport and protocol operations."""


class NextionNotConnectedError(NextionError):
    """Raised when an operation requires an active serial connection."""


class NextionTimeoutError(NextionError):
    """Raised when a required display reply does not arrive in time."""


class NextionProtocolError(NextionError):
    """Raised when the display returns an error status for a query."""


class SerialPort(Protocol):
    """Minimal serial port interface implemented by `pyserial.Serial`."""

    is_open: bool

    def read(self, size: int = 1) -> bytes: ...

    def write(self, data: bytes) -> int | None: ...

    def flush(self) -> None: ...

    def reset_input_buffer(self) -> None: ...

    def close(self) -> None: ...


SerialFactory = Callable[..., SerialPort]
PortLister = Callable[[], Sequence[Any]]


@dataclass(frozen=True)
class PortInfo:
    """Metadata describing an available host serial port."""

    device: str
    description: str
    hwid: str
    manufacturer: str | None
    vid: int | None
    pid: int | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "device": self.device,
            "description": self.description,
            "hwid": self.hwid,
            "manufacturer": self.manufacturer,
            "vid": self.vid,
            "pid": self.pid,
        }


@dataclass(frozen=True)
class ConnectionStatus:
    """Snapshot of the client's current connection state."""

    connected: bool
    port: str | None
    baudrate: int | None
    encoding: str
    device_info: DeviceInfo | None
    queued_events: int
    last_error: str | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "connected": self.connected,
            "port": self.port,
            "baudrate": self.baudrate,
            "encoding": self.encoding,
            "device_info": self.device_info.to_dict() if self.device_info else None,
            "queued_events": self.queued_events,
            "last_error": self.last_error,
        }


@dataclass(frozen=True)
class CommandResult:
    """Outcome of sending a Nextion command."""

    ok: bool
    command: str
    ack_received: bool
    status_code: int | None
    status_name: str | None
    note: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "command": self.command,
            "ack_received": self.ack_received,
            "status_code": self.status_code,
            "status_code_hex": f"0x{self.status_code:02X}" if self.status_code is not None else None,
            "status_name": self.status_name,
            "note": self.note,
        }


@dataclass(frozen=True)
class ValueResult:
    """Outcome of a `get <target>` query."""

    ok: bool
    target: str
    value_type: str | None
    value: str | int | None
    status_code: int | None = None
    status_name: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "target": self.target,
            "value_type": self.value_type,
            "value": self.value,
            "status_code": self.status_code,
            "status_code_hex": f"0x{self.status_code:02X}" if self.status_code is not None else None,
            "status_name": self.status_name,
        }


@dataclass(frozen=True)
class BaudDetectionResult:
    """Outcome of probing standard baud rates for a Nextion display."""

    found: bool
    port: str
    baudrate: int | None
    device_info: DeviceInfo | None
    probed_baudrates: tuple[int, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "found": self.found,
            "port": self.port,
            "baudrate": self.baudrate,
            "device_info": self.device_info.to_dict() if self.device_info else None,
            "probed_baudrates": list(self.probed_baudrates),
        }


@dataclass
class _PendingRequest:
    expected_types: tuple[type[NextionFrame], ...]
    done: threading.Event = field(default_factory=threading.Event)
    result: NextionFrame | None = None
    error: Exception | None = None


def _validate_timeout(timeout: float) -> float:
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)):
        raise TypeError("Timeout must be a number of seconds.")
    value = float(timeout)
    if value < MIN_TIMEOUT_SECONDS or value > MAX_TIMEOUT_SECONDS:
        raise ValueError(
            f"Timeout must be between {MIN_TIMEOUT_SECONDS} and {MAX_TIMEOUT_SECONDS} seconds."
        )
    return value


def _validate_port(port: str) -> str:
    if not isinstance(port, str) or not port.strip():
        raise ValueError("Port must be a non-empty string.")
    return port.strip()


def _event_matches(
    frame: NextionFrame,
    event_type: str | None,
    page_id: int | None,
    component_id: int | None,
) -> bool:
    if event_type is not None and frame.event_type != event_type:
        return False
    if page_id is not None and (
        not isinstance(frame, (TouchEvent, PageIdFrame)) or frame.page_id != page_id
    ):
        return False
    return component_id is None or (
        isinstance(frame, TouchEvent) and frame.component_id == component_id
    )


def probe_handshake(
    ser: SerialPort,
    encoding: str = "utf-8",
    timeout: float = 0.25,
) -> DeviceInfo | None:
    """Send Nextion sync + `connect` handshake and wait for `comok`."""
    codec = validate_encoding(encoding)
    parser = FrameParser(encoding=codec)
    try:
        ser.reset_input_buffer()
        ser.write(CONNECT_SYNC_COMMAND)
        ser.flush()
    except (serial.SerialException, OSError):
        return None

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            chunk = ser.read(READ_CHUNK_SIZE)
        except (serial.SerialException, OSError):
            return None
        if not chunk:
            continue
        for frame in parser.feed(chunk):
            if isinstance(frame, ConnectAckFrame):
                return frame.device_info
    return None


class NextionClient:
    """Thread-safe serial client with background frame parsing and event buffering."""

    def __init__(
        self,
        serial_factory: SerialFactory | None = None,
        port_lister: PortLister | None = None,
        max_events: int = MAX_EVENT_QUEUE_SIZE,
        settle_delay: float = DEFAULT_SETTLE_DELAY,
    ) -> None:
        self._serial_factory: SerialFactory = serial_factory or serial.Serial
        self._port_lister: PortLister = port_lister or list_ports.comports
        self._settle_delay = settle_delay

        self._state_lock = threading.RLock()
        self._cmd_lock = threading.Lock()
        self._pending_lock = threading.Lock()
        self._event_cond = threading.Condition()

        self._serial: SerialPort | None = None
        self._port: str | None = None
        self._baudrate: int | None = None
        self._encoding: str = "utf-8"
        self._device_info: DeviceInfo | None = None
        self._last_error: str | None = None
        self._reader_thread: threading.Thread | None = None
        self._stop_event: threading.Event | None = None

        self._pending: _PendingRequest | None = None
        self._events: deque[tuple[int, NextionFrame]] = deque(maxlen=max_events)
        self._event_seq = 0
        self._closed = True

    def list_ports(self) -> list[PortInfo]:
        """Return available host serial ports."""
        ports: list[PortInfo] = []
        for entry in self._port_lister():
            ports.append(
                PortInfo(
                    device=str(entry.device),
                    description=str(getattr(entry, "description", "") or ""),
                    hwid=str(getattr(entry, "hwid", "") or ""),
                    manufacturer=getattr(entry, "manufacturer", None),
                    vid=getattr(entry, "vid", None),
                    pid=getattr(entry, "pid", None),
                )
            )
        return ports

    def detect_baud(
        self,
        port: str,
        baudrates: Sequence[int] | None = None,
        per_baud_timeout: float = 0.25,
        encoding: str = "utf-8",
    ) -> BaudDetectionResult:
        """Probe candidate baud rates using the Nextion `connect` / `comok` handshake."""
        port_name = _validate_port(port)
        codec = validate_encoding(encoding)
        timeout = _validate_timeout(per_baud_timeout)
        candidates = tuple(baudrates) if baudrates is not None else STANDARD_BAUD_RATES
        if not candidates:
            raise ValueError("Candidate baud rates must not be empty.")

        with self._state_lock:
            if (
                self._serial is not None
                and self._port is not None
                and self._port.lower() == port_name.lower()
            ):
                raise NextionError("Disconnect from this port before running baud detection.")

        probed: list[int] = []
        for baud in candidates:
            if isinstance(baud, bool) or baud <= 0:
                raise ValueError(f"Invalid baud rate: {baud!r}")
            probed.append(baud)
            ser = self._open_port(port_name, baud)
            try:
                if self._settle_delay > 0:
                    time.sleep(self._settle_delay)
                info = probe_handshake(ser, encoding=codec, timeout=timeout)
                if info is not None:
                    return BaudDetectionResult(
                        found=True,
                        port=port_name,
                        baudrate=baud,
                        device_info=info,
                        probed_baudrates=tuple(probed),
                    )
            finally:
                self._safe_close(ser)

        return BaudDetectionResult(
            found=False,
            port=port_name,
            baudrate=None,
            device_info=None,
            probed_baudrates=tuple(probed),
        )

    def connect(
        self,
        port: str,
        baudrate: int | None = None,
        encoding: str = "utf-8",
        verify_handshake: bool = True,
        handshake_timeout: float = 0.35,
    ) -> ConnectionStatus:
        """Open a serial connection to a Nextion display and start the reader thread."""
        port_name = _validate_port(port)
        codec = validate_encoding(encoding)
        timeout = _validate_timeout(handshake_timeout)

        if baudrate is not None and (isinstance(baudrate, bool) or baudrate < 0):
            raise ValueError("Baudrate must be a positive integer or None for auto-detection.")

        self.disconnect()

        detected_info: DeviceInfo | None = None
        target_baud = baudrate
        if target_baud is None or target_baud == 0:
            detection = self.detect_baud(port_name, per_baud_timeout=0.25, encoding=codec)
            if not detection.found or detection.baudrate is None:
                probed_str = ", ".join(str(b) for b in detection.probed_baudrates)
                raise NextionError(
                    f"Could not detect Nextion baud rate on {port_name} (probed: {probed_str})."
                )
            target_baud = detection.baudrate
            detected_info = detection.device_info

        ser = self._open_port(port_name, target_baud)
        try:
            if self._settle_delay > 0:
                time.sleep(self._settle_delay)
            if detected_info is None and verify_handshake:
                detected_info = probe_handshake(ser, encoding=codec, timeout=timeout)
                if detected_info is None:
                    raise NextionError(
                        f"No Nextion 'comok' handshake response received on {port_name} "
                        f"at {target_baud} baud. Try auto-baud (baudrate=None) or "
                        "verify_handshake=False."
                    )
        except Exception:
            self._safe_close(ser)
            raise

        stop_event = threading.Event()
        parser = FrameParser(encoding=codec)
        reader = threading.Thread(
            target=self._reader_loop,
            args=(ser, stop_event, parser),
            name="nextion-serial-reader",
            daemon=True,
        )

        with self._state_lock:
            self._serial = ser
            self._port = port_name
            self._baudrate = target_baud
            self._encoding = codec
            self._device_info = detected_info
            self._last_error = None
            self._stop_event = stop_event
            self._reader_thread = reader
            with self._event_cond:
                self._events.clear()
                self._event_seq = 0
                self._closed = False

        reader.start()
        return self.status()

    def disconnect(self) -> None:
        """Stop the background reader thread and close the active serial port."""
        with self._state_lock:
            ser = self._serial
            stop_event = self._stop_event
            reader = self._reader_thread
            self._serial = None
            self._port = None
            self._baudrate = None
            self._device_info = None
            self._stop_event = None
            self._reader_thread = None
            with self._event_cond:
                self._closed = True
                self._event_cond.notify_all()

        if stop_event is not None:
            stop_event.set()
        if reader is not None and reader is not threading.current_thread():
            reader.join(timeout=1.0)
        if ser is not None:
            self._safe_close(ser)
        self._fail_pending(NextionNotConnectedError("Disconnected from Nextion display."))

    def status(self) -> ConnectionStatus:
        """Return a snapshot of the current connection state."""
        with self._state_lock:
            with self._event_cond:
                queued = len(self._events)
            return ConnectionStatus(
                connected=(self._serial is not None),
                port=self._port,
                baudrate=self._baudrate,
                encoding=self._encoding,
                device_info=self._device_info,
                queued_events=queued,
                last_error=self._last_error,
            )

    def send_command(self, command: str, timeout: float = 0.2) -> CommandResult:
        """Send a raw Nextion command and wait optionally for a status frame."""
        wait_timeout = _validate_timeout(timeout)
        with self._cmd_lock:
            ser, encoding = self._require_connection()
            payload = encode_command(command, encoding=encoding)
            frame = self._transact(ser, payload, (StatusFrame,), wait_timeout)

        if frame is None:
            return CommandResult(
                ok=True,
                command=command,
                ack_received=False,
                status_code=None,
                status_name=None,
                note=(
                    "No status response received (normal when bkcmd is 0 or 2; "
                    "send 'bkcmd=3' for explicit ACKs)."
                ),
            )
        assert isinstance(frame, StatusFrame)
        return CommandResult(
            ok=frame.ok,
            command=command,
            ack_received=True,
            status_code=frame.code,
            status_name=frame.name,
            note=None,
        )

    def set_component(
        self,
        component: str,
        attribute: str,
        value: str | int,
        timeout: float = 0.2,
    ) -> CommandResult:
        """Assign a string or integer value to a component attribute."""
        command = format_set_component(component, attribute, value)
        return self.send_command(command, timeout=timeout)

    def get_value(self, target: str, timeout: float = 1.0) -> ValueResult:
        """Query a component attribute or variable via `get <target>`."""
        wait_timeout = _validate_timeout(timeout)
        command = format_get_value(target)
        with self._cmd_lock:
            ser, encoding = self._require_connection()
            payload = encode_command(command, encoding=encoding)
            frame = self._transact(
                ser,
                payload,
                (StringDataFrame, NumericDataFrame, StatusFrame),
                wait_timeout,
            )

        if frame is None:
            raise NextionTimeoutError(
                f"Timed out after {wait_timeout:.2f}s waiting for response to '{command}'."
            )
        if isinstance(frame, StringDataFrame):
            return ValueResult(
                ok=True,
                target=target,
                value_type="string",
                value=frame.value,
            )
        if isinstance(frame, NumericDataFrame):
            return ValueResult(
                ok=True,
                target=target,
                value_type="int",
                value=frame.value,
            )
        assert isinstance(frame, StatusFrame)
        return ValueResult(
            ok=False,
            target=target,
            value_type=None,
            value=None,
            status_code=frame.code,
            status_name=frame.name,
        )

    def set_page(self, page: str | int, timeout: float = 0.2) -> CommandResult:
        """Switch to the specified page ID or page name."""
        command = format_set_page(page)
        return self.send_command(command, timeout=timeout)

    def get_page(self, timeout: float = 1.0) -> int:
        """Query the currently active page ID via `sendme`."""
        wait_timeout = _validate_timeout(timeout)
        with self._cmd_lock:
            ser, encoding = self._require_connection()
            payload = encode_command("sendme", encoding=encoding)
            frame = self._transact(ser, payload, (PageIdFrame, StatusFrame), wait_timeout)

        if frame is None:
            raise NextionTimeoutError(
                f"Timed out after {wait_timeout:.2f}s waiting for 'sendme' page ID response."
            )
        if isinstance(frame, StatusFrame):
            raise NextionProtocolError(
                f"'sendme' failed with status 0x{frame.code:02X} ({frame.name})."
            )
        assert isinstance(frame, PageIdFrame)
        return frame.page_id

    def read_events(self, limit: int = 50, clear: bool = True) -> list[NextionFrame]:
        """Read up to `limit` oldest buffered asynchronous frames."""
        if isinstance(limit, bool) or limit < 1 or limit > MAX_EVENT_QUEUE_SIZE:
            raise ValueError(f"limit must be an integer between 1 and {MAX_EVENT_QUEUE_SIZE}.")

        with self._event_cond:
            if clear:
                items = [self._events.popleft()[1] for _ in range(min(limit, len(self._events)))]
            else:
                items = [entry[1] for entry in list(self._events)[:limit]]
        return items

    def wait_for_event(
        self,
        timeout: float = 10.0,
        event_type: str | None = None,
        page_id: int | None = None,
        component_id: int | None = None,
        consume_buffered: bool = True,
    ) -> NextionFrame | None:
        """Block until a matching asynchronous event arrives or `timeout` elapses."""
        wait_timeout = _validate_timeout(timeout)
        deadline = time.monotonic() + wait_timeout

        with self._event_cond:
            min_seq = 0 if consume_buffered else self._event_seq
            while True:
                match = self._pop_matching_event_locked(
                    min_seq=min_seq,
                    event_type=event_type,
                    page_id=page_id,
                    component_id=component_id,
                )
                if match is not None:
                    return match
                if self._closed:
                    raise NextionNotConnectedError("Not connected to a Nextion display.")
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None
                self._event_cond.wait(timeout=remaining)

    def _pop_matching_event_locked(
        self,
        min_seq: int,
        event_type: str | None,
        page_id: int | None,
        component_id: int | None,
    ) -> NextionFrame | None:
        for entry in self._events:
            seq, frame = entry
            if seq <= min_seq:
                continue
            if _event_matches(frame, event_type, page_id, component_id):
                self._events.remove(entry)
                return frame
        return None

    def _open_port(self, port: str, baudrate: int) -> SerialPort:
        try:
            return self._serial_factory(port=port, baudrate=baudrate, timeout=SERIAL_READ_TIMEOUT)
        except (serial.SerialException, OSError) as exc:
            raise NextionError(f"Failed to open serial port {port} at {baudrate} baud: {exc}") from exc

    @staticmethod
    def _safe_close(ser: SerialPort) -> None:
        try:
            ser.close()
        except (serial.SerialException, OSError):
            pass

    def _require_connection(self) -> tuple[SerialPort, str]:
        with self._state_lock:
            if self._serial is None:
                raise NextionNotConnectedError("Not connected to a Nextion display.")
            return self._serial, self._encoding

    def _transact(
        self,
        ser: SerialPort,
        payload: bytes,
        expected_types: tuple[type[NextionFrame], ...],
        timeout: float,
    ) -> NextionFrame | None:
        pending = _PendingRequest(expected_types=expected_types)
        with self._pending_lock:
            self._pending = pending

        try:
            ser.write(payload)
            ser.flush()
        except (serial.SerialException, OSError) as exc:
            with self._pending_lock:
                if self._pending is pending:
                    self._pending = None
            self._handle_serial_error(ser, exc)
            raise NextionError(f"Serial write failed: {exc}") from exc

        completed = pending.done.wait(timeout=timeout)
        with self._pending_lock:
            if self._pending is pending:
                self._pending = None
        if not completed and pending.result is None and pending.error is None:
            return None
        if pending.error is not None:
            raise pending.error
        return pending.result

    def _reader_loop(
        self,
        ser: SerialPort,
        stop_event: threading.Event,
        parser: FrameParser,
    ) -> None:
        while not stop_event.is_set():
            try:
                chunk = ser.read(READ_CHUNK_SIZE)
            except (serial.SerialException, OSError) as exc:
                if not stop_event.is_set():
                    self._handle_serial_error(ser, exc)
                return
            if not chunk:
                continue
            for frame in parser.feed(chunk):
                self._dispatch_frame(frame)

    def _dispatch_frame(self, frame: NextionFrame) -> None:
        with self._pending_lock:
            pending = self._pending
            if (
                pending is not None
                and not pending.done.is_set()
                and isinstance(frame, pending.expected_types)
            ):
                pending.result = frame
                self._pending = None
                pending.done.set()
                return

        with self._event_cond:
            self._event_seq += 1
            self._events.append((self._event_seq, frame))
            self._event_cond.notify_all()

    def _fail_pending(self, error: Exception) -> None:
        with self._pending_lock:
            pending = self._pending
            self._pending = None
        if pending is not None and not pending.done.is_set():
            pending.error = error
            pending.done.set()

    def _handle_serial_error(self, ser: SerialPort, exc: Exception) -> None:
        message = f"Serial connection lost: {exc}"
        is_current = False
        with self._state_lock:
            if self._serial is ser:
                is_current = True
                self._serial = None
                self._port = None
                self._baudrate = None
                self._device_info = None
                self._last_error = message
                self._stop_event = None
                self._reader_thread = None
                with self._event_cond:
                    self._closed = True
                    self._event_cond.notify_all()
        if is_current:
            self._safe_close(ser)
            self._fail_pending(NextionError(message))
