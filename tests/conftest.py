"""The kit's modules, imported from src/ (no install needed)."""

import importlib
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


@pytest.fixture(scope="session")
def bbt():
    return importlib.import_module("bec_binding_tools.bbt")


@pytest.fixture(scope="session")
def metadata_provider():
    return importlib.import_module("bec_binding_tools.metadata")


@pytest.fixture(scope="session")
def generate():
    return importlib.import_module("bec_binding_tools.generate")
