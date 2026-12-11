# SPDX-FileCopyrightText: 2015-present William Schoenell <wschoenell@gmail.com>
# SPDX-License-Identifier: GPL-2.0-or-later

import datetime as dt
import time

import numpy as np
import requests
from alpaca.camera import Camera, CameraStates
from alpaca.exceptions import NotImplementedException
from chimera.core.exceptions import ChimeraException
from chimera.core.lock import lock
from chimera.instruments.camera import CameraBase
from chimera.interfaces.camera import (
    CameraFeature,
    CameraStatus,
    ReadoutMode,
    Shutter,
)

# ImageBytes element type codes (Alpaca API reference) as little-endian dtypes
IMAGEBYTES_DTYPES = {
    1: "<i2",
    2: "<i4",
    3: "<f8",
    4: "<f4",
    5: "<u8",
    6: "u1",
    7: "<i8",
    8: "<u2",
    9: "<u4",
}
# JSON ImageArray "Type": Int16, Int32, Double
JSON_DTYPES = {1: np.int16, 2: np.int32, 3: np.float64}


class AlpacaCamera(CameraBase):
    """
    Chimera instrument for cameras exposed through the ASCOM Alpaca
    HTTP/REST protocol (https://www.ascom-alpaca.org).
    """

    __config__ = {
        # one key: chimera pops instrument-level host:/port: as a remote-manager address
        "address": "localhost:11111",
        "device_number": 0,  # Alpaca device number on the server
        "protocol": "http",  # http or https
        "max_binning": 4,  # build square binning modes up to this factor
        "poll_interval": 0.1,  # s, device status polling interval
        # s, wait for the image past the exposure end; also the download's timeout
        "readout_timeout": 60,
    }

    def __init__(self):
        CameraBase.__init__(self)

        self._alpaca = None
        self._last_frame_start = None
        self._gain = None

        self._adcs = {"unknown": 0}
        self._binnings = {}
        self._binning_factors = {}
        self._readout_modes = {}
        self._supports = {}

    def __start__(self):
        self.open()

        try:
            self._exposure_min = self._alpaca.ExposureMin
        except NotImplementedException:
            self._exposure_min = 0.0
        try:
            self._exposure_max = self._alpaca.ExposureMax
        except NotImplementedException:
            self._exposure_max = None

        self._pixel_width = self._alpaca.PixelSizeX
        self._pixel_height = self._alpaca.PixelSizeY
        self["ccd_width"] = self._alpaca.CameraXSize
        self["ccd_height"] = self._alpaca.CameraYSize

        try:
            self._gain = self._alpaca.ElectronsPerADU
        except NotImplementedException:
            self._gain = None

        # build square binning modes supported by the device
        max_binning = min(
            self._alpaca.MaxBinX, self._alpaca.MaxBinY, self["max_binning"]
        )
        for b in range(1, max_binning + 1):
            binning = f"{b}x{b}"
            self._binnings[binning] = b
            self._binning_factors[binning] = b

            readout_mode = ReadoutMode()
            readout_mode.mode = b
            # ReadoutMode.__str__ formats gain as a float: keep its 0.0 if unknown
            if self._gain is not None:
                readout_mode.gain = self._gain
            readout_mode.width = self["ccd_width"] // b
            readout_mode.height = self["ccd_height"] // b
            readout_mode.pixel_width = self._pixel_width * b
            readout_mode.pixel_height = self._pixel_height * b
            self._readout_modes[b] = readout_mode

        self._supports = {
            CameraFeature.TEMPERATURE_CONTROL: self._alpaca.CanSetCCDTemperature,
            CameraFeature.PROGRAMMABLE_GAIN: False,
            CameraFeature.PROGRAMMABLE_OVERSCAN: False,
            CameraFeature.PROGRAMMABLE_FAN: False,
            CameraFeature.PROGRAMMABLE_LEDS: False,
            CameraFeature.PROGRAMMABLE_BIAS_LEVEL: False,
        }

        description = self._alpaca.Description
        self["camera_model"] = f"Alpaca: {description}"
        self["ccd_model"] = f"Alpaca: {description}"

    def __stop__(self):
        CameraBase.__stop__(self)
        self.close()

    def open(self):
        """
        Connects to the Alpaca server.
        """
        self.log.info(
            f"Connecting to Alpaca camera {self['device_number']} at {self['address']}"
        )
        self._alpaca = Camera(
            self["address"], self["device_number"], protocol=self["protocol"]
        )
        self._alpaca.Connected = True

    def close(self):
        try:
            self._alpaca.Connected = False
        except Exception as e:
            self.log.warning(f"Error disconnecting from Alpaca camera: {e}")

    def _expose(self, request):
        if request["shutter"] == Shutter.OPEN:
            light = True
        elif request["shutter"] == Shutter.CLOSE:
            light = False
        else:
            raise ChimeraException("Alpaca cameras do not support Shutter.LEAVE_AS_IS.")

        if self._exposure_max is not None and request["exptime"] > self._exposure_max:
            raise InvalidExposureTime(
                f"Exposure time greater than the maximum: {self._exposure_max:3.2f}"
            )

        if request["exptime"] < self._exposure_min:
            self.log.warning(
                f"Exposure time less than the minimum {self._exposure_min}, "
                "changing to the minimum."
            )
            request["exptime"] = self._exposure_min

        mode, binning, top, left, width, height = self._get_readout_mode_info(
            request["binning"], request["window"]
        )

        binning_factor = self._binning_factors[binning]
        self._alpaca.BinX = binning_factor
        self._alpaca.BinY = binning_factor

        # subframe (in binned pixels)
        self._alpaca.StartX = left
        self._alpaca.StartY = top
        self._alpaca.NumX = width
        self._alpaca.NumY = height

        self.expose_begin(request)

        self._last_frame_start = dt.datetime.now(dt.UTC)
        self._alpaca.StartExposure(request["exptime"], light)
        deadline = time.monotonic() + request["exptime"] + self["readout_timeout"]

        status = CameraStatus.OK

        while not self._alpaca.ImageReady:
            if self._alpaca.CameraState == CameraStates.cameraError:
                self.expose_complete(request, CameraStatus.ERROR)
                raise ChimeraException("Camera error during exposure.")

            # [ABORT POINT]
            if self.abort.is_set():
                status = CameraStatus.ABORTED
                self._stop_exposure()
                break

            if time.monotonic() > deadline:
                self._stop_exposure()
                self.expose_complete(request, CameraStatus.ERROR)
                raise ChimeraException(
                    f"Camera image not ready {self['readout_timeout']} s after "
                    f"the end of a {request['exptime']} s exposure."
                )

            time.sleep(self["poll_interval"])

        self.expose_complete(request, status)

    def _stop_exposure(self):
        try:
            if self._alpaca.CanStopExposure:
                self._alpaca.StopExposure()
            elif self._alpaca.CanAbortExposure:
                self._alpaca.AbortExposure()
        except Exception as e:
            self.log.warning(f"Error stopping exposure: {e}")

    def _readout(self, request):
        self.readout_begin(request)

        # [ABORT POINT]
        if self.abort.is_set():
            self.readout_complete(None, CameraStatus.ABORTED)
            return None

        try:
            deadline = time.monotonic() + self["readout_timeout"]
            while not self._alpaca.ImageReady:
                if time.monotonic() > deadline:
                    raise ChimeraException(
                        f"Camera image not ready after {self['readout_timeout']} s."
                    )
                time.sleep(self["poll_interval"])

            # Alpaca image arrays are column-major [x][y]; transpose to [y][x]
            pix = np.ascontiguousarray(self._download_image().transpose())
        except Exception:
            self.readout_complete(None, CameraStatus.ERROR)
            raise

        mode, binning, top, left, width, height = self._get_readout_mode_info(
            request["binning"], request["window"]
        )

        if self._gain is not None:
            request.headers.append(
                ("GAIN", float(self._gain), "Electronic gain in photoelectrons per ADU")
            )

        image = self._save_image(
            request,
            pix,
            {
                "frame_start_time": self._get_frame_start_time(),
                "frame_temperature": self._get_frame_temperature(),
                "binning_factor": self._binning_factors[binning],
            },
        )

        self.readout_complete(image.url(), CameraStatus.OK)
        return image

    def _download_image(self):
        """
        Fetches ImageArray in the dtype the server sends, as ImageBytes when it
        offers them.

        Not through alpyca: its download has no timeout, holds a lock that
        stalls every Alpaca device in the process, and builds nested lists.
        """
        url = (
            f"{self['protocol']}://{self['address']}/api/v1/camera/"
            f"{self['device_number']}/imagearray"
        )
        try:
            response = requests.get(
                url,
                headers={"Accept": "application/imagebytes"},
                timeout=self["readout_timeout"],
            )
        except requests.RequestException as e:
            raise ChimeraException(f"Image download from {url} failed: {e}") from e

        if not response.ok:
            raise ChimeraException(
                f"Image download from {url} failed: HTTP {response.status_code} "
                f"{response.text[:200]}"
            )

        content_type = response.headers.get("Content-Type", "")
        if content_type.startswith("application/imagebytes"):
            return self._decode_image_bytes(response.content)

        reply = response.json()
        if reply.get("ErrorNumber"):
            raise ChimeraException(
                f"Alpaca error {reply['ErrorNumber']:#x}: {reply.get('ErrorMessage')}"
            )
        return np.asarray(
            reply["Value"], dtype=JSON_DTYPES.get(reply.get("Type"), np.int32)
        )

    @staticmethod
    def _decode_image_bytes(content):
        # header: 11 little-endian int32 (Alpaca ImageBytes metadata version 1)
        header = [int(v) for v in np.frombuffer(content, dtype="<i4", count=11)]
        _, error, _, _, data_start, _, element_type, rank, *dims = header
        if error:
            message = content[data_start:].decode(errors="replace")
            raise ChimeraException(f"Alpaca error {error:#x}: {message}")

        if element_type not in IMAGEBYTES_DTYPES:
            raise ChimeraException(f"Unknown ImageBytes element type {element_type}.")

        shape = tuple(dims[:rank])
        return np.frombuffer(
            content,
            dtype=IMAGEBYTES_DTYPES[element_type],
            count=int(np.prod(shape)),
            offset=data_start,
        ).reshape(shape)

    def _get_frame_start_time(self):
        try:
            return dt.datetime.fromisoformat(self._alpaca.LastExposureStartTime)
        except (NotImplementedException, TypeError, ValueError):
            return self._last_frame_start

    def _get_frame_temperature(self):
        try:
            return self._alpaca.CCDTemperature
        except NotImplementedException:
            return None

    @lock
    def start_fan(self, rate=None):
        return False

    @lock
    def stop_fan(self):
        return False

    def is_fanning(self):
        return False

    def get_binnings(self):
        return self._binnings

    def get_adcs(self):
        return self._adcs

    def get_physical_size(self):
        return self["ccd_width"], self["ccd_height"]

    def get_pixel_size(self):
        return self._pixel_width, self._pixel_height

    def get_overscan_size(self):
        return 0, 0

    def get_readout_modes(self):
        return self._readout_modes

    def supports(self, feature=None):
        return self._supports.get(feature, False)

    @lock
    def start_cooling(self, temp_c):
        if not self.supports(CameraFeature.TEMPERATURE_CONTROL):
            return False
        self._alpaca.CoolerOn = True
        self._alpaca.SetCCDTemperature = temp_c
        return True

    @lock
    def stop_cooling(self):
        if not self.supports(CameraFeature.TEMPERATURE_CONTROL):
            return False
        self._alpaca.CoolerOn = False
        return True

    def is_cooling(self):
        try:
            return self._alpaca.CoolerOn
        except NotImplementedException:
            return False

    @lock
    def get_temperature(self):
        try:
            return self._alpaca.CCDTemperature
        except NotImplementedException as e:
            raise ChimeraException("Camera does not report temperature.") from e

    @lock
    def get_set_point(self):
        if not self.supports(CameraFeature.TEMPERATURE_CONTROL):
            raise ChimeraException("Camera does not support temperature control.")
        return self._alpaca.SetCCDTemperature


class InvalidExposureTime(ChimeraException):
    pass
