"""Test the Toshiba TUYU 2.0 Pro (DH-10T18B) dryer profile with captured reports."""

import pytest

from midealan.const import ProtocolVersion
from midealan.device import MideaDeviceInitKwargs
from midealan.devices.dc import DeviceAttributes, MideaDCDevice
from midealan.devices.dc.message import TuyuDCControls
from midealan.message import MessageType

# Standby query report from a real DH-10T18B: mixed, storage dryness, UV and
# anti-wrinkle on, low-temperature key on, 160 minutes remaining.
TUYU_BODY = bytes.fromhex(
    "03010100020000000003000044040000"
    "01a00000dc35394c0000100000010000"
    "00000004010000090b00000000000000"
    "00000000000000",
)

ARGS: MideaDeviceInitKwargs = {
    "name": "TUYU dryer",
    "device_id": 1,
    "ip_address": "192.0.2.1",
    "port": 6444,
    "token": "00",
    "key": "00",
    "device_protocol": ProtocolVersion.V1,
    "model": "38208761",
    "subtype": 14645,
}


def frame(body: bytes | bytearray) -> bytes:
    """Build an identity-free frame around a report body."""
    return (
        bytes([0xAA] + [0] * 7 + [ProtocolVersion.V1, MessageType.query])
        + body
        + b"\x00"
    )


def dryer(body: bytes | bytearray | None = TUYU_BODY) -> MideaDCDevice:
    """Create the TUYU dryer without opening a socket."""
    device = MideaDCDevice(customize="", **ARGS)
    if body is not None:
        device.process_message(frame(body))
    return device


def test_captured_body_length() -> None:
    """Keep the captured report intact."""
    assert len(TUYU_BODY) == 55


def test_profile_detection() -> None:
    """Only the exact model/subtype pair gets the TUYU controls."""
    assert isinstance(dryer(None)._controls, TuyuDCControls)
    other = MideaDCDevice(customize="", **{**ARGS, "subtype": 1})
    assert not isinstance(other._controls, TuyuDCControls)


def test_decodes_captured_report() -> None:
    """Match what the panel showed for the captured report."""
    device = dryer()
    assert device.get_attribute(DeviceAttributes.program) == "mixed_wash"
    assert device.get_attribute(DeviceAttributes.program_control) == "mixed_wash"
    assert device.get_attribute(DeviceAttributes.dryness_control) == "storage"
    assert device.get_attribute(DeviceAttributes.sterilize) is True
    assert device.get_attribute(DeviceAttributes.anti_wrinkle) is True
    assert device.get_attribute(DeviceAttributes.temperature_control) == "low"
    assert device.get_attribute(DeviceAttributes.time_remaining) == 160


def test_low_temperature_off() -> None:
    """Byte 36 = 0 when the thermometer icon is hidden (130 minutes)."""
    body = bytearray(TUYU_BODY)
    body[36] = 0
    assert dryer(body).get_attribute(DeviceAttributes.temperature_control) == (
        "standard"
    )


def test_options() -> None:
    """Only knob programs; dryness writable; low temperature read-only."""
    device = dryer()
    programs = device.get_parameter_options("program_control")
    assert len(programs) == 14
    assert "sterilize" in programs
    assert "bedsheet" not in programs
    assert device.get_parameter_options("dryness_control") == [
        "ready_to_iron",
        "ready_to_wear",
        "storage",
    ]
    assert device.get_parameter_options("temperature_control") == ["standard", "low"]


@pytest.mark.parametrize(
    ("code", "name"),
    [(17, "quick_dry"), (26, "fixed_time_dry"), (39, "air_wash"), (49, "sterilize")],
)
def test_knob_programs(code: int, name: str) -> None:
    """Decode programs read while turning the knob."""
    body = bytearray(TUYU_BODY)
    body[4] = code
    assert dryer(body).get_attribute(DeviceAttributes.program_control) == name


@pytest.mark.parametrize(
    ("attribute", "label", "offset", "raw"),
    [
        ("program_control", "quick_dry", 4, 17),
        ("dryness_control", "ready_to_iron", 9, 1),
        ("dryness_control", "ready_to_wear", 9, 2),
        ("dryness_control", "storage", 9, 3),
    ],
)
def test_single_byte_writes(attribute: str, label: str, offset: int, raw: int) -> None:
    """Every write changes one byte; the rest stays FF (unchanged)."""
    control = TuyuDCControls()
    control.update(bytearray(TUYU_BODY))
    body = control.make_message(attribute, label, ProtocolVersion.V1).body
    assert body[offset] == raw
    # The rest of the program block is copied from the report; status stays FF.
    assert body[2] == 0xFF
    for index in range(3, 16):
        if index != offset:
            assert body[index] == TUYU_BODY[index]


@pytest.mark.parametrize(("value", "raw"), [(True, 0xF7), (False, 0xF3)])
def test_feature_writes_keep_program_block(value: bool, raw: int) -> None:
    """UV sterilize sets its selector and keeps the other reported parameters."""
    control = TuyuDCControls()
    control.update(bytearray(TUYU_BODY))
    body = control.make_message("sterilize", value, ProtocolVersion.V1).body
    assert body[13] == raw
    assert body[4] == TUYU_BODY[4]
    assert body[9] == TUYU_BODY[9]


def test_rejects_unlisted_program_and_temperature_write() -> None:
    """Reject unlisted programs; low temperature uses the profile command."""
    control = TuyuDCControls()
    control.update(bytearray(TUYU_BODY))
    with pytest.raises(ValueError, match="Unsupported"):
        control.make_message("program_control", "bedsheet", ProtocolVersion.V1)
    body = control.make_message("temperature_control", "low", ProtocolVersion.V1).body
    assert body[24] == 1
    body = control.make_message(
        "temperature_control",
        "standard",
        ProtocolVersion.V1,
    ).body
    assert body[24] == 0
    assert body[4] == TUYU_BODY[4]


def test_remote_mode_gates_writes() -> None:
    """Without the panel's remote flag the dryer ignores writes, so refuse them."""
    body = bytearray(TUYU_BODY)
    body[35] = 0
    control = TuyuDCControls()
    control.update(body)
    assert control.remote_enabled() is False
    assert control.attributes["parameter_controls_available"] is False
    with pytest.raises(ValueError, match="standby"):
        control.make_message("program_control", "quick_dry", ProtocolVersion.V1)
    control.update(bytearray(TUYU_BODY))
    assert control.remote_enabled() is True
    assert control.attributes["parameter_controls_available"] is True


def test_ready_to_iron_decodes() -> None:
    """Code 1 at byte 9 is the panel's ready-to-iron step (90 minutes)."""
    body = bytearray(TUYU_BODY)
    body[9] = 1
    assert dryer(body).get_attribute(DeviceAttributes.dryness_control) == (
        "ready_to_iron"
    )


def test_low_temperature_set_remotely_reports_two() -> None:
    """After the profile command the dryer reports 2; still shown as low."""
    body = bytearray(TUYU_BODY)
    body[36] = 2
    assert dryer(body).get_attribute(DeviceAttributes.temperature_control) == "low"
