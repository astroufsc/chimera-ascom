# chimera-ascom

Chimera plugin for [ASCOM Alpaca](https://www.ascom-alpaca.org) devices.

This is a plugin for the [Chimera observatory control system](https://github.com/astroufsc/chimera).
It communicates with any Alpaca-compatible device over HTTP/REST using the
official [alpyca](https://pypi.org/project/alpyca/) client library, so it runs
on Linux, macOS and Windows.

Four instrument types are provided:

| Chimera type        | Alpaca device type | Module                |
| ------------------- | ------------------ | --------------------- |
| `AlpacaCamera`      | `camera`           | `alpacacamera.py`     |
| `AlpacaFilterWheel` | `filterwheel`      | `alpacafilterwheel.py`|
| `AlpacaFocuser`     | `focuser`          | `alpacafocuser.py`    |
| `AlpacaTelescope`   | `telescope`        | `alpacatelescope.py`  |

Legacy Windows-only ASCOM COM drivers (`ASCOMCamera`, `ASCOMFilterWheel`,
`ASCOMFocuser`, `ASCOMTelescope`) were removed in version 0.2.0 — they were
written for Python 2 and the old chimera API. If you need to control a
COM-only ASCOM driver, run [ASCOM Remote](https://github.com/ASCOMInitiative/ASCOMRemote)
on the Windows machine hosting the driver and point this plugin at it. The old
COM drivers are still available in the git history (tag/commit `c0192c5` and
earlier). Not ported: the COM telescope's cover and fan control (Alpaca puts
covers in a separate CoverCalibrator device, which this plugin does not drive)
and the camera's `ignore_abort`.

## Installation

```bash
pip install -U git+https://github.com/astroufsc/chimera-ascom.git
```

## Configuration

All instruments share the same connection options:

| Option          | Default           | Description                        |
| --------------- | ----------------- | ---------------------------------- |
| `address`       | `localhost:11111` | Alpaca server `host:port`          |
| `device_number` | `0`               | Alpaca device number on the server |
| `protocol`      | `http`            | `http` or `https`                  |
| `poll_interval` | `0.1`             | Device status polling interval (s) |

(`address` is a single key on purpose: chimera's system config reserves
`host:` and `port:` in instrument blocks for the location of a remote
chimera instance and pops them before the driver sees its config, so
separate keys would silently fall back to the defaults.)

Instrument-specific options:

* `AlpacaCamera`: `max_binning` (default `4`) — largest square binning mode to
  expose to chimera (further limited by the device's `MaxBinX`/`MaxBinY`).
  `readout_timeout` (default `60` s) — how long past the end of the exposure
  to wait for `ImageReady` before stopping the exposure and failing, and the
  network timeout of the image download. Frames are written in the pixel type
  the server sends (16-bit for ImageBytes `UInt16`, 32-bit for JSON `Int32`).
* `AlpacaFilterWheel`: `filters` — a YAML list of filter names in wheel slot
  order, slot 0 first (the names reported by the device are logged on start-up
  to help filling this in). A string, a mapping or more names than the wheel
  has slots fails start-up. `focuser` and `focus_offsets` (e.g.
  `{B: 100, U: -40}`, in focuser units) move the focuser on each filter change.
  `change_timeout` (default `60` s) — maximum time to wait for a filter change.
* `AlpacaFocuser`: `move_timeout` (default `60` s) — maximum time to wait for a
  move before halting it. Only absolute focusers are supported.
* `AlpacaTelescope`: `max_slew_time` (default `90` s) — a slew still running
  after this is aborted and fails; also the park and `abort_slew` timeouts.
  Mounts that report topocentric coordinates are converted to and from J2000;
  any other `EquatorialSystem` is taken as J2000.

alpyca sends one request at a time per process, with a 5 s timeout, so a slow
server delays every Alpaca device in that chimera instance. The camera image
download bypasses this.

### Configuration example

Add the following to your `chimera.config` file, e.g. for the
[Alpaca Omni Simulators](https://github.com/ASCOMInitiative/ASCOM.Alpaca.Simulators)
running on `localhost:32323`:

```yaml
telescope:
  - name: alpaca_sim
    type: AlpacaTelescope
    address: localhost:32323

camera:
  - name: alpaca_sim
    type: AlpacaCamera
    address: localhost:32323

focuser:
  - name: alpaca_sim
    type: AlpacaFocuser
    address: localhost:32323

filterwheel:
  - name: alpaca_sim
    type: AlpacaFilterWheel
    address: localhost:32323
    filters: [R, G, B]
    focuser: /AlpacaFocuser/alpaca_sim
    focus_offsets: {B: 100}
```

## Tested Hardware

None yet. The drivers have been tested only against the mock Alpaca server in
`tests/chimera_ascom/mock_alpaca_server.py`, not against the Omni Simulators
or real Alpaca hardware.

## Development

### Setup Development Environment

```bash
# Clone the repository
git clone https://github.com/astroufsc/chimera-ascom.git
cd chimera-ascom

# Install dependencies
uv sync

# Install pre-commit hooks
uv run pre-commit install --install-hooks
```

### Running Tests

```bash
uv run pytest
```

### Code Quality

This project uses:
- [Ruff](https://docs.astral.sh/ruff/) for linting and formatting
- [pre-commit](https://pre-commit.com/) for automated checks

```bash
# Run linter
uv run ruff check

# Run formatter
uv run ruff format

# Run all pre-commit hooks
uv run pre-commit run --all-files
```

## License

GPL-2.0-or-later

## Contact

For more information, contact us on chimera's discussion list:
https://groups.google.com/forum/#!forum/chimera-discuss

Bug reports and patches are welcome and can be sent over our GitHub page:
https://github.com/astroufsc/chimera-ascom
