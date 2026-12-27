"""Tests for NextionClient using an in-memory simulated Nextion serial port."""

from __future__ import annotations

import queue
import struct
import threading
import time
from types import SimpleNamespace
from typing import Any

import pytest
import serial

from nextion_mcp.client import (
    NextionClient,
    NextionError,
    NextionNotConnectedError,
    NextionProtocolError,
    NextionTimeoutError,
)
from nextion_mcp.protocol import (
    TERMINATOR,
    NumericDataFrame,
    PageIdFrame,
    StatusFrame,
    StringDataFrame,
    TouchEvent,
)


class FakeNextionDevice:
    """In-memory simulated Nextion HMI responder."""

    def __init__(self, baudrate: int = 115200, bkcmd: int = 2) -> None:
        self.baudrate = baudrate
        self.bkcmd = bkcmd
        self.page = 0
        self.vars: dict[str, str | int] = {"t0.txt": "Ready", "n0.val": -1}
        self.silent = False
        self.unplug_on_read = False
        self.unplug_on_write = False
        self.sendme_error: int | None = None
        self.drop_get_reply = False
        self.inject_before_reply: list[bytes] = []
        self.last_open_ports: list[FakeSerial] = []

    def make_factory(self) -> Any:
        def factory(port: str, baudrate: int, timeout: float = 0.05) -> FakeSerial:
            ser = FakeSerial(self, port=port, baudrate=baudrate, timeout=timeout)
            self.last_open_ports.append(ser)
            return ser

        return factory


class FakeSerial:
    """Thread-safe fake `pyserial.Serial` connected to a `FakeNextionDevice`."""

    def __init__(self, device: FakeNextionDevice, port: str, baudrate: int, timeout: float) -> None:
        self._device = device
        self.port = port
        self.baudrate = baudrate
        self.timeout = timeout
        self.is_open = True
        self._rx: queue.Queue[bytes] = queue.Queue()
        self._tx_buf = bytearray()

    def push_rx(self, data: bytes) -> None:
        self._rx.put(data)

    def reset_input_buffer(self) -> None:
        while True:
            try:
                self._rx.get_nowait()
            except queue.Empty:
                break

    def flush(self) -> None:
        return None

    def close(self) -> None:
        self.is_open = False

    def read(self, size: int = 1) -> bytes:
        if self._device.unplug_on_read:
            raise serial.SerialException("Device unplugged")
        if not self.is_open:
            return b""
        try:
            data = self._rx.get(timeout=self.timeout)
        except queue.Empty:
            return b""
        return data[:size] if len(data) > size else data

    def write(self, data: bytes) -> int:
        if self._device.unplug_on_write:
            raise serial.SerialException("Write error: disconnected")
        if not self.is_open:
            raise serial.SerialException("Port closed")
        self._tx_buf.extend(data)
        while True:
            idx = self._tx_buf.find(TERMINATOR)
            if idx == -1:
                break
            raw_cmd = bytes(self._tx_buf[:idx])
            del self._tx_buf[: idx + 3]
            if raw_cmd:
                self._handle_command(raw_cmd)
        return len(data)

    def _reply(self, payload: bytes) -> None:
        if not self._device.silent and self.baudrate == self._device.baudrate:
            self._rx.put(payload)

    def _reply_status(self, code: int) -> None:
        self._reply(bytes([code]) + TERMINATOR)

    def _handle_command(self, raw_cmd: bytes) -> None:
        if self._device.silent or self.baudrate != self._device.baudrate:
            return
        cmd = raw_cmd.decode("utf-8", errors="replace")

        if cmd == "connect":
            self._reply_status(0x00)
            self._reply(b"comok 1,30614-0,NX4832K035_011,163,61744,SERIAL123,33554432" + TERMINATOR)
            return

        if cmd.startswith("bkcmd="):
            self._device.bkcmd = int(cmd.split("=", 1)[1])
            if self._device.bkcmd in (1, 3):
                self._reply_status(0x01)
            return

        if cmd == "sendme":
            if self._device.sendme_error is not None:
                self._reply_status(self._device.sendme_error)
            else:
                self._reply(bytes([0x66, self._device.page]) + TERMINATOR)
            return

        if cmd.startswith("page "):
            arg = cmd[5:]
            if arg.isdigit():
                self._device.page = int(arg)
            else:
                self._device.page = 1
            if self._device.bkcmd in (1, 3):
                self._reply_status(0x01)
            return

        if cmd.startswith("get "):
            target = cmd[4:]
            while self._device.inject_before_reply:
                self._reply(self._device.inject_before_reply.pop(0))
            if self._device.drop_get_reply:
                return
            if target not in self._device.vars:
                self._reply_status(0x1A)
                return
            val = self._device.vars[target]
            if isinstance(val, int):
                self._reply(b"\x71" + struct.pack("<i", val) + TERMINATOR)
            else:
                self._reply(b"\x70" + val.encode("utf-8") + TERMINATOR)
            return

        if "=" in cmd:
            key, raw_val = cmd.split("=", 1)
            if raw_val.startswith('"') and raw_val.endswith('"'):
                self._device.vars[key] = raw_val[1:-1]
            elif raw_val.lstrip("-").isdigit():
                self._device.vars[key] = int(raw_val)
            else:
                if self._device.bkcmd in (2, 3):
                    self._reply_status(0x1A)
                return
            if self._device.bkcmd in (1, 3):
                self._reply_status(0x01)
            return

        if cmd == "badcmd":
            if self._device.bkcmd in (2, 3):
                self._reply_status(0x00)
            return

        if self._device.bkcmd in (1, 3):
            self._reply_status(0x01)


def _make_client(device: FakeNextionDevice) -> NextionClient:
    ports = [
        SimpleNamespace(
            device="COM3",
            description="USB Serial Port (COM3)",
            hwid="USB VID:PID=1A86:7523",
            manufacturer="wch.cn",
            vid=0x1A86,
            pid=0x7523,
        )
    ]
    return NextionClient(
        serial_factory=device.make_factory(),
        port_lister=lambda: ports,
        settle_delay=0.0,
    )


def test_list_ports_and_disconnected_errors() -> None:
    client = _make_client(FakeNextionDevice())
    ports = client.list_ports()
    assert len(ports) == 1
    assert ports[0].device == "COM3"
    assert ports[0].to_dict()["vid"] == 0x1A86

    assert client.status().connected is False
    with pytest.raises(NextionNotConnectedError):
        client.send_command("page 0")
    with pytest.raises(NextionNotConnectedError):
        client.wait_for_event(timeout=0.05)


def test_detect_baud_found_missing_and_busy_port() -> None:
    device = FakeNextionDevice(baudrate=115200)
    client = _make_client(device)

    found = client.detect_baud("COM3", baudrates=(9600, 115200, 57600), per_baud_timeout=0.1)
    assert found.found is True
    assert found.baudrate == 115200
    assert found.probed_baudrates == (9600, 115200)
    assert found.device_info is not None and found.device_info.model == "NX4832K035_011"
    assert all(not p.is_open for p in device.last_open_ports)

    device.silent = True
    missing = client.detect_baud("COM3", baudrates=(9600, 19200), per_baud_timeout=0.05)
    assert missing.found is False
    assert missing.baudrate is None
    assert missing.to_dict()["probed_baudrates"] == [9600, 19200]

    device.silent = False
    client.connect("COM3", baudrate=115200)
    try:
        with pytest.raises(NextionError, match="Disconnect"):
            client.detect_baud("com3")
    finally:
        client.disconnect()


def test_connect_modes_and_reconnect() -> None:
    device = FakeNextionDevice(baudrate=115200)
    client = _make_client(device)

    # Auto-baud connect
    status = client.connect("COM3")
    assert status.connected is True
    assert status.baudrate == 115200
    assert status.device_info is not None

    # Reconnect cleanly replaces previous connection
    status2 = client.connect("COM3", baudrate=115200)
    assert status2.connected is True
    assert device.last_open_ports[0].is_open is False

    # Failed handshake closes port and raises
    with pytest.raises(NextionError, match="comok"):
        client.connect("COM3", baudrate=9600, handshake_timeout=0.08)
    assert device.last_open_ports[-1].is_open is False

    # verify_handshake=False skips probe
    status3 = client.connect("COM3", baudrate=9600, verify_handshake=False)
    assert status3.connected is True
    assert status3.device_info is None
    client.disconnect()


def test_commands_values_and_pages() -> None:
    device = FakeNextionDevice(baudrate=115200, bkcmd=2)
    client = _make_client(device)
    client.connect("COM3", baudrate=115200)
    try:
        # bkcmd=2: silent success
        silent_res = client.set_component("t0", "txt", "Merhaba", timeout=0.08)
        assert silent_res.ok is True
        assert silent_res.ack_received is False
        assert silent_res.note is not None

        # bkcmd=2: error returns 0x00
        err_res = client.send_command("badcmd", timeout=0.2)
        assert err_res.ok is False
        assert err_res.ack_received is True
        assert err_res.status_code == 0x00

        # Switch to bkcmd=3 for explicit ACKs
        ack_res = client.send_command("bkcmd=3", timeout=0.2)
        assert ack_res.ok is True
        assert ack_res.ack_received is True
        assert ack_res.status_code == 0x01

        # Set and get string & negative int (-1)
        assert client.set_component("n0", "val", -1).ok is True
        n0 = client.get_value("n0.val")
        assert n0.ok is True and n0.value_type == "int" and n0.value == -1

        t0 = client.get_value("t0.txt")
        assert t0.ok is True and t0.value_type == "string" and t0.value == "Merhaba"

        # Invalid variable returns StatusFrame
        missing = client.get_value("no_such.val")
        assert missing.ok is False and missing.status_code == 0x1A

        # Page control
        assert client.set_page(2).ok is True
        assert client.get_page() == 2

        device.sendme_error = 0x03
        with pytest.raises(NextionProtocolError, match="INVALID_PAGE_ID"):
            client.get_page()
        device.sendme_error = None

        # Timeout on get_value
        device.drop_get_reply = True
        with pytest.raises(NextionTimeoutError):
            client.get_value("n0.val", timeout=0.08)
    finally:
        client.disconnect()


def test_unsolicited_touch_event_preserved_during_get_value() -> None:
    device = FakeNextionDevice(baudrate=115200)
    client = _make_client(device)
    client.connect("COM3", baudrate=115200)
    try:
        device.inject_before_reply.append(bytes([0x65, 1, 4, 1]) + TERMINATOR)
        val = client.get_value("n0.val")
        assert val.ok is True and val.value == -1

        events = client.read_events(clear=False)
        assert len(events) == 1
        assert isinstance(events[0], TouchEvent)
        assert (events[0].page_id, events[0].component_id, events[0].pressed) == (1, 4, True)

        cleared = client.read_events(clear=True)
        assert len(cleared) == 1
        assert client.read_events() == []
    finally:
        client.disconnect()


def test_wait_for_event_filtering_fresh_and_timeout() -> None:
    device = FakeNextionDevice(baudrate=115200)
    client = _make_client(device)
    client.connect("COM3", baudrate=115200)
    try:
        active_port = device.last_open_ports[-1]
        active_port.push_rx(bytes([0x66, 0]) + TERMINATOR)
        active_port.push_rx(bytes([0x65, 1, 2, 1]) + TERMINATOR)
        time.sleep(0.05)

        # Buffered match ignores page_id=0 and returns matching touch event
        ev = client.wait_for_event(
            timeout=0.5,
            event_type="touch_event",
            page_id=1,
            component_id=2,
            consume_buffered=True,
        )
        assert isinstance(ev, TouchEvent)
        assert (ev.page_id, ev.component_id) == (1, 2)

        # consume_buffered=False ignores existing PageIdFrame(0) and waits for new event
        def send_later() -> None:
            time.sleep(0.08)
            active_port.push_rx(bytes([0x65, 2, 5, 0]) + TERMINATOR)

        t = threading.Thread(target=send_later)
        t.start()
        fresh = client.wait_for_event(
            timeout=1.0,
            event_type="touch_event",
            page_id=2,
            consume_buffered=False,
        )
        t.join()
        assert isinstance(fresh, TouchEvent)
        assert (fresh.page_id, fresh.component_id, fresh.pressed) == (2, 5, False)

        # Timeout returns None
        assert client.wait_for_event(timeout=0.06, event_type="auto_sleep") is None
        # Earlier PageIdFrame(0) is still buffered
        remaining = client.read_events()
        assert len(remaining) == 1 and isinstance(remaining[0], PageIdFrame)
    finally:
        client.disconnect()


def test_serial_unplug_marks_disconnected_and_wakes_waiter() -> None:
    device = FakeNextionDevice(baudrate=115200)
    client = _make_client(device)
    client.connect("COM3", baudrate=115200)

    def unplug_soon() -> None:
        time.sleep(0.06)
        device.unplug_on_read = True

    t = threading.Thread(target=unplug_soon)
    t.start()
    with pytest.raises(NextionNotConnectedError):
        client.wait_for_event(timeout=1.0)
    t.join()

    status = client.status()
    assert status.connected is False
    assert status.last_error is not None and "unplugged" in status.last_error


def test_serial_write_failure_handles_disconnect() -> None:
    device = FakeNextionDevice(baudrate=115200)
    client = _make_client(device)
    client.connect("COM3", baudrate=115200)
    device.unplug_on_write = True
    with pytest.raises(NextionError, match="Serial write failed"):
        client.send_command("page 0")
    assert client.status().connected is False


def test_validation_guards() -> None:
    client = _make_client(FakeNextionDevice())
    with pytest.raises(ValueError):
        client.detect_baud("COM3", baudrates=())
    with pytest.raises(ValueError):
        client.detect_baud("COM3", baudrates=(0,))
    with pytest.raises(ValueError):
        client.connect("   ")
    with pytest.raises(ValueError):
        client.connect("COM3", baudrate=-5)
    with pytest.raises(ValueError):
        client.read_events(limit=0)
    with pytest.raises(ValueError):
        client.wait_for_event(timeout=0.01)


def test_status_frame_and_numeric_data_types_import_sanity() -> None:
    # Ensure dataclass exports remain usable from protocol module
    assert StatusFrame(1, "INSTRUCTION_SUCCESSFUL", True, "t").ok is True
    assert NumericDataFrame(-1, "t").value == -1
    assert StringDataFrame("x", "t").value == "x"
