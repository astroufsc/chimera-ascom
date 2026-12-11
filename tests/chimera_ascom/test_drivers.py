# SPDX-FileCopyrightText: 2015-present William Schoenell <wschoenell@gmail.com>
# SPDX-License-Identifier: GPL-2.0-or-later

"""Driver tests against a mock Alpaca server (tests/chimera_ascom/mock_alpaca_server.py)."""

import pytest
from chimera.interfaces.camera import CameraFeature, Shutter

from chimera_ascom.instruments.alpacacamera import AlpacaCamera
from chimera_ascom.instruments.alpacafilterwheel import AlpacaFilterWheel
from chimera_ascom.instruments.alpacafocuser import AlpacaFocuser
from chimera_ascom.instruments.alpacatelescope import AlpacaTelescope
from tests.chimera_ascom.mock_alpaca_server import serve

# chimera events need a running manager/event bus, which these driver-level
# tests do not have: no-op them.
EVENTS = [
    "filter_change",
    "slew_begin",
    "slew_complete",
    "tracking_started",
    "tracking_stopped",
    "park_complete",
    "unpark_complete",
    "sync_complete",
    "expose_begin",
    "expose_complete",
    "readout_begin",
    "readout_complete",
    "temperature_change",
]


@pytest.fixture
def alpaca_server():
    server = serve()
    yield server
    server.shutdown()


def configure(instrument, server):
    instrument["address"] = f"127.0.0.1:{server.server_address[1]}"
    instrument["device_number"] = 0
    for name in EVENTS:
        if hasattr(instrument, name):
            setattr(instrument, name, lambda *args, **kwargs: None)
    return instrument


@pytest.fixture
def focuser(alpaca_server):
    focuser = configure(AlpacaFocuser(), alpaca_server)
    focuser.__start__()
    yield focuser
    focuser.__stop__()


@pytest.fixture
def filterwheel(alpaca_server):
    filterwheel = configure(AlpacaFilterWheel(), alpaca_server)
    filterwheel["filters"] = ["R", "G", "B"]
    filterwheel.__start__()
    yield filterwheel
    filterwheel.__stop__()


@pytest.fixture
def telescope(alpaca_server):
    telescope = configure(AlpacaTelescope(), alpaca_server)
    # site-based limit validation needs a chimera manager: skip it here
    telescope._validate_ra_dec = lambda ra, dec: True
    telescope._validate_alt_az = lambda alt, az: True
    telescope.__start__()
    yield telescope
    telescope.__stop__()


@pytest.fixture
def camera(alpaca_server):
    camera = configure(AlpacaCamera(), alpaca_server)
    camera.__start__()
    yield camera
    camera.__stop__()


class TestFocuser:
    def test_start(self, focuser):
        assert focuser["focuser_model"] == "Alpaca: Mock Alpaca Focuser"
        assert focuser.get_range() == (0, 7000)
        assert focuser.get_position() == 3500

    def test_moves(self, focuser):
        focuser.move_to(4000)
        assert focuser.get_position() == 4000
        focuser.move_in(500)
        assert focuser.get_position() == 3500
        focuser.move_out(250)
        assert focuser.get_position() == 3750

    def test_move_out_of_range(self, focuser):
        with pytest.raises(Exception, match="boundaries"):
            focuser.move_to(99999)

    def test_temperature(self, focuser):
        assert focuser.get_temperature() == 12.5


class TestFilterWheel:
    def test_start(self, filterwheel):
        assert filterwheel["filter_wheel_model"] == "Alpaca: Mock Alpaca FilterWheel"
        assert filterwheel.get_filter() == "R"

    def test_set_filter(self, filterwheel, alpaca_server):
        filterwheel.set_filter("B")
        assert filterwheel.get_filter() == "B"
        assert alpaca_server.state.fw["position"] == 2
        filterwheel.set_filter("G")
        assert filterwheel.get_filter() == "G"
        assert alpaca_server.state.fw["position"] == 1

    def test_invalid_filter(self, filterwheel):
        with pytest.raises(Exception, match="Invalid filter"):
            filterwheel.set_filter("X")


class TestTelescope:
    def test_start(self, telescope):
        assert telescope["model"] == "Alpaca: Mock Alpaca Telescope"
        assert telescope.get_position_ra_dec() == (10.0, 20.0)
        assert not telescope.is_slewing()

    def test_slew_ra_dec(self, telescope):
        telescope.slew_to_ra_dec(11.5, 25.0)
        assert telescope.get_position_ra_dec() == (11.5, 25.0)
        assert telescope.is_tracking()

    def test_slew_alt_az(self, telescope):
        telescope.slew_to_alt_az(50.0, 200.0)
        assert telescope.get_position_alt_az() == (50.0, 200.0)

    def test_sync(self, telescope):
        telescope.sync_ra_dec(11.6, 25.1)
        assert telescope.get_position_ra_dec() == (11.6, 25.1)

    def test_park_unpark(self, telescope):
        telescope.park()
        assert telescope.is_parked()

        with pytest.raises(Exception, match="parked"):
            telescope.slew_to_ra_dec(1.0, 2.0)

        telescope.unpark()
        assert not telescope.is_parked()
        assert telescope.is_tracking()

    def test_pier_side(self, telescope):
        assert telescope.get_pier_side().value == "EAST"


class FakeRequest(dict):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.headers = []


class TestCamera:
    def test_start(self, camera):
        assert camera["camera_model"] == "Alpaca: Mock Alpaca Camera"
        assert camera.get_physical_size() == (64, 48)
        assert camera.get_pixel_size() == (9.0, 9.0)
        assert camera.get_binnings() == {"1x1": 1, "2x2": 2}

    def test_cooling(self, camera):
        assert camera.supports(CameraFeature.TEMPERATURE_CONTROL)
        assert camera.start_cooling(-20.0)
        assert camera.is_cooling()
        assert camera.get_set_point() == -20.0
        assert camera.get_temperature() == -10.0
        assert camera.stop_cooling()

    def test_expose_readout(self, camera):
        request = FakeRequest(
            exptime=0.4, shutter=Shutter.OPEN, binning="1x1", window=None
        )

        saved = {}

        def fake_save_image(req, pix, extras):
            saved["pix"] = pix
            saved["extras"] = extras

            class FakeImage:
                def url(self):
                    return "fake://image"

            return FakeImage()

        camera._save_image = fake_save_image

        camera._expose(request)
        image = camera._readout(request)

        assert image is not None
        # mock image is 64x48 column-major [x][y] with pixel = x * 1000 + y;
        # driver transposes to row-major [y][x]
        assert saved["pix"].shape == (48, 64)
        assert saved["pix"][5][7] == 7005
        assert str(saved["extras"]["frame_start_time"]) == "2026-07-12 05:00:00"
        assert saved["extras"]["binning_factor"] == 1
        assert any(header[0] == "GAIN" for header in request.headers)
