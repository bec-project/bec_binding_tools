"""Wheel version and requirements of a PySide6 binding, for scikit-build-core.

pyproject.toml:

    [project]
    dynamic = ["version", "dependencies"]

    [[tool.dynamic-metadata]]
    provider = { path = "build_support", module = "pyside_binding_metadata" }

version       <package.version in bindings.toml>.<PySide6 version of the build>, e.g. 0.7.6.12.1
dependencies  the PySide6 distributions of bindings.toml and shiboken6, pinned by its policy
              (pin = "minor": >=6.12.1,<6.13; pin = "patch": ==6.12.1), then package.requires

The build needs PySide6-Essentials, shiboken6 and shiboken6-generator; this provider asks for
them, all three at the version in $BBT_PYSIDE_VERSION (bbt build sets it). Building a wheel from
an sdist pins them to the version in the sdist's name, so the wheel gets the version and
requirements the sdist promised. Without either, the newest release is used.

Part of bec_binding_tools. Standard library only.
"""

from __future__ import annotations

import os
import re
import tomllib
from collections.abc import Mapping
from importlib import metadata
from pathlib import Path
from typing import Any

BUILD_DISTRIBUTIONS = ("PySide6-Essentials", "shiboken6", "shiboken6-generator")
PINS = ("minor", "patch")
ENV = "BBT_PYSIDE_VERSION"


def _bindings(settings: Mapping[str, Any]) -> dict[str, Any]:
    path = Path(settings.get("bindings", "bindings.toml"))
    config = tomllib.loads(path.read_text(encoding="utf-8"))
    package = config.get("package", {})
    if package.get("pin", "patch") not in PINS:
        raise ValueError(f"{path}: package.pin must be one of {PINS}")
    if not re.fullmatch(r"\d+(\.\d+)*", str(package.get("version", ""))):
        raise ValueError(f"{path}: package.version must look like 0.7")
    return config


def _sdist_pyside_version(config: Mapping[str, Any]) -> str | None:
    """The PySide6 version encoded in an unpacked sdist's version, None in a checkout."""
    pkg_info = Path("PKG-INFO")
    if not pkg_info.is_file():
        return None
    prefix = f"{config['package']['version']}."
    for line in pkg_info.read_text(encoding="utf-8").splitlines():
        if line.startswith("Version:"):
            version = line.partition(":")[2].strip()
            if version.startswith(prefix):
                return version[len(prefix) :]
    return None


def _requested_version(config: Mapping[str, Any]) -> str | None:
    pinned = _sdist_pyside_version(config)
    requested = os.environ.get(ENV, "").strip() or None
    if pinned and requested and pinned != requested:
        raise ValueError(f"this sdist is for PySide6 {pinned}, but {ENV} is {requested}")
    return pinned or requested


def requirement_range(pyside_version: str, pin: str) -> str:
    """minor: >=6.12.1,<6.13 ; patch: ==6.12.1"""
    if pin == "patch":
        return f"=={pyside_version}"
    major, minor = (int(part) for part in pyside_version.split(".")[:2])
    return f">={pyside_version},<{major}.{minor + 1}"


def requirements(config: Mapping[str, Any], pyside_version: str) -> list[str]:
    package = config["package"]
    spec = requirement_range(pyside_version, package.get("pin", "patch"))
    dists = list(package.get("pyside", ["PySide6-Essentials"]))
    return [f"{dist}{spec}" for dist in [*dists, "shiboken6"]] + list(package.get("requires", []))


def get_requires_for_dynamic_metadata(settings: Mapping[str, Any]) -> list[str]:
    config = _bindings(settings)
    pinned = _requested_version(config)
    if pinned:
        return [f"{dist}=={pinned}" for dist in BUILD_DISTRIBUTIONS]
    oldest = min(config.get("qt", {}).get("versions", ["6.10"]), key=_version_key)
    return [f"{dist}>={oldest}" for dist in BUILD_DISTRIBUTIONS]


def dynamic_metadata(settings: Mapping[str, Any], project: Mapping[str, Any]) -> dict[str, Any]:
    config = _bindings(settings)
    pyside_version = metadata.version("PySide6-Essentials")
    requested = _requested_version(config)
    if requested and requested != pyside_version:
        # e.g. --no-build-isolation with another PySide6 installed
        raise ValueError(f"the build environment has PySide6-Essentials {pyside_version}, "
                         f"not the requested {requested}")
    dynamic = set(project.get("dynamic", []))
    result: dict[str, Any] = {}
    if "version" in dynamic:
        result["version"] = f"{config['package']['version']}.{pyside_version}"
    if "dependencies" in dynamic:
        result["dependencies"] = requirements(config, pyside_version)
    return result


def _version_key(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in re.findall(r"\d+", version))
