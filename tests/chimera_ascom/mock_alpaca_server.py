# SPDX-FileCopyrightText: 2015-present William Schoenell <wschoenell@gmail.com>
# SPDX-License-Identifier: GPL-2.0-or-later

"""Minimal mock ASCOM Alpaca server used by the driver tests."""

import json
import struct
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import numpy as np

# Alpaca error numbers
NOT_IMPLEMENTED = 0x400
INVALID_VALUE = 0x401


class State:
    def __init__(self):
        self.lock = threading.Lock()
        # every request as (method, devtype, member), in arrival order
        self.calls = []
        # camera
        self.cam = {
            "connected": False,
            "description": "Mock Alpaca Camera",
            "exposuremin": 0.001,
            "exposuremax": 3600.0,
            "pixelsizex": 9.0,
            "pixelsizey": 9.0,
            "cameraxsize": 64,
            "cameraysize": 48,
            "maxbinx": 2,
            "maxbiny": 2,
            "electronsperadu": 1.5,
            "cansetccdtemperature": True,
            "canstopexposure": True,
            "canabortexposure": True,
            "ccdtemperature": -10.0,
            "cooleron": False,
            "setccdtemperature": 0.0,
            "binx": 1,
            "biny": 1,
            "startx": 0,
            "starty": 0,
            "numx": 64,
            "numy": 48,
            "camerastate": 0,
            "imageready": False,
            "lastexposurestarttime": "2026-07-12T05:00:00",
            "exposure_end": 0.0,
            "readout_time": 0.0,  # s from exposure end to ImageReady
            "imagebytes": False,  # answer Accept: application/imagebytes
            "download_delay": 0.0,  # s before the imagearray reply
        }
        # filterwheel
        self.fw = {
            "connected": False,
            "description": "Mock Alpaca FilterWheel",
            "names": ["R", "G", "B"],
            "position": 0,
            "move_end": 0.0,
            "target": 0,
        }
        # focuser
        self.foc = {
            "connected": False,
            "description": "Mock Alpaca Focuser",
            "absolute": True,
            "maxstep": 7000,
            "position": 3500,
            "tempcompavailable": False,
            "temperature": 12.5,
            "move_end": 0.0,
            "target": 3500,
            "move_time": 0.3,
        }
        # telescope
        self.tel = {
            "connected": False,
            "description": "Mock Alpaca Telescope",
            "rightascension": 10.0,
            "declination": 20.0,
            "altitude": 45.0,
            "azimuth": 180.0,
            "slewing": False,
            "tracking": False,
            "cansettracking": True,
            "canslewasync": True,
            "canslewaltazasync": True,
            "canpark": True,
            "canunpark": True,
            "cansync": True,
            "cansetpierside": False,
            "atpark": False,
            "equatorialsystem": 2,  # equJ2000
            "sideofpier": 0,
            "targetrightascension": 10.0,
            "targetdeclination": 20.0,
            "slew_end": 0.0,
            "slew_time": 0.5,
        }


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _reply(self, value=None, errnum=0, errmsg=""):
        body = json.dumps(
            {
                "Value": value,
                "ErrorNumber": errnum,
                "ErrorMessage": errmsg,
                "ClientTransactionID": 0,
                "ServerTransactionID": 0,
            }
        ).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _not_implemented(self, prop):
        self._reply(None, NOT_IMPLEMENTED, f"{prop} is not implemented in this mock")

    def _image(self, c):
        # column-major [x][y] with pixel = x * 1000 + y
        w, h = c["numx"], c["numy"]
        value = [[x * 1000 + y for y in range(h)] for x in range(w)]
        accept = self.headers.get("Accept", "")
        if c["imagebytes"] and "application/imagebytes" in accept:
            # metadata v1, no error, ImageElementType Int32 sent as UInt16
            header = struct.pack("<11i", 1, 0, 0, 0, 44, 2, 8, 2, w, h, 0)
            body = header + np.asarray(value, dtype="<u2").tobytes()
            content_type = "application/imagebytes"
        else:
            body = json.dumps(
                {
                    "Type": 2,
                    "Rank": 2,
                    "Value": value,
                    "ErrorNumber": 0,
                    "ErrorMessage": "",
                }
            ).encode()
            content_type = "application/json"
        return body, content_type

    def _route(self):
        parsed = urlparse(self.path)
        parts = parsed.path.strip("/").split("/")
        # api/v1/{devtype}/{devnum}/{member}
        if len(parts) != 5 or parts[0] != "api" or parts[1] != "v1":
            self._reply(None, 0x500, f"bad path {self.path}")
            return None, None
        return parts[2], parts[4]

    def do_GET(self):  # noqa: N802 (http.server dispatches on this name)
        devtype, member = self._route()
        if devtype is None:
            return
        now = time.time()
        with self.server.state.lock:
            self.server.state.calls.append(("GET", devtype, member))
            if devtype == "camera" and member == "imagearray":
                c = self.server.state.cam
                delay = c["download_delay"]
                body, content_type = self._image(c)
        if devtype == "camera" and member == "imagearray":
            # outside the state lock: other devices keep answering meanwhile
            time.sleep(delay)
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        with self.server.state.lock:
            if devtype == "camera":
                c = self.server.state.cam
                if member == "imageready":
                    ready_at = c["exposure_end"] + c["readout_time"]
                    return self._reply(c["imageready"] and now >= ready_at)
                if member == "camerastate":
                    return self._reply(2 if now < c["exposure_end"] else 0)
                if member in c:
                    return self._reply(c[member])
                return self._not_implemented(member)
            if devtype == "filterwheel":
                f = self.server.state.fw
                if member == "position":
                    if now < f["move_end"]:
                        return self._reply(-1)
                    f["position"] = f["target"]
                    return self._reply(f["position"])
                if member in f:
                    return self._reply(f[member])
                return self._not_implemented(member)
            if devtype == "focuser":
                f = self.server.state.foc
                if member == "ismoving":
                    moving = now < f["move_end"]
                    if not moving:
                        f["position"] = f["target"]
                    return self._reply(moving)
                if member == "position":
                    if now >= f["move_end"]:
                        f["position"] = f["target"]
                    return self._reply(f["position"])
                if member in f:
                    return self._reply(f[member])
                return self._not_implemented(member)
            if devtype == "telescope":
                t = self.server.state.tel
                if member == "slewing":
                    return self._reply(now < t["slew_end"])
                if member in t:
                    return self._reply(t[member])
                return self._not_implemented(member)
        self._reply(None, 0x500, f"unknown device {devtype}")

    def do_PUT(self):  # noqa: N802
        devtype, member = self._route()
        if devtype is None:
            return
        length = int(self.headers.get("Content-Length", 0))
        params = {
            k.lower(): v[0]
            for k, v in parse_qs(self.rfile.read(length).decode()).items()
        }
        now = time.time()
        with self.server.state.lock:
            self.server.state.calls.append(("PUT", devtype, member))
            dev = {
                "camera": self.server.state.cam,
                "filterwheel": self.server.state.fw,
                "focuser": self.server.state.foc,
                "telescope": self.server.state.tel,
            }[devtype]
            if member == "connected":
                dev["connected"] = params["connected"].lower() == "true"
                return self._reply()
            if devtype == "camera":
                c = self.server.state.cam
                if member == "startexposure":
                    c["exposure_end"] = now + float(params["duration"])
                    c["imageready"] = True  # ready once exposure_end passes
                    c["lastexposurestarttime"] = "2026-07-12T05:00:00"
                    return self._reply()
                if member in ("stopexposure", "abortexposure"):
                    c["exposure_end"] = 0.0
                    c["readout_time"] = 0.0
                    return self._reply()
                if member in ("binx", "biny", "startx", "starty", "numx", "numy"):
                    c[member] = int(params[member])
                    return self._reply()
                if member == "cooleron":
                    c["cooleron"] = params["cooleron"].lower() == "true"
                    return self._reply()
                if member == "setccdtemperature":
                    c["setccdtemperature"] = float(params["setccdtemperature"])
                    return self._reply()
            if devtype == "filterwheel" and member == "position":
                f = self.server.state.fw
                position = int(params["position"])
                # a real wheel has len(names) slots
                if not 0 <= position < len(f["names"]):
                    return self._reply(
                        None, INVALID_VALUE, f"no slot {position} on this wheel"
                    )
                f["target"] = position
                f["move_end"] = now + 0.3
                return self._reply()
            if devtype == "focuser":
                if member == "move":
                    f = self.server.state.foc
                    f["target"] = int(params["position"])
                    f["move_end"] = now + f["move_time"]
                    return self._reply()
                if member == "halt":
                    self.server.state.foc["move_end"] = 0.0
                    return self._reply()
            if devtype == "telescope":
                t = self.server.state.tel
                if member == "slewtocoordinatesasync":
                    t["targetrightascension"] = float(params["rightascension"])
                    t["targetdeclination"] = float(params["declination"])
                    t["rightascension"] = t["targetrightascension"]
                    t["declination"] = t["targetdeclination"]
                    t["slew_end"] = now + t["slew_time"]
                    return self._reply()
                if member == "slewtoaltazasync":
                    t["azimuth"] = float(params["azimuth"])
                    t["altitude"] = float(params["altitude"])
                    t["slew_end"] = now + t["slew_time"]
                    return self._reply()
                if member == "abortslew":
                    t["slew_end"] = 0.0
                    return self._reply()
                if member == "tracking":
                    t["tracking"] = params["tracking"].lower() == "true"
                    return self._reply()
                if member == "synctocoordinates":
                    t["rightascension"] = float(params["rightascension"])
                    t["declination"] = float(params["declination"])
                    return self._reply()
                if member == "park":
                    t["atpark"] = True
                    t["tracking"] = False
                    return self._reply()
                if member == "unpark":
                    t["atpark"] = False
                    return self._reply()
        self._not_implemented(member)


def serve(port=0):
    """Starts a mock Alpaca server on the given port (0 = ephemeral)."""
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server.daemon_threads = True
    server.state = State()
    thread = threading.Thread(
        target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
    )
    thread.start()
    return server


def calls(server, method, devtype, member):
    """How many times the mock answered method devtype/member."""
    with server.state.lock:
        return server.state.calls.count((method, devtype, member))
