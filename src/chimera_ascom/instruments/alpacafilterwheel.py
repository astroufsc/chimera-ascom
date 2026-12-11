# SPDX-FileCopyrightText: 2015-present William Schoenell <wschoenell@gmail.com>
# SPDX-License-Identifier: GPL-2.0-or-later

import time

from alpaca.filterwheel import FilterWheel
from chimera.core.exceptions import ChimeraException
from chimera.instruments.filterwheel import FilterWheelBase


class AlpacaFilterWheel(FilterWheelBase):
    """
    Chimera instrument for filter wheels exposed through the ASCOM Alpaca
    HTTP/REST protocol (https://www.ascom-alpaca.org).
    """

    __config__ = {
        # one key: chimera pops instrument-level host:/port: as a remote-manager address
        "address": "localhost:11111",
        "device_number": 0,  # Alpaca device number on the server
        "protocol": "http",  # http or https
        "change_timeout": 60,  # s, maximum time to wait for a filter change
        "poll_interval": 0.1,  # s, device status polling interval
    }

    def __init__(self):
        FilterWheelBase.__init__(self)

        self._alpaca = None

    def __start__(self):
        filters = self["filters"]
        # a string here would be split into single characters, one per slot
        if filters is not None and not isinstance(filters, list | tuple):
            raise ChimeraException(
                f"'filters' must be a list in slot order, e.g. [R, G, B]; "
                f"got {filters!r}."
            )

        FilterWheelBase.__start__(self)  # validates focus_offsets

        self.open()

        slots = len(self._alpaca.Names)
        if len(self.get_filters()) > slots:
            self.close()
            raise ChimeraException(
                f"'filters' lists {len(self.get_filters())} filters but the wheel "
                f"has {slots} slots."
            )

    def __stop__(self):
        self.close()

    def open(self):
        """
        Connects to the Alpaca server.
        """
        self.log.info(
            f"Connecting to Alpaca filter wheel {self['device_number']} at {self['address']}"
        )
        self._alpaca = FilterWheel(
            self["address"], self["device_number"], protocol=self["protocol"]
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
        position = self._get_wheel_position()
        # a slot left out of `filters` has no name
        if position >= len(self.get_filters()):
            return None
        return self._get_filter_name(position)

    def _set_filter(self, filter_name):
        position = self._get_filter_position(filter_name)

        self._alpaca.Position = position
        self._wait_wheel(position)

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
