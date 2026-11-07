"""Test the Toshiba TUYU 2.0 Pro (DG-10T18B) washer profile with captured reports."""

from unittest.mock import patch

import pytest

from midealan.const import ProtocolVersion
from midealan.device import MideaDeviceInitKwargs
from midealan.devices.db import DeviceAttributes, MideaDBDevice
from midealan.devices.db.message import (
    MessageParameters,
    MessageQuery,
    MessageStart,
    TuyuDBControls,
)
from midealan.exceptions import ValueWrongType
from midealan.message import MessageType

# Standby query report from a real DG-10T18B: mixed wash, 40 C, 800 rpm,
# smart detergent, two rinses, 27 min wash, 10 min spin, 68 min remaining.
TUYU_BODY = bytes.fromhex(
    "030101000305200403000204000000002044000"
    "0db5a394c0000001b0a000000ffffffffffffffffffffffffffff"
    "110101ffffffffff0000ffff08ffff",
)

ARGS: MideaDeviceInitKwargs = {
    "name": "TUYU washer",
    "device_id": 1,
    "ip_address": "192.0.2.1",
    "port": 6444,
    "token": "00",
    "key": "00",
    "device_protocol": ProtocolVersion.V1,
    "model": "38131881",
    "subtype": 14682,
}


def frame(
    body: bytes | bytearray,
    message_type: MessageType = MessageType.query,
) -> bytes:
    """Build an identity-free frame around a report body."""
    return bytes([0xAA] + [0] * 7 + [ProtocolVersion.V1, message_type]) + body + b"\x00"


def washer(body: bytes | bytearray | None = TUYU_BODY) -> MideaDBDevice:
    """Create the TUYU profile without opening a socket."""
    device = MideaDBDevice(customize="", **ARGS)
    if body is not None:
        device.process_message(frame(body))
    return device


def controls(body: bytes | bytearray = TUYU_BODY) -> TuyuDBControls:
    """Return controls updated from a report."""
    control = TuyuDBControls()
    control.update(bytearray(body))
    return control


class TestTuyuWasher:
    """TUYU profile: decode and write only what the panel confirmed."""

    def test_captured_body_length(self) -> None:
        """Keep the captured report intact."""
        assert len(TUYU_BODY) == 61

    def test_profile_detection_needs_model_and_subtype(self) -> None:
        """Only the exact model/subtype pair gets the TUYU controls."""
        assert washer(None).get_attribute(
            DeviceAttributes.parameter_control_supported,
        )
        other = MideaDBDevice(customize="", **{**ARGS, "subtype": 1})
        assert DeviceAttributes.parameter_control_supported not in other.attributes

    def test_decodes_captured_report(self) -> None:
        """Sensors and controls match the panel for the standby report."""
        device = washer()
        assert device.get_attribute(DeviceAttributes.program) == "water_mixed_wash"
        assert device.get_attribute(DeviceAttributes.temperature) == "40"
        assert device.get_attribute(DeviceAttributes.time_remaining) == 68
        assert device.get_attribute(DeviceAttributes.program_control) == (
            "water_mixed_wash"
        )
        assert device.get_attribute(DeviceAttributes.temperature_control) == "40"
        assert device.get_attribute(DeviceAttributes.detergent_control) == "smart"
        assert device.get_attribute(DeviceAttributes.rinse_count) == "2"
        assert device.get_attribute(DeviceAttributes.wash_time_control) == "27"
        assert device.get_attribute(DeviceAttributes.spin_time_control) == "10"
        assert device.get_attribute(DeviceAttributes.parameter_controls_available)

    def test_unverified_features_are_hidden(self) -> None:
        """No reservation, forget-free, spin speed or water level controls."""
        attrs = washer().attributes
        for attr in (
            DeviceAttributes.appointment_control_supported,
            DeviceAttributes.forget_free,
            DeviceAttributes.spin_speed_control,
            DeviceAttributes.water_level_control,
        ):
            assert attr not in attrs

    def test_options(self) -> None:
        """List the knob programs, panel temperatures and linear spin times."""
        device = washer()
        assert len(device.get_parameter_options("program_control")) == 14
        assert device.get_parameter_options("temperature_control") == [
            "cold",
            "20",
            "30",
            "40",
            "60",
            "90",
        ]
        assert device.get_parameter_options("spin_time_control") == [
            "8",
            "9",
            "10",
            "11",
            "12",
        ]
        assert device.get_parameter_options("wash_time_control")[:3] == [
            "24",
            "27",
            "32",
        ]

    @pytest.mark.parametrize(
        ("code", "name"),
        [(0x17, "fast_wash_30"), (0x07, "tub_clean"), (0x6F, "greatwaves")],
    )
    def test_knob_programs(self, code: int, name: str) -> None:
        """Decode programs read while turning the knob."""
        body = bytearray(TUYU_BODY)
        body[4] = code
        assert controls(body).attributes["program_control"] == name

    def test_ninety_degrees(self) -> None:
        """Code 8 is the panel's 90 degree setting."""
        body = bytearray(TUYU_BODY)
        body[7] = 8
        device = washer(body)
        assert device.get_attribute(DeviceAttributes.temperature) == "90"
        assert device.get_attribute(DeviceAttributes.temperature_control) == "90"

    def test_night_wash_flag(self) -> None:
        """Bit 0x10 of byte 13 follows the night-wash key."""
        assert controls().night_wash() is False
        body = bytearray(TUYU_BODY)
        body[13] = 0x50
        assert controls(body).night_wash() is True

    @pytest.mark.parametrize(
        ("attribute", "label", "offset", "raw"),
        [
            ("program_control", "fast_wash_30", 4, 0x17),
            ("temperature_control", "60", 7, 5),
            ("temperature_control", "90", 7, 8),
            ("temperature_control", "cold", 7, 1),
            ("detergent_control", "off", 11, 0),
            ("rinse_count", "3", 6, 0x3F),
            ("spin_time_control", "12", 10, 4),
            ("spin_time_control", "8", 10, 0),
            ("wash_time_control", "32", 9, 1),
        ],
    )
    def test_single_byte_writes(
        self,
        attribute: str,
        label: str,
        offset: int,
        raw: int,
    ) -> None:
        """Every write changes one byte; the rest stays FF (unchanged)."""
        message = controls().make_message(attribute, label, ProtocolVersion.V1)
        expected = bytearray([2] + [255] * 21)
        expected[offset] = raw
        assert message.body == expected

    def test_rejects_unknown_option(self) -> None:
        """Do not write codes the panel never showed."""
        with pytest.raises(ValueError, match="Unsupported"):
            controls().make_message("temperature_control", "95", ProtocolVersion.V1)

    def test_rejects_while_running(self) -> None:
        """Parameters are editable only in standby."""
        body = bytearray(TUYU_BODY)
        body[2] = 2
        with pytest.raises(ValueError, match="standby"):
            controls(body).make_message("temperature_control", "60", ProtocolVersion.V1)

    @pytest.mark.parametrize(("value", "raw"), [(True, 1), (False, 0)])
    def test_start_writes_only_status(self, value: bool, raw: int) -> None:
        """Start/pause must not echo the shifted report like MessageStart."""
        device = washer()
        with patch.object(device, "build_send") as send:
            device.set_attribute(DeviceAttributes.start, value)
        sent = send.call_args_list[0].args[0]
        assert isinstance(sent, MessageParameters)
        assert not isinstance(sent, MessageStart)
        expected = bytearray([2] + [255] * 21)
        expected[2] = raw
        assert sent.body == expected
        assert isinstance(send.call_args_list[1].args[0], MessageQuery)

    def test_start_needs_power_and_bool(self) -> None:
        """Refuse start when off or with a non-bool value, without sending."""
        body = bytearray(TUYU_BODY)
        body[1] = 0
        device = washer(body)
        with (
            patch.object(device, "build_send") as send,
            pytest.raises(ValueError, match="Power"),
        ):
            device.set_attribute(DeviceAttributes.start, True)
        send.assert_not_called()
        with (
            patch.object(device, "build_send") as send,
            pytest.raises(ValueWrongType),
        ):
            device.set_attribute(DeviceAttributes.start, 1)
        send.assert_not_called()
