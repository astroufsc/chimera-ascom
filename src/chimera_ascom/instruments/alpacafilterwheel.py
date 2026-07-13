# SPDX-FileCopyrightText: 2015-present William Schoenell <wschoenell@gmail.com>
# SPDX-License-Identifier: GPL-2.0-or-later

import time

from alpaca.filterwheel import FilterWheel
from chimera.core.exceptions import ChimeraException
from chimera.core.lock import lock
from chimera.instruments.filterwheel import FilterWheelBase
from chimera.interfaces.filterwheel import InvalidFilterPositionException


class AlpacaFilterWheel(FilterWheelBase):
    """
    Chimera instrument for filter wheels exposed through the ASCOM Alpaca
    HTTP/REST protocol (https://www.ascom-alpaca.org).
    """

    __config__ = {
        "host": "localhost",  # Alpaca server hostname or IP address
        "port": 11111,  # Alpaca server port
        "device_number": 0,  # Alpaca device number on the server
        "protocol": "http",  # http or https
        "change_timeout": 60,  # s, maximum time to wait for a filter change
        "poll_interval": 0.1,  # s, device status polling interval
    }

    def __init__(self):
        FilterWheelBase.__init__(self)

        self._alpaca = None

    def __start__(self):
        self.open()

    def __stop__(self):
        self.close()

    def open(self):
        """
        Connects to the Alpaca server.
        """
        address = f"{self['host']}:{self['port']}"
        self.log.info(
            f"Connecting to Alpaca filter wheel {self['device_number']} at {address}"
        )
        self._alpaca = FilterWheel(
            address, self["device_number"], protocol=self["protocol"]
        )
        self._alpaca.Connected = True

        self["filter_wheel_model"] = f"Alpaca: {self._alpaca.Description}"

        # help the user to map the `filters` configuration to the wheel slots
        self.log.info(f"Filter names reported by the device: {self._alpaca.Names}")

    def close(self):
        try:
            self._alpaca.Connected = False
        except Exception as e:
            self.log.warning(f"Error disconnecting from Alpaca filter wheel: {e}")

    def get_filter(self):
        return self._get_filter_name(self._get_wheel_position())

    @lock
    def set_filter(self, filter):
        filter_name = str(filter)

        if filter_name not in self.get_filters():
            raise InvalidFilterPositionException(f"Invalid filter {filter}.")

        old_filter = self.get_filter()
        position = self._get_filter_position(filter_name)

        self._alpaca.Position = position
        self._wait_wheel(position)

        self.filter_change(filter_name, old_filter)
        return True

    def _get_wheel_position(self):
        # Alpaca filter wheels report position -1 while moving
        return self._wait_wheel()

    def _wait_wheel(self, target=None):
        t0 = time.time()
        while time.time() - t0 < self["change_timeout"]:
            position = self._alpaca.Position
            if position != -1 and (target is None or position == target):
                return position
            time.sleep(self["poll_interval"])

        raise ChimeraException(
            f"Filter wheel still moving after {self['change_timeout']} seconds."
        )
