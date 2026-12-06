"""Imports the kit's scripts, which live in build_support/ and are not a package."""

import importlib.util
import sys
from pathlib import Path

import pytest

KIT = Path(__file__).resolve().parents[1] / "build_support"


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, KIT / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="session")
def bbt():
    return _load("bbt")


@pytest.fixture(scope="session")
def metadata_provider():
    return _load("pyside_binding_metadata")


@pytest.fixture(scope="session")
def generate():
    return _load("pyside_binding_generate")
