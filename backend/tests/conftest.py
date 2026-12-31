"""Keep ad-hoc test stubs from leaking into the next test in the same worker."""

import os
import sys
from types import ModuleType

import pytest


os.environ.setdefault("MONGO_URL", "mongodb://localhost:27017")
os.environ.setdefault("DB_NAME", "pytest_isolation")

_MODULES = ("engine", "prices", "po_client", "recon", "db", "hub", "focus", "watch", "tg_media")
_ATTRIBUTES = {
    "engine": ("process_signal", "run_virtual", "run_real", "place_any", "parse_signal", "db", "po_for"),
    "prices": ("market_price", "po_price", "current_price"),
    "po_client": ("PocketManager",),
    "recon": ("real_feed",),
    "db": ("db", "get_settings"),
    "focus": ("blocks",),
}
_MISSING = object()


@pytest.fixture(autouse=True)
def isolate_test_stubs():
    modules = {name: sys.modules.get(name, _MISSING) for name in _MODULES}
    attributes = {
        (module, attr): vars(module).get(attr, _MISSING)
        for name, module in modules.items() if isinstance(module, ModuleType)
        for attr in _ATTRIBUTES.get(name, ())
    }
    yield
    for (module, attr), value in attributes.items():
        if value is _MISSING:
            vars(module).pop(attr, None)
        else:
            setattr(module, attr, value)
    for name, module in modules.items():
        if module is _MISSING:
            sys.modules.pop(name, None)
        else:
            sys.modules[name] = module
