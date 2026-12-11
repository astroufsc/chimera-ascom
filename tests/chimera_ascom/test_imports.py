# SPDX-FileCopyrightText: 2015-present William Schoenell <wschoenell@gmail.com>
# SPDX-License-Identifier: GPL-2.0-or-later

import importlib

import pytest

# (module, class) pairs: chimera's ClassLoader imports the module named
# after the lowercased class name, so these must always match.
INSTRUMENTS = [
    ("alpacacamera", "AlpacaCamera"),
    ("alpacafilterwheel", "AlpacaFilterWheel"),
    ("alpacafocuser", "AlpacaFocuser"),
    ("alpacatelescope", "AlpacaTelescope"),
]


@pytest.mark.parametrize("module_name,class_name", INSTRUMENTS)
def test_instrument_importable(module_name, class_name):
    module = importlib.import_module(f"chimera_ascom.instruments.{module_name}")
    cls = getattr(module, class_name)
    assert module_name == class_name.lower()
    assert isinstance(cls.__config__, dict)


@pytest.mark.parametrize("module_name,class_name", INSTRUMENTS)
def test_instrument_instantiable(module_name, class_name):
    module = importlib.import_module(f"chimera_ascom.instruments.{module_name}")
    cls = getattr(module, class_name)
    instance = cls()
    assert instance is not None
