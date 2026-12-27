"""Unit tests for pure Nextion binary protocol parsing and command encoding."""

from __future__ import annotations

import struct

import pytest

from nextion_mcp.protocol import (
    STATUS_CODES,
    SYSTEM_EVENT_CODES,
    TERMINATOR,
    ConnectAckFrame,
    FrameParser,
    NumericDataFrame,
    PageIdFrame,
    RawFrame,
    StatusFrame,
    StringDataFrame,
    SystemEvent,
    TouchCoordinateEvent,
    TouchEvent,
    encode_command,
    format_get_value,
    format_set_component,
    format_set_page,
    parse_comok,
    validate_encoding,
)


def test_validate_encoding() -> None:
    assert validate_encoding("utf-8") == "utf-8"
    assert validate_encoding("  cp1254 ") == "cp1254"
    with pytest.raises(ValueError, match="non-empty"):
        validate_encoding("   ")
    with pytest.raises(ValueError, match="Unsupported encoding"):
        validate_encoding("not-a-real-codec-xyz")


def test_encode_command_valid_and_turkish() -> None:
    assert encode_command("page 0") == b"page 0" + TERMINATOR
    assert encode_command('t0.txt="Merhaba dünya"') == 't0.txt="Merhaba dünya"'.encode() + TERMINATOR
    assert (
        encode_command('t0.txt="ŞĞİÖÜç"', encoding="cp1254")
        == 't0.txt="ŞĞİÖÜç"'.encode("cp1254") + TERMINATOR
    )


@pytest.mark.parametrize("bad_command", ["", "   ", "a\nb", "a\rb", "a\x00b"])
def test_encode_command_rejects_invalid_strings(bad_command: str) -> None:
    with pytest.raises(ValueError):
        encode_command(bad_command)


def test_encode_command_rejects_0xff_byte() -> None:
    with pytest.raises(ValueError, match="0xFF"):
        encode_command("ÿ", encoding="cp1254")


def test_format_set_component() -> None:
    assert format_set_component("n0", "val", 42) == "n0.val=42"
    assert format_set_component("n0", "val", -7) == "n0.val=-7"
    assert format_set_component("t0", "txt", 'a\\b"c\r\nd\re\nf') == (
        't0.txt="a\\\\b\\"c\\rd\\re\\rf"'
    )
    assert format_set_component("page0.t1", "txt", "ok") == 'page0.t1.txt="ok"'


@pytest.mark.parametrize(
    ("component", "attr", "value"),
    [
        ("1bad", "txt", "ok"),
        ("t0;page 1", "txt", "ok"),
        ("t0", "bad attr", "ok"),
        ("t0", "val", True),
        ("t0", "txt", "a\x00b"),
        ("t0", "val", 3.14),  # type: ignore[arg-type]
    ],
)
def test_format_set_component_rejects_invalid(component: str, attr: str, value: object) -> None:
    with pytest.raises((ValueError, TypeError)):
        format_set_component(component, attr, value)  # type: ignore[arg-type]


def test_format_get_value_and_set_page() -> None:
    assert format_get_value("t0.txt") == "get t0.txt"
    assert format_get_value("va0.val") == "get va0.val"
    assert format_set_page(0) == "page 0"
    assert format_set_page("main_menu") == "page main_menu"

    with pytest.raises(ValueError):
        format_get_value("t0.txt;cls 0")
    with pytest.raises(TypeError):
        format_set_page(True)
    with pytest.raises(ValueError):
        format_set_page(-1)
    with pytest.raises(ValueError):
        format_set_page("bad page")


def test_parse_comok_valid_and_short() -> None:
    payload = b"comok 2,30614-0,NX4832T035_011R,163,61744,1234567890ABCDEF,16777216"
    info = parse_comok(payload)
    assert info is not None
    assert info.touch is False
    assert info.reserved == "30614-0"
    assert info.model == "NX4832T035_011R"
    assert info.firmware_version == "163"
    assert info.mcu_code == "61744"
    assert info.serial_number == "1234567890ABCDEF"
    assert info.flash_size_bytes == 16777216
    assert info.to_dict()["model"] == "NX4832T035_011R"

    short_info = parse_comok(b"comok 1,0,NX8048P050")
    assert short_info is not None
    assert short_info.touch is True
    assert short_info.flash_size_bytes is None

    assert parse_comok(b"nope 1,2,3") is None


def test_parse_all_status_and_system_events() -> None:
    parser = FrameParser()
    for code, name in STATUS_CODES.items():
        frames = parser.feed(bytes([code]) + TERMINATOR)
        assert len(frames) == 1
        frame = frames[0]
        assert isinstance(frame, StatusFrame)
        assert frame.code == code
        assert frame.name == name
        assert frame.ok is (code in {0x01, 0xFD, 0xFE})
        assert frame.to_dict()["code_hex"] == f"0x{code:02X}"

    for code, name in SYSTEM_EVENT_CODES.items():
        frames = parser.feed(bytes([code]) + TERMINATOR)
        assert len(frames) == 1
        frame = frames[0]
        assert isinstance(frame, SystemEvent)
        assert frame.code == code
        assert frame.name == name
        assert frame.event_type == name
        assert frame.to_dict()["event_type"] == name

    startup = parser.feed(b"\x00\x00\x00" + TERMINATOR)
    assert len(startup) == 1
    assert isinstance(startup[0], SystemEvent)
    assert startup[0].name == "startup"
    assert startup[0].event_type == "startup"


def test_parse_touch_event_and_page_id() -> None:
    parser = FrameParser()
    frames = parser.feed(bytes([0x65, 2, 7, 1]) + TERMINATOR + bytes([0x65, 2, 7, 0]) + TERMINATOR)
    assert len(frames) == 2
    press, release = frames
    assert isinstance(press, TouchEvent) and press.pressed is True
    assert (press.page_id, press.component_id) == (2, 7)
    assert press.to_dict()["action"] == "press"
    assert isinstance(release, TouchEvent) and release.pressed is False
    assert release.to_dict()["action"] == "release"

    page_frames = parser.feed(bytes([0x66, 5]) + TERMINATOR)
    assert len(page_frames) == 1
    assert isinstance(page_frames[0], PageIdFrame)
    assert page_frames[0].page_id == 5
    assert page_frames[0].to_dict()["page_id"] == 5


def test_parse_touch_coordinates_including_0xff_bytes() -> None:
    parser = FrameParser()
    awake = bytes([0x67, 0x00, 0xFF, 0x01, 0xFF, 0x01]) + TERMINATOR
    asleep = bytes([0x68, 0x01, 0x20, 0x00, 0x80, 0x00]) + TERMINATOR
    frames = parser.feed(awake + asleep)
    assert len(frames) == 2

    f1, f2 = frames
    assert isinstance(f1, TouchCoordinateEvent)
    assert (f1.x, f1.y, f1.pressed, f1.asleep) == (255, 511, True, False)
    assert f1.to_dict()["action"] == "press"

    assert isinstance(f2, TouchCoordinateEvent)
    assert (f2.x, f2.y, f2.pressed, f2.asleep) == (288, 128, False, True)
    assert f2.to_dict()["action"] == "release"


@pytest.mark.parametrize("value", [0, 1, 42, -1, -256, 2147483647, -2147483648])
def test_parse_numeric_data_preserves_embedded_0xff(value: int) -> None:
    parser = FrameParser()
    raw = b"\x71" + struct.pack("<i", value) + TERMINATOR
    frames = parser.feed(raw)
    assert len(frames) == 1
    assert isinstance(frames[0], NumericDataFrame)
    assert frames[0].value == value
    assert frames[0].to_dict()["value"] == value


def test_parse_string_data_utf8_and_cp1254() -> None:
    utf8_parser = FrameParser(encoding="utf-8")
    frames = utf8_parser.feed(b"\x70" + "Sıcaklık: 24°C".encode() + TERMINATOR)
    assert len(frames) == 1
    assert isinstance(frames[0], StringDataFrame)
    assert frames[0].value == "Sıcaklık: 24°C"
    assert frames[0].to_dict()["value"] == "Sıcaklık: 24°C"

    cp_parser = FrameParser(encoding="cp1254")
    frames = cp_parser.feed(b"\x70" + "İstanbul".encode("cp1254") + TERMINATOR)
    assert len(frames) == 1
    assert isinstance(frames[0], StringDataFrame)
    assert frames[0].value == "İstanbul"


def test_parse_comok_after_leading_status_byte_by_byte() -> None:
    stream = (
        b"\x00"
        + TERMINATOR
        + b"comok 1,30614-0,NX4832K035_011,163,61744,AABBCCDD,33554432"
        + TERMINATOR
    )
    parser = FrameParser()
    collected = []
    for byte in stream:
        collected.extend(parser.feed(bytes([byte])))

    assert len(collected) == 2
    assert isinstance(collected[0], StatusFrame) and collected[0].code == 0x00
    assert isinstance(collected[1], ConnectAckFrame)
    assert collected[1].device_info.touch is True
    assert collected[1].device_info.model == "NX4832K035_011"
    assert collected[1].to_dict()["device_info"]["flash_size_bytes"] == 33554432


def test_parse_byte_by_byte_mixed_stream() -> None:
    stream = (
        b"\x71" + struct.pack("<i", -1) + TERMINATOR
        + bytes([0x65, 1, 2, 1]) + TERMINATOR
        + b"\x70hello" + TERMINATOR
        + bytes([0x66, 3]) + TERMINATOR
        + bytes([0x01]) + TERMINATOR
        + b"custom" + TERMINATOR
    )
    parser = FrameParser()
    collected = []
    for byte in stream:
        collected.extend(parser.feed(bytes([byte])))

    assert [type(f) for f in collected] == [
        NumericDataFrame,
        TouchEvent,
        StringDataFrame,
        PageIdFrame,
        StatusFrame,
        RawFrame,
    ]
    assert collected[0].value == -1  # type: ignore[union-attr]
    assert collected[5].text == "custom"  # type: ignore[union-attr]
    assert collected[5].to_dict()["data_hex"] == b"custom".hex(" ")


def test_fallback_for_invalid_opcode_bodies_and_clear_and_overflow() -> None:
    parser = FrameParser(max_buffer_bytes=16)

    # 0x65 with byte[3] not in (0, 1) falls back to raw frame immediately
    frames = parser.feed(bytes([0x65, 1, 2, 9]) + TERMINATOR)
    assert len(frames) == 1 and isinstance(frames[0], RawFrame)

    # 0x67 with invalid state byte falls back to raw frame
    frames = parser.feed(bytes([0x67, 0, 1, 0, 1, 9]) + TERMINATOR)
    assert len(frames) == 1 and isinstance(frames[0], RawFrame)

    # 0x00 with non-startup bytes falls back to raw frame
    frames = parser.feed(b"\x00\x01\x02" + TERMINATOR)
    assert len(frames) == 1 and isinstance(frames[0], RawFrame)

    # Buffer overflow truncates oldest bytes cleanly
    parser.feed(b"A" * 20)
    frames = parser.feed(b"B" + TERMINATOR)
    assert len(frames) == 1 and isinstance(frames[0], RawFrame)
    assert frames[0].text.endswith("B")
    assert len(frames[0].text) <= 13

    # Clear drops partial frame
    assert parser.feed(b"\x70partial") == []
    parser.clear()
    frames = parser.feed(bytes([0x01]) + TERMINATOR)
    assert len(frames) == 1 and isinstance(frames[0], StatusFrame)
