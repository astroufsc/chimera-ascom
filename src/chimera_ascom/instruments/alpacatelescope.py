# SPDX-FileCopyrightText: 2015-present William Schoenell <wschoenell@gmail.com>
# SPDX-License-Identifier: GPL-2.0-or-later

import threading
import time

from alpaca.exceptions import NotImplementedException
from alpaca.telescope import EquatorialCoordinateType, PierSide, Telescope
from chimera.core.exceptions import ChimeraException
from chimera.core.lock import lock
from chimera.instruments.telescope import TelescopeBase
from chimera.interfaces.telescope import (
    TelescopePier,
    TelescopePierSide,
    TelescopeStatus,
)
from chimera.util.position import Epoch, Position


class AlpacaTelescope(TelescopeBase, TelescopePier):
    """
    Chimera instrument for telescope mounts exposed through the ASCOM Alpaca
    HTTP/REST protocol (https://www.ascom-alpaca.org).
    """

    __config__ = {
        "host": "localhost",  # Alpaca server hostname or IP address
        "port": 11111,  # Alpaca server port
        "device_number": 0,  # Alpaca device number on the server
        "protocol": "http",  # http or https
        "poll_interval": 0.1,  # s, device status polling interval
    }

    def __init__(self):
        TelescopeBase.__init__(self)

        self._alpaca = None
        self._abort = threading.Event()

    def __start__(self):
        self.open()
        self["model"] = f"Alpaca: {self._alpaca.Description}"

    def __stop__(self):
        self.close()

    def open(self):
        """
        Connects to the Alpaca server.
        """
        address = f"{self['host']}:{self['port']}"
        self.log.info(
            f"Connecting to Alpaca telescope {self['device_number']} at {address}"
        )
        self._alpaca = Telescope(
            address, self["device_number"], protocol=self["protocol"]
        )
        self._alpaca.Connected = True

    def close(self):
        try:
            self._alpaca.Connected = False
        except Exception as e:
            self.log.warning(f"Error disconnecting from Alpaca telescope: {e}")

    def _to_device_epoch(self, ra, dec):
        """
        Converts J2000 (ra, dec) to the coordinate system used by the mount.

        :param ra: J2000 right ascension (hours).
        :param dec: J2000 declination (degrees).
        """
        try:
            equatorial_system = self._alpaca.EquatorialSystem
        except NotImplementedException:
            equatorial_system = EquatorialCoordinateType.equJ2000

        if equatorial_system == EquatorialCoordinateType.equTopocentric:
            position = Position.from_ra_dec(ra, dec, epoch=Epoch.J2000).to_epoch(
                Epoch.NOW
            )
            return float(position.ra.to_h()), float(position.dec.to_d())

        return ra, dec

    def _from_device_epoch(self, ra, dec):
        """
        Converts mount (ra, dec) to J2000.

        :param ra: right ascension (hours) in the mount coordinate system.
        :param dec: declination (degrees) in the mount coordinate system.
        """
        try:
            equatorial_system = self._alpaca.EquatorialSystem
        except NotImplementedException:
            equatorial_system = EquatorialCoordinateType.equJ2000

        if equatorial_system == EquatorialCoordinateType.equTopocentric:
            position = Position.from_ra_dec(ra, dec, epoch=Epoch.NOW).to_epoch(
                Epoch.J2000
            )
            return float(position.ra.to_h()), float(position.dec.to_d())

        return ra, dec

    def _wait_slew(self):
        status = TelescopeStatus.OK

        while self._alpaca.Slewing:
            # [ABORT POINT]
            if self._abort.is_set():
                status = TelescopeStatus.ABORTED
                break

            time.sleep(self["poll_interval"])

        return status

    @lock
    def slew_to_ra_dec(self, ra: float, dec: float, epoch: float = 2000) -> None:
        if epoch != 2000:
            raise NotImplementedError(f"Only J2000 epoch is supported. Epoch: {epoch}")

        if self.is_slewing():
            raise ChimeraException("Cannot slew: telescope is already slewing.")

        if self._alpaca.AtPark:
            raise ChimeraException("Cannot slew: telescope is parked.")

        self._validate_ra_dec(ra, dec)

        if not self._alpaca.CanSlewAsync:
            raise ChimeraException("Cannot slew: telescope does not slew.")

        # mounts require tracking to be enabled for equatorial slews
        if not self._alpaca.Tracking:
            self.start_tracking()

        self._abort.clear()

        self.slew_begin(ra, dec, epoch)

        device_ra, device_dec = self._to_device_epoch(ra, dec)
        self.log.info(f"Slewing telescope to ra {ra:.4f} h, dec {dec:.4f} deg")
        self._alpaca.SlewToCoordinatesAsync(device_ra, device_dec)

        status = self._wait_slew()

        self.slew_complete(self.get_ra(), self.get_dec(), status)

    @lock
    def slew_to_alt_az(self, alt: float, az: float) -> None:
        if self.is_slewing():
            raise ChimeraException("Cannot slew: telescope is already slewing.")

        if self._alpaca.AtPark:
            raise ChimeraException("Cannot slew: telescope is parked.")

        self._validate_alt_az(alt, az)

        if not self._alpaca.CanSlewAltAzAsync:
            raise ChimeraException(
                "Cannot slew: telescope does not support alt/az slews."
            )

        # alt/az slews are not allowed while tracking
        if self._alpaca.Tracking and self._alpaca.CanSetTracking:
            self._alpaca.Tracking = False

        self._abort.clear()

        self.slew_begin(*self.get_position_ra_dec(), 2000.0)

        self.log.info(f"Slewing telescope to alt {alt:.4f} deg, az {az:.4f} deg")
        self._alpaca.SlewToAltAzAsync(az, alt)

        status = self._wait_slew()

        self.slew_complete(self.get_ra(), self.get_dec(), status)

    def abort_slew(self):
        if not self.is_slewing():
            return

        self._abort.set()
        self._alpaca.AbortSlew()

        while self.is_slewing():
            time.sleep(self["poll_interval"])

    def is_slewing(self):
        return self._alpaca.Slewing

    def _move_offset(self, offset_ra_as, offset_dec_as):
        """
        Slews to the current position plus the given offsets.

        :param offset_ra_as: right ascension offset (arcseconds).
        :param offset_dec_as: declination offset (arcseconds).
        """
        ra, dec = self.get_position_ra_dec()
        ra += offset_ra_as / (15.0 * 3600.0)  # arcseconds to hours
        dec += offset_dec_as / 3600.0  # arcseconds to degrees

        self.slew_to_ra_dec(ra, dec)

    @lock
    def move_east(self, offset, rate=None):
        self._move_offset(offset, 0)

    @lock
    def move_west(self, offset, rate=None):
        self._move_offset(-offset, 0)

    @lock
    def move_north(self, offset, rate=None):
        self._move_offset(0, offset)

    @lock
    def move_south(self, offset, rate=None):
        self._move_offset(0, -offset)

    @lock
    def get_ra(self):
        return self.get_position_ra_dec()[0]

    @lock
    def get_dec(self):
        return self.get_position_ra_dec()[1]

    @lock
    def get_az(self):
        return self._alpaca.Azimuth

    @lock
    def get_alt(self):
        return self._alpaca.Altitude

    @lock
    def get_position_ra_dec(self):
        return self._from_device_epoch(
            self._alpaca.RightAscension, self._alpaca.Declination
        )

    @lock
    def get_position_alt_az(self):
        return self._alpaca.Altitude, self._alpaca.Azimuth

    @lock
    def get_target_ra_dec(self):
        try:
            return self._from_device_epoch(
                self._alpaca.TargetRightAscension, self._alpaca.TargetDeclination
            )
        except Exception:
            # target not set yet
            return self.get_position_ra_dec()

    @lock
    def get_target_alt_az(self):
        return self.get_position_alt_az()

    @lock
    def sync_ra_dec(self, ra: float, dec: float, epoch: float = 2000) -> None:
        if epoch != 2000:
            raise NotImplementedError(f"Only J2000 epoch is supported. Epoch: {epoch}")

        if not self._alpaca.CanSync:
            raise ChimeraException("Telescope does not support sync.")

        device_ra, device_dec = self._to_device_epoch(ra, dec)
        self._alpaca.SyncToCoordinates(device_ra, device_dec)

        self.sync_complete(ra, dec)

    @lock
    def park(self):
        if self.is_parked():
            return

        if not self._alpaca.CanPark:
            raise ChimeraException("Telescope does not support park.")

        self.log.info("Parking telescope.")

        if self._alpaca.CanSetTracking and self._alpaca.Tracking:
            self.stop_tracking()

        self._alpaca.Park()

        t0 = time.time()
        while not self._alpaca.AtPark:
            if time.time() - t0 > self["max_slew_time"]:
                raise ChimeraException(
                    f"Telescope did not park after {self['max_slew_time']} seconds."
                )
            time.sleep(self["poll_interval"])

        self.park_complete()

    @lock
    def unpark(self):
        if not self.is_parked():
            return

        if not self._alpaca.CanUnpark:
            raise ChimeraException("Telescope does not support unpark.")

        self.log.info("Unparking telescope.")
        self._alpaca.Unpark()

        if self._alpaca.CanSetTracking:
            self.start_tracking()

        self.unpark_complete()

    def is_parked(self):
        return self._alpaca.AtPark

    @lock
    def start_tracking(self):
        if not self._alpaca.CanSetTracking:
            raise ChimeraException("Telescope does not support tracking control.")

        self._alpaca.Tracking = True
        self.tracking_started()

    @lock
    def stop_tracking(self):
        if not self._alpaca.CanSetTracking:
            raise ChimeraException("Telescope does not support tracking control.")

        self._alpaca.Tracking = False
        self.tracking_stopped(TelescopeStatus.ABORTED)

    def is_tracking(self):
        return self._alpaca.Tracking

    def get_pier_side(self):
        try:
            side_of_pier = self._alpaca.SideOfPier
        except NotImplementedException:
            return TelescopePierSide.UNKNOWN

        if side_of_pier == PierSide.pierEast:
            return TelescopePierSide.EAST
        elif side_of_pier == PierSide.pierWest:
            return TelescopePierSide.WEST

        return TelescopePierSide.UNKNOWN

    def set_pier_side(self, side):
        if not self._alpaca.CanSetPierSide:
            raise ChimeraException("Telescope does not support setting pier side.")

        if side == TelescopePierSide.EAST:
            self._alpaca.SideOfPier = PierSide.pierEast
        elif side == TelescopePierSide.WEST:
            self._alpaca.SideOfPier = PierSide.pierWest
        else:
            raise ChimeraException(f"Invalid pier side {side}.")

    def get_metadata(self, request):
        md = super().get_metadata(request)
        md.append(("PIERSIDE", str(self.get_pier_side().value), "Side-of-pier"))
        return md
