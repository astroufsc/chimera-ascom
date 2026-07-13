# SPDX-FileCopyrightText: 2015-present William Schoenell <wschoenell@gmail.com>
# SPDX-License-Identifier: GPL-2.0-or-later

"""Minimal mock ASCOM Alpaca server used by the driver tests."""

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse


class State:
    def __init__(self):
        self.lock = threading.Lock()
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
        self._reply(None, 0x400, f"{prop} is not implemented in this mock")

    def _route(self):
        parsed = urlparse(self.path)
        parts = parsed.path.strip("/").split("/")
        # api/v1/{devtype}/{devnum}/{member}
        if len(parts) != 5 or parts[0] != "api" or parts[1] != "v1":
            self._reply(None, 0x500, f"bad path {self.path}")
            return None, None
        return parts[2], parts[4]

    def do_GET(self):
        devtype, member = self._route()
        if devtype is None:
            return
        now = time.time()
        with self.server.state.lock:
            if devtype == "camera":
                c = self.server.state.cam
                if member == "imageready":
                    return self._reply(c["imageready"] and now >= c["exposure_end"])
                if member == "camerastate":
                    return self._reply(2 if now < c["exposure_end"] else 0)
                if member == "imagearray":
                    # column-major [x][y]
                    w, h = c["numx"], c["numy"]
                    value = [[x * 1000 + y for y in range(h)] for x in range(w)]
                    body = json.dumps(
                        {
                            "Type": 2,
                            "Rank": 2,
                            "Value": value,
                            "ErrorNumber": 0,
                            "ErrorMessage": "",
                        }
                    ).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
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

    def do_PUT(self):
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
                self.server.state.fw["target"] = int(params["position"])
                self.server.state.fw["move_end"] = now + 0.3
                return self._reply()
            if devtype == "focuser":
                if member == "move":
                    self.server.state.foc["target"] = int(params["position"])
                    self.server.state.foc["move_end"] = now + 0.3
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
                    t["slew_end"] = now + 0.5
                    return self._reply()
                if member == "slewtoaltazasync":
                    t["azimuth"] = float(params["azimuth"])
                    t["altitude"] = float(params["altitude"])
                    t["slew_end"] = now + 0.5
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
    server.state = State()
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server
