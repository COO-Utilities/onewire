"""Unit tests for the OneWire controller interface.

All network I/O is mocked; no hardware is required.
"""
# pylint: disable=redefined-outer-name,protected-access
from unittest.mock import MagicMock, patch

import pytest

import onewire
from onewire import (  # pylint: disable=no-name-in-module
    ONEWIRE,
    ONEWIREDATA,
    EDS0065DATA,
    EDS0068DATA,
    PARAMETER_QUERY,
    HttpResponseError,
    DeviceConnectionError,
)

NS = "http://www.embeddeddatasystems.com/schema/owserver"

SAMPLE_XML = f"""<Devices-Detail-Response xmlns="{NS}">
<PollCount>1234</PollCount>
<DevicesConnected>2</DevicesConnected>
<LoopTime>0.512</LoopTime>
<DevicesConnectedChannel1>1</DevicesConnectedChannel1>
<DevicesConnectedChannel2>1</DevicesConnectedChannel2>
<DevicesConnectedChannel3>0</DevicesConnectedChannel3>
<DataErrorsChannel1>0</DataErrorsChannel1>
<DataErrorsChannel2>3</DataErrorsChannel2>
<DataErrorsChannel3>0</DataErrorsChannel3>
<VoltageChannel1>4.95</VoltageChannel1>
<VoltageChannel2>4.90</VoltageChannel2>
<VoltageChannel3>4.85</VoltageChannel3>
<VoltagePower>5.02</VoltagePower>
<DeviceName>OWServer_v2-Enet</DeviceName>
<HostName>test-owserver</HostName>
<MACAddress>00:11:22:33:44:55</MACAddress>
<DateTime>2026-12-02 12:00:00</DateTime>
<owd_EDS0065>
<Name>EDS0065</Name>
<ROMId>AA00000000000065</ROMId>
<Health>7</Health>
<Channel>1</Channel>
<RawData>0102030405</RawData>
<PrimaryValue>45.20 %RH</PrimaryValue>
<Temperature>21.50</Temperature>
<Humidity>45.20</Humidity>
<DewPoint>9.10</DewPoint>
<Humidex>23.40</Humidex>
<HeatIndex>21.00</HeatIndex>
<Version>3.10</Version>
</owd_EDS0065>
<owd_EDS0068>
<Name>EDS0068</Name>
<ROMId>BB00000000000068</ROMId>
<Health>6</Health>
<Channel>2</Channel>
<RawData>0607080910</RawData>
<PrimaryValue>30.10 %RH</PrimaryValue>
<Temperature>18.25</Temperature>
<Humidity>30.10</Humidity>
<DewPoint>0.50</DewPoint>
<Humidex>17.00</Humidex>
<HeatIndex>17.50</HeatIndex>
<BarometricPressureMb>1013.25</BarometricPressureMb>
<BarometricPressureHg>29.92</BarometricPressureHg>
<Light>350</Light>
<Version>2.20</Version>
</owd_EDS0068>
</Devices-Detail-Response>"""


def http_response(xml=SAMPLE_XML, status="200 OK"):
    """Build a raw HTTP response as returned by the OW-SERVER."""
    return (
        f"HTTP/1.1 {status}\r\nContent-Type: text/xml\r\n\r\n"
        f'<?xml version="1.0" encoding="UTF-8"?>\r\n{xml}'
    ).encode("ascii")


def chunks(data, size):
    """Split bytes into fixed-size chunks."""
    return [data[i:i + size] for i in range(0, len(data), size)]


@pytest.fixture
def controller():
    """An unconnected controller that does not log to a file."""
    return ONEWIRE(log=False)


@pytest.fixture
def connected(controller):
    """A controller with a mocked, connected socket."""
    controller.sock = MagicMock()
    controller.host = "10.0.0.1"
    controller.port = 80
    controller._set_connected(True)
    return controller


# --------------------------------------------------------------------------
# Data classes
# --------------------------------------------------------------------------

def test_sensor_dataclass_defaults():
    """All sensor data fields default to None."""
    assert all(v is None for v in vars(EDS0065DATA()).values())
    assert all(v is None for v in vars(EDS0068DATA()).values())


def test_onewiredata_defaults_are_independent():
    """Sensor lists default to empty and are not shared between instances."""
    first, second = ONEWIREDATA(), ONEWIREDATA()
    assert first.eds0065_data == [] and first.eds0068_data == []
    first.eds0065_data.append(EDS0065DATA())
    assert second.eds0065_data == []


def test_read_sensors_empty():
    """No sensors gives empty lists."""
    data = ONEWIREDATA()
    assert not data.read_sensors()
    assert not data.read_temperature()
    assert not data.read_humidity()


def test_read_methods_combine_both_sensor_types():
    """Read methods include both sensor types and skip None values."""
    data = ONEWIREDATA(
        eds0065_data=[
            EDS0065DATA(rom_id="A", temperature=20.0, humidity=40.0),
            EDS0065DATA(rom_id="B"),
        ],
        eds0068_data=[EDS0068DATA(rom_id="C", temperature=15.0, humidity=None)],
    )
    sensors = data.read_sensors()
    assert [s["rom_id"] for s in sensors] == ["A", "B", "C"]
    assert "pressure_mb" in sensors[2] and "pressure_mb" not in sensors[0]
    assert data.read_temperature() == [
        {"rom_id": "A", "temperature": 20.0},
        {"rom_id": "C", "temperature": 15.0},
    ]
    assert data.read_humidity() == [{"rom_id": "A", "humidity": 40.0}]


def test_read_methods_keep_zero_values():
    """A value of 0.0 is a valid reading, not a missing one."""
    data = ONEWIREDATA(eds0065_data=[EDS0065DATA(rom_id="Z", temperature=0.0, humidity=0.0)])
    assert data.read_temperature() == [{"rom_id": "Z", "temperature": 0.0}]
    assert data.read_humidity() == [{"rom_id": "Z", "humidity": 0.0}]


# --------------------------------------------------------------------------
# Construction
# --------------------------------------------------------------------------

def test_not_connected():
    """Test not connected."""
    controller = ONEWIRE()
    assert not controller.connected


def test_init_defaults(controller):
    """Constructor sets expected defaults."""
    assert controller.host is None
    assert controller.port == 80
    assert controller.timeout == 1
    assert controller.sock is None
    assert controller.ow_data is None
    assert controller.logger is None
    assert not controller.is_connected()


def test_init_custom_timeout():
    """Timeout is configurable."""
    assert ONEWIRE(timeout=5, log=False).timeout == 5


# --------------------------------------------------------------------------
# connect / disconnect
# --------------------------------------------------------------------------

def test_connection_fail():
    """Test connection failure."""
    controller = ONEWIRE()
    with pytest.raises(onewire.DeviceConnectionError):
        controller.connect("127.0.0.1", 9999)


def test_connect_success(controller):
    """Successful connect sets state and socket timeout."""
    with patch("onewire.socket.socket") as mock_socket:
        sock = mock_socket.return_value
        controller.connect("10.0.0.1", 8080)
    sock.connect.assert_called_once_with(("10.0.0.1", 8080))
    sock.settimeout.assert_called_once_with(controller.timeout)
    assert controller.is_connected()
    assert controller.host == "10.0.0.1"
    assert controller.port == 8080
    assert controller.sock is sock


@pytest.mark.parametrize("error", [ConnectionRefusedError("refused"), OSError("unreachable")])
def test_connect_socket_errors_raise(controller, error):
    """Socket errors are wrapped in DeviceConnectionError."""
    with patch("onewire.socket.socket") as mock_socket:
        mock_socket.return_value.connect.side_effect = error
        with pytest.raises(DeviceConnectionError, match="10.0.0.1:80"):
            controller.connect("10.0.0.1", 80)
    assert not controller.is_connected()


@pytest.mark.parametrize("host, port", [
    ("10.0.0.1", "80"),
    (12345, 80),
    (None, 80),
])
def test_connect_invalid_params(controller, host, port):
    """Invalid parameters do not open a socket."""
    with patch("onewire.socket.socket") as mock_socket:
        controller.connect(host, port)
    mock_socket.assert_not_called()
    assert not controller.is_connected()
    assert controller.status == -1


def test_connect_invalid_con_type(controller):
    """Unsupported connection types are rejected."""
    with patch("onewire.socket.socket") as mock_socket:
        controller.connect("10.0.0.1", 80, con_type="serial")
    mock_socket.assert_not_called()
    assert not controller.is_connected()
    assert "Invalid connection type" in controller.status_string


def test_disconnect_when_not_connected(controller):
    """Disconnecting while disconnected only warns."""
    controller.disconnect()
    assert not controller.is_connected()
    assert "Already disconnected" in controller.status_string


def test_disconnect_closes_socket(connected):
    """Disconnect closes and clears the socket."""
    sock = connected.sock
    connected.disconnect()
    sock.close.assert_called_once()
    assert connected.sock is None
    assert not connected.is_connected()


def test_disconnect_close_error(connected):
    """Socket close failures raise IOError."""
    connected.sock.close.side_effect = OSError("boom")
    with pytest.raises(IOError, match="Failed to close connection"):
        connected.disconnect()


# --------------------------------------------------------------------------
# _send_command / _read_reply
# --------------------------------------------------------------------------

def test_send_command_not_connected(controller):
    """Sending while disconnected returns False."""
    assert controller._send_command("x") is False


def test_send_command_success(connected):
    """Commands are sent ASCII-encoded."""
    assert connected._send_command(PARAMETER_QUERY) is True
    connected.sock.sendall.assert_called_once_with(PARAMETER_QUERY.encode("ascii"))


def test_send_command_error(connected):
    """Send failures raise IOError."""
    connected.sock.sendall.side_effect = OSError("broken pipe")
    with pytest.raises(IOError, match="Failed to write message"):
        connected._send_command("x")


def test_read_reply_not_connected(controller):
    """Reading while disconnected returns empty bytes."""
    assert controller._read_reply() == b""


def test_read_reply_success(connected):
    """Replies are returned as raw bytes."""
    connected.sock.recv.return_value = b"HTTP/1.1 200 OK\r\n"
    assert connected._read_reply() == b"HTTP/1.1 200 OK\r\n"
    connected.sock.recv.assert_called_once_with(25000)


def test_read_reply_error(connected):
    """Receive failures raise IOError."""
    connected.sock.recv.side_effect = TimeoutError("timed out")
    with pytest.raises(IOError, match="Failed to _read_reply"):
        connected._read_reply()


# --------------------------------------------------------------------------
# get_data
# --------------------------------------------------------------------------

def test_get_data_parses_controller_fields(connected):
    """Controller-level fields are parsed with the right types."""
    connected.sock.recv.side_effect = [http_response()]
    connected.get_data()
    data = connected.ow_data
    assert data.poll_count == 1234
    assert data.total_devices == 2
    assert data.loop_time == pytest.approx(0.512)
    assert (data.ch1_connected, data.ch2_connected, data.ch3_connected) == (1, 1, 0)
    assert (data.ch1_error, data.ch2_error, data.ch3_error) == (0, 3, 0)
    assert data.ch1_voltage == pytest.approx(4.95)
    assert data.ch2_voltage == pytest.approx(4.90)
    assert data.ch3_voltage == pytest.approx(4.85)
    assert data.voltage_power == pytest.approx(5.02)
    assert data.device_name == "OWServer_v2-Enet"
    assert data.hostname == "test-owserver"
    assert data.mac_address == "00:11:22:33:44:55"
    assert data.datetime == "2026-12-02 12:00:00"


def test_get_data_parses_eds0065(connected):
    """EDS0065 sensor fields are parsed."""
    connected.sock.recv.side_effect = [http_response()]
    connected.get_data()
    assert len(connected.ow_data.eds0065_data) == 1
    assert connected.ow_data.eds0065_data[0] == EDS0065DATA(
        rom_id="AA00000000000065", device_type="EDS0065", health=7, channel=1,
        raw_data="0102030405", relative_humidity=45.2, temperature=21.5,
        humidity=45.2, dew_point=9.1, humidex=23.4, heat_index=21.0, version=3.1,
    )


def test_get_data_parses_eds0068(connected):
    """EDS0068 sensor fields are parsed."""
    connected.sock.recv.side_effect = [http_response()]
    connected.get_data()
    assert len(connected.ow_data.eds0068_data) == 1
    assert connected.ow_data.eds0068_data[0] == EDS0068DATA(
        rom_id="BB00000000000068", device_type="EDS0068", health=6, channel=2,
        raw_data="0607080910", relative_humidity=30.1, temperature=18.25,
        humidity=30.1, dew_point=0.5, humidex=17.0, heat_index=17.5,
        pressure_mb=1013.25, pressure_hg=29.92, illuminance=350, version=2.2,
    )


def test_get_data_sends_query_and_disconnects(connected):
    """get_data sends the query and drops the connection afterwards."""
    sock = connected.sock
    sock.recv.side_effect = [http_response()]
    connected.get_data()
    sock.sendall.assert_called_once_with(PARAMETER_QUERY.encode("ascii"))
    sock.close.assert_called_once()
    assert not connected.is_connected()


def test_get_data_reads_chunked_response(connected):
    """Responses split over many recv calls are reassembled."""
    parts = chunks(http_response(), 200)
    assert len(parts) > 2
    connected.sock.recv.side_effect = parts
    connected.get_data()
    assert connected.ow_data.poll_count == 1234
    assert len(connected.ow_data.read_sensors()) == 2
    assert connected.sock is None


@pytest.mark.parametrize("status", ["404 Not Found", "500 Internal Server Error"])
def test_get_data_http_error(connected, status):
    """Non-200 responses raise HttpResponseError."""
    connected.sock.recv.side_effect = [http_response(status=status)]
    with pytest.raises(HttpResponseError, match=status.split()[0]):
        connected.get_data()


def test_get_data_reconnects_when_disconnected(controller):
    """get_data connects using the stored host and port if needed."""
    controller.host, controller.port = "10.0.0.1", 8080
    with patch("onewire.socket.socket") as mock_socket:
        mock_socket.return_value.recv.side_effect = [http_response()]
        controller.get_data()
    mock_socket.return_value.connect.assert_called_once_with(("10.0.0.1", 8080))
    assert controller.ow_data.total_devices == 2


def test_get_data_fresh_data_each_call(connected):
    """Repeated calls replace rather than append sensor data."""
    with patch("onewire.socket.socket") as mock_socket:
        connected.sock.recv.side_effect = [http_response()]
        connected.get_data()
        first = connected.ow_data
        mock_socket.return_value.recv.side_effect = [http_response()]
        connected.get_data()
    assert connected.ow_data is not first
    assert len(connected.ow_data.eds0065_data) == 1
    assert len(connected.ow_data.eds0068_data) == 1


def test_get_data_multiple_sensors_and_unknown_tags(connected):
    """Multiple sensors of one type are kept; unknown tags are ignored."""
    xml = (
        f'<Devices-Detail-Response xmlns="{NS}">'
        "<Unknown>x</Unknown>"
        "<owd_EDS0065><ROMId>A1</ROMId><Temperature>1.0</Temperature>"
        "<Mystery>9</Mystery></owd_EDS0065>"
        "<owd_EDS0065><ROMId>A2</ROMId><Temperature>2.0</Temperature></owd_EDS0065>"
        "<owd_DS18B20><ROMId>X</ROMId></owd_DS18B20>"
        "</Devices-Detail-Response>"
    )
    connected.sock.recv.side_effect = [http_response(xml)]
    connected.get_data()
    assert connected.ow_data.read_temperature() == [
        {"rom_id": "A1", "temperature": 1.0},
        {"rom_id": "A2", "temperature": 2.0},
    ]
    assert connected.ow_data.eds0068_data == []
    assert connected.ow_data.poll_count is None


# --------------------------------------------------------------------------
# get_atomic_value
# --------------------------------------------------------------------------

@pytest.mark.parametrize("item", ["", "pressure", "TEMPERATURE"])
def test_get_atomic_value_invalid_item(connected, item):
    """Disallowed items return None without querying the device."""
    assert connected.get_atomic_value(item) is None
    connected.sock.sendall.assert_not_called()
    assert "Item not allowed" in connected.status_string


@pytest.mark.parametrize("item, expected", [
    ("temperature", [21.5, 18.25]),
    ("humidity", [45.2, 30.1]),
    ("dew_point", [9.1, 0.5]),
])
def test_get_atomic_value(connected, item, expected):
    """Allowed items return one value per sensor."""
    connected.sock.recv.side_effect = [http_response()]
    assert connected.get_atomic_value(item) == pytest.approx(expected)
