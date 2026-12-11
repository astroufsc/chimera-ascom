# SPDX-FileCopyrightText: 2015-present William Schoenell <wschoenell@gmail.com>
# SPDX-License-Identifier: GPL-2.0-or-later
"""The Alpaca drivers in a real Manager, proxied over the bus, against the mock server."""

import math
import socket
import threading
import time

import pytest
from astropy.io import fits
from chimera.core.bus import Bus
from chimera.core.chimeraobject import ChimeraObject
from chimera.core.exceptions import ChimeraObjectException
from chimera.core.manager import Manager
from chimera.core.site import Site
from chimera.instruments.telescope import TelescopeBase

from chimera_ascom.instruments.alpacacamera import AlpacaCamera
from chimera_ascom.instruments.alpacafilterwheel import AlpacaFilterWheel
from chimera_ascom.instruments.alpacafocuser import AlpacaFocuser
from chimera_ascom.instruments.alpacatelescope import AlpacaTelescope
from tests.chimera_ascom.mock_alpaca_server import calls, serve

FILTERS = ["R", "G", "B"]


@pytest.fixture
def alpaca():
    server = serve()
    yield server
    server.shutdown()


@pytest.fixture
def manager(alpaca):
    # depends on alpaca so the mock outlives the drivers' __stop__
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    bus = Bus(f"tcp://127.0.0.1:{port}")
    bus_thread = threading.Thread(target=bus.run_forever, daemon=True)
    bus_thread.start()
    assert bus._bus_started.wait(5)
    manager = Manager(bus, site=Site())
    yield manager
    manager.shutdown()
    bus.shutdown()
    bus_thread.join(timeout=10)


def add(manager, alpaca, cls, name="alpaca", **config):
    address = f"127.0.0.1:{alpaca.server_address[1]}"
    proxy = manager.add_class(cls, name, {"address": address} | config)
    return proxy, manager.resources.get(f"/{cls.__name__}/{name}").instance


def wait_for(predicate, timeout=5.0):
    deadline = time.monotonic() + timeout
    while not predicate() and time.monotonic() < deadline:
        time.sleep(0.05)
    return predicate()


def call_within(seconds, fn, *args, **kwargs):
    """fn(*args, **kwargs), failing the test if it is still blocked after seconds."""
    result = {}

    def target():
        try:
            result["value"] = fn(*args, **kwargs)
        except Exception as e:
            result["error"] = e

    thread = threading.Thread(target=target, daemon=True)
    thread.start()
    thread.join(seconds)
    if thread.is_alive():
        # pytest.fail is not an Exception, so pytest.raises does not swallow it
        pytest.fail(f"still blocked after {seconds} s")
    if "error" in result:
        raise result["error"]
    return result.get("value")


def expose(camera, tmp_path, **kwargs):
    (url,) = camera.expose(
        exptime=0.1, filename=str(tmp_path / "alpaca-$DATE-$TIME.fits"), **kwargs
    )
    path = url.split(",")[0].removeprefix("file://")
    with fits.open(path) as hdul:
        return hdul[0].header, hdul[0].data.copy()


def zenith(manager):
    site = manager.site
    return math.degrees(site.lst_in_rads()) / 15.0, site.latitude_in_degs()


# filter wheel


def test_filters_go_to_their_slots(manager, alpaca):
    wheel, _ = add(manager, alpaca, AlpacaFilterWheel, filters=FILTERS)
    events = []
    wheel.filter_change += lambda new, old: events.append((new, old))

    for slot, name in [(2, "B"), (0, "R"), (1, "G")]:
        wheel.set_filter(name)
        assert alpaca.state.fw["position"] == slot
        assert wheel.get_filter() == name

    # the bus does not keep event order
    assert wait_for(lambda: {("B", "R"), ("R", "B"), ("G", "R")} <= set(events))


def test_set_filter_applies_focus_offsets(manager, alpaca):
    focuser, _ = add(manager, alpaca, AlpacaFocuser)
    wheel, _ = add(
        manager,
        alpaca,
        AlpacaFilterWheel,
        filters=FILTERS,
        focuser="/AlpacaFocuser/alpaca",
        focus_offsets={"G": -40, "B": 100},
    )
    assert focuser.get_position() == 3500

    wheel.set_filter("B")
    assert focuser.get_position() == 3600
    wheel.set_filter("G")
    assert focuser.get_position() == 3460
    wheel.set_filter("R")
    assert focuser.get_position() == 3500


@pytest.mark.parametrize(
    "config",
    [
        {"filters": "R G B"},
        {"filters": {"R": 0, "G": 1}},
        {"filters": ["R", "G", "B", "LUNAR", "CLEAR"]},
        {"filters": FILTERS, "focus_offsets": {"B": 100, "Q": 5}},
    ],
    ids=["string", "mapping", "more-than-slots", "offset-for-unknown-filter"],
)
def test_bad_filter_config_fails_start(manager, alpaca, config):
    with pytest.raises(ChimeraObjectException):
        add(manager, alpaca, AlpacaFilterWheel, **config)


def test_slot_missing_from_filters_reads_as_none(manager, alpaca):
    alpaca.state.fw["position"] = alpaca.state.fw["target"] = 2
    wheel, _ = add(manager, alpaca, AlpacaFilterWheel, filters=["R", "G"])

    assert wheel.get_filter() is None
    wheel.set_filter("G")
    assert alpaca.state.fw["position"] == 1


def test_unknown_filter_is_refused(manager, alpaca):
    wheel, _ = add(manager, alpaca, AlpacaFilterWheel, filters=FILTERS)
    with pytest.raises(Exception, match="Invalid filter"):
        wheel.set_filter("LUNAR")
    assert calls(alpaca, "PUT", "filterwheel", "position") == 0


# focuser


def test_focuser_without_temperature_keeps_its_cards(manager, alpaca):
    del alpaca.state.foc["temperature"]
    focuser, _ = add(manager, alpaca, AlpacaFocuser)

    cards = {card[0]: card[1] for card in focuser.get_metadata({})}

    assert cards["FOCUSER"] == "Alpaca: Mock Alpaca Focuser"
    assert cards["FOCUS"] == 3500
    assert "FOCUSTEM" not in cards


def test_focuser_move_timeout_halts(manager, alpaca):
    alpaca.state.foc["move_time"] = 30
    focuser, _ = add(manager, alpaca, AlpacaFocuser, move_timeout=0.5)

    with pytest.raises(Exception, match="still moving"):
        call_within(5, focuser.move_to, 4000)
    assert calls(alpaca, "PUT", "focuser", "halt") == 1


# camera


@pytest.mark.parametrize(
    "imagebytes,bitpix", [(False, 32), (True, 16)], ids=["json", "imagebytes"]
)
def test_expose_writes_the_server_dtype(manager, alpaca, tmp_path, imagebytes, bitpix):
    alpaca.state.cam["imagebytes"] = imagebytes
    camera, _ = add(manager, alpaca, AlpacaCamera)
    readouts = []
    camera.readout_complete += lambda url, status: readouts.append((url, status))

    header, data = expose(camera, tmp_path)

    assert header["BITPIX"] == bitpix
    assert data.shape == (48, 64)
    # the mock's pixel at x, y is x * 1000 + y
    assert data[5, 7] == 7005
    assert data[47, 63] == 63047
    assert header["GAIN"] == 1.5
    assert wait_for(lambda: len(readouts) == 1)
    assert readouts[0][0].startswith("file://")
    assert readouts[0][1] == "OK"


def test_frame_carries_focuser_and_filter_cards(manager, alpaca, tmp_path):
    del alpaca.state.foc["temperature"]
    add(manager, alpaca, AlpacaFocuser)
    wheel, _ = add(
        manager,
        alpaca,
        AlpacaFilterWheel,
        filters=FILTERS,
        focuser="/AlpacaFocuser/alpaca",
        focus_offsets={"B": 100},
    )
    camera, _ = add(manager, alpaca, AlpacaCamera)
    wheel.set_filter("B")

    header, _ = expose(camera, tmp_path)

    assert header["FOCUSER"] == "Alpaca: Mock Alpaca Focuser"
    assert header["FOCUS"] == 3600
    assert header["FILTER"] == "B"
    assert header["FOCUSOFF"] == 100
    assert "FOCUSTEM" not in header


def test_camera_without_gain(manager, alpaca, tmp_path):
    del alpaca.state.cam["electronsperadu"]
    camera, cam = add(manager, alpaca, AlpacaCamera)

    assert "gain: 0.00" in str(cam.get_readout_modes()[1])
    header, _ = expose(camera, tmp_path)
    assert "GAIN" not in header


def test_binning_and_window_reach_the_device(manager, alpaca, tmp_path):
    camera, _ = add(manager, alpaca, AlpacaCamera)

    header, data = expose(camera, tmp_path, binning="2x2", window="1:10,1:8")

    cam = alpaca.state.cam
    assert (cam["binx"], cam["numx"], cam["numy"]) == (2, 10, 8)
    assert data.shape == (8, 10)
    assert header["CCDSUM"] == "2 2"


def test_abort_exposure_stops_the_camera(manager, alpaca, tmp_path):
    camera, _ = add(manager, alpaca, AlpacaCamera)
    result = {}
    thread = threading.Thread(
        target=lambda: result.setdefault(
            "urls", camera.expose(exptime=5, filename=str(tmp_path / "abort"))
        )
    )
    thread.start()
    assert wait_for(lambda: calls(alpaca, "PUT", "camera", "startexposure") == 1)

    assert camera.abort_exposure()
    thread.join(5)

    assert list(result["urls"]) == []
    assert calls(alpaca, "PUT", "camera", "stopexposure") == 1


def test_image_never_ready_is_stopped(manager, alpaca, tmp_path):
    alpaca.state.cam["readout_time"] = 60
    camera, _ = add(manager, alpaca, AlpacaCamera, readout_timeout=0.5)

    with pytest.raises(Exception, match="not ready"):
        call_within(5, camera.expose, exptime=0.1, filename=str(tmp_path / "x"))
    assert calls(alpaca, "PUT", "camera", "stopexposure") == 1


def test_hung_download_times_out(manager, alpaca, tmp_path):
    alpaca.state.cam["download_delay"] = 4
    camera, _ = add(manager, alpaca, AlpacaCamera, readout_timeout=1)
    readouts = []
    camera.readout_complete += lambda url, status: readouts.append(status)

    with pytest.raises(Exception, match="download"):
        call_within(3, camera.expose, exptime=0.1, filename=str(tmp_path / "x"))
    assert wait_for(lambda: readouts == ["ERROR"])


def test_download_does_not_stall_other_devices(manager, alpaca, tmp_path):
    alpaca.state.cam["download_delay"] = 2
    focuser, _ = add(manager, alpaca, AlpacaFocuser)
    camera, _ = add(manager, alpaca, AlpacaCamera)
    thread = threading.Thread(
        target=camera.expose, kwargs={"exptime": 0.1, "filename": str(tmp_path / "x")}
    )
    thread.start()
    assert wait_for(lambda: calls(alpaca, "GET", "camera", "imagearray") == 1)

    t0 = time.monotonic()
    focuser.get_position()
    assert time.monotonic() - t0 < 1
    thread.join(5)


# telescope


def test_slew_fires_events_and_checks_the_horizon(manager, alpaca):
    telescope, _ = add(manager, alpaca, AlpacaTelescope)
    events = {}
    telescope.slew_begin += lambda ra, dec, epoch: events.setdefault(
        "begin", (ra, dec, epoch)
    )
    telescope.slew_complete += lambda ra, dec, status: events.setdefault(
        "complete", (ra, dec, status)
    )
    ra, dec = zenith(manager)

    telescope.slew_to_ra_dec(ra, dec)

    assert wait_for(lambda: "complete" in events)
    assert events["begin"] == pytest.approx((ra, dec, 2000))
    assert events["complete"][:2] == pytest.approx((ra, dec))
    assert events["complete"][2] == "OK"

    with pytest.raises(Exception, match="ObjectTooLowException"):
        telescope.slew_to_ra_dec((ra + 12) % 24, -dec)


def test_slew_that_never_ends_is_aborted(manager, alpaca):
    alpaca.state.tel["slew_time"] = 30
    telescope, _ = add(manager, alpaca, AlpacaTelescope, max_slew_time=0.5)
    statuses = []
    telescope.slew_complete += lambda ra, dec, status: statuses.append(status)

    with pytest.raises(Exception, match="did not finish"):
        call_within(5, telescope.slew_to_ra_dec, *zenith(manager))
    assert calls(alpaca, "PUT", "telescope", "abortslew") == 1
    assert wait_for(lambda: statuses == ["ERROR"])


def test_abort_slew(manager, alpaca):
    alpaca.state.tel["slew_time"] = 30
    telescope, _ = add(manager, alpaca, AlpacaTelescope)
    statuses = []
    telescope.slew_complete += lambda ra, dec, status: statuses.append(status)
    thread = threading.Thread(target=telescope.slew_to_ra_dec, args=zenith(manager))
    thread.start()
    assert wait_for(telescope.is_slewing)

    call_within(5, telescope.abort_slew)
    thread.join(5)

    assert not thread.is_alive()
    assert calls(alpaca, "PUT", "telescope", "abortslew") == 1
    assert wait_for(lambda: statuses == ["ABORTED"])


class Override(ChimeraObject):
    def get_metadata(self, request):
        return [("OVERRIDE", 1, "from the override")]


def test_metadata_override_is_returned_untouched(manager, alpaca):
    telescope, _ = add(manager, alpaca, AlpacaTelescope)
    assert "PIERSIDE" in [card[0] for card in telescope.get_metadata({})]

    manager.add_class(Override, "headers")
    telescope.set_metadata_method("/Override/headers")

    assert [tuple(card) for card in telescope.get_metadata({})] == [
        ("OVERRIDE", 1, "from the override")
    ]


def test_topocentric_mount(manager, alpaca):
    alpaca.state.tel["equatorialsystem"] = 1  # equTopocentric
    telescope, _ = add(manager, alpaca, AlpacaTelescope)
    ra, dec = zenith(manager)

    telescope.slew_to_ra_dec(ra, dec)

    # the mount is commanded in the epoch of date, answers in J2000
    assert abs(alpaca.state.tel["rightascension"] - ra) > 0.005
    assert telescope.get_position_ra_dec() == pytest.approx((ra, dec), abs=1e-4)
    telescope.get_ra()
    telescope.get_dec()
    assert calls(alpaca, "GET", "telescope", "equatorialsystem") == 1


def test_pier_flip_runs_through_core_control(manager, alpaca):
    # the pier flip lives in TelescopeBase.control(); drivers only add _control()
    assert [c for c in AlpacaTelescope.__mro__ if "control" in vars(c)][0] is (
        TelescopeBase
    )
    telescope, tel = add(manager, alpaca, AlpacaTelescope)
    ra, dec = zenith(manager)
    alpaca.state.tel.update(rightascension=ra, declination=dec, tracking=True)

    ha = manager.site.ra_to_ha(tel._ra_of_date(*tel.get_position_ra_dec()))
    tel._last_ha = ha - 0.002
    tel["pier_flip_ha"] = ha - 0.001
    tel.control()

    # re-slewed to where it already points
    assert wait_for(
        lambda: calls(alpaca, "PUT", "telescope", "slewtocoordinatesasync") == 1
    )
    assert alpaca.state.tel["rightascension"] == pytest.approx(ra)
