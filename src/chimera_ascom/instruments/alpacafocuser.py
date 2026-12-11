# SPDX-FileCopyrightText: 2015-present William Schoenell <wschoenell@gmail.com>
# SPDX-License-Identifier: GPL-2.0-or-later

import time

from alpaca.exceptions import NotImplementedException
from alpaca.focuser import Focuser
from chimera.core.exceptions import ChimeraException
from chimera.core.lock import lock
from chimera.instruments.focuser import FocuserBase
from chimera.interfaces.focuser import (
    FocuserAxis,
    FocuserFeature,
    InvalidFocusPositionException,
)


class AlpacaFocuser(FocuserBase):
    """
    Chimera instrument for focusers exposed through the ASCOM Alpaca
    HTTP/REST protocol (https://www.ascom-alpaca.org).

    Only absolute focusers (Alpaca ``Absolute == True``) are supported.
    """

    __config__ = {
        # one key: chimera pops instrument-level host:/port: as a remote-manager address
        "address": "localhost:11111",
        "device_number": 0,  # Alpaca device number on the server
        "protocol": "http",  # http or https
        "poll_interval": 0.1,  # s, device status polling interval
    }

    def __init__(self):
        FocuserBase.__init__(self)

        self._alpaca = None
        self._supports = {}

    def __start__(self):
        self.open()

        if not self._alpaca.Absolute:
            raise ChimeraException(
                "Only absolute focusers are supported by AlpacaFocuser."
            )

        self._supports = {
            FocuserFeature.TEMPERATURE_COMPENSATION: self._alpaca.TempCompAvailable,
            FocuserFeature.POSITION_FEEDBACK: True,
            FocuserFeature.ENCODER: self._alpaca.Absolute,
            FocuserFeature.CONTROLLABLE_X: False,
            FocuserFeature.CONTROLLABLE_Y: False,
            FocuserFeature.CONTROLLABLE_Z: True,
            FocuserFeature.CONTROLLABLE_U: False,
            FocuserFeature.CONTROLLABLE_V: False,
            FocuserFeature.CONTROLLABLE_W: False,
        }

        self["focuser_model"] = f"Alpaca: {self._alpaca.Description}"
        self["model"] = self["focuser_model"]

    def __stop__(self):
        self.close()

    def open(self):
        """
        Connects to the Alpaca server.
        """
        self.log.info(
            f"Connecting to Alpaca focuser {self['device_number']} at {self['address']}"
        )
        self._alpaca = Focuser(
            self["address"], self["device_number"], protocol=self["protocol"]
        )
        self._alpaca.Connected = True

    def close(self):
        try:
            self._alpaca.Connected = False
        except Exception as e:
            self.log.warning(f"Error disconnecting from Alpaca focuser: {e}")

    @lock
    def move_in(self, n, axis=FocuserAxis.Z):
        self._check_axis(axis)

        target = self.get_position() - n

        if not self._in_range(target):
            raise InvalidFocusPositionException(
                f"{target} is outside focuser boundaries."
            )

        self._set_position(target)

    @lock
    def move_out(self, n, axis=FocuserAxis.Z):
        self._check_axis(axis)

        target = self.get_position() + n

        if not self._in_range(target):
            raise InvalidFocusPositionException(
                f"{target} is outside focuser boundaries."
            )

        self._set_position(target)

    @lock
    def move_to(self, position, axis=FocuserAxis.Z):
        self._check_axis(axis)

        if not self._in_range(position):
            raise InvalidFocusPositionException(
                f"{int(position)} is outside focuser boundaries."
            )

        self._set_position(position)

    @lock
    def get_position(self, axis=FocuserAxis.Z):
        self._check_axis(axis)

        return int(self._alpaca.Position)

    def get_range(self, axis=FocuserAxis.Z):
        self._check_axis(axis)

        return 0, int(self._alpaca.MaxStep)

    def get_temperature(self):
        try:
            return self._alpaca.Temperature
        except NotImplementedException as e:
            # FocuserBase.get_metadata skips FOCUSTEM only on NotImplementedError
            raise NotImplementedError("Focuser does not report temperature.") from e

    def _set_position(self, n):
        self.log.info(f"Changing focuser position to {n}")

        self._alpaca.Move(int(n))

        t0 = time.time()
        while self._alpaca.IsMoving:
            if time.time() - t0 > self["move_timeout"]:
                self._alpaca.Halt()
                raise InvalidFocusPositionException(
                    f"Focuser still moving after {self['move_timeout']} seconds."
                )
            time.sleep(self["poll_interval"])

    def _in_range(self, n):
        min_position, max_position = self.get_range()
        return min_position <= n <= max_position
