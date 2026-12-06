"""Unit tests of the wheel metadata provider and the shiboken log parser."""

import pytest


@pytest.mark.parametrize("version, pin, expected", [
    ("6.12.0", "minor", ">=6.12.0,<6.13"),
    ("6.9.3", "minor", ">=6.9.3,<6.10"),
    ("6.12.1", "patch", "==6.12.1"),
])
def test_requirement_range(metadata_provider, version, pin, expected):
    assert metadata_provider.requirement_range(version, pin) == expected


def test_requirements_list_pyside_dists_shiboken_and_extras(metadata_provider):
    config = {"package": {"pin": "patch", "pyside": ["PySide6-Essentials", "PySide6-Addons"],
                          "requires": ["numpy>=2"]}}
    assert metadata_provider.requirements(config, "6.12.1") == [
        "PySide6-Essentials==6.12.1", "PySide6-Addons==6.12.1", "shiboken6==6.12.1", "numpy>=2"]


@pytest.fixture
def binding_dir(tmp_path, monkeypatch):
    (tmp_path / "bindings.toml").write_text(
        '[package]\nname = "x"\nversion = "0.7"\npin = "minor"\n'
        '[qt]\nversions = ["6.12.0", "6.11.0"]\n')
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("BBT_PYSIDE_VERSION", raising=False)
    return tmp_path


def test_build_requires_follow_the_requested_version(metadata_provider, binding_dir, monkeypatch):
    assert metadata_provider.get_requires_for_dynamic_metadata({}) == [
        "PySide6-Essentials>=6.11.0", "shiboken6>=6.11.0", "shiboken6-generator>=6.11.0"]
    monkeypatch.setenv("BBT_PYSIDE_VERSION", "6.12.0")
    assert metadata_provider.get_requires_for_dynamic_metadata({}) == [
        "PySide6-Essentials==6.12.0", "shiboken6==6.12.0", "shiboken6-generator==6.12.0"]


def test_an_sdist_pins_its_own_version(metadata_provider, binding_dir, monkeypatch):
    (binding_dir / "PKG-INFO").write_text("Metadata-Version: 2.2\nName: x\nVersion: 0.7.6.11.0\n")
    assert metadata_provider.get_requires_for_dynamic_metadata({})[0] == "PySide6-Essentials==6.11.0"
    monkeypatch.setenv("BBT_PYSIDE_VERSION", "6.12.0")
    with pytest.raises(ValueError, match="sdist is for PySide6 6.11.0"):
        metadata_provider.get_requires_for_dynamic_metadata({})


def test_bad_pin_is_refused(metadata_provider, binding_dir):
    (binding_dir / "bindings.toml").write_text('[package]\nversion = "0.7"\npin = "major"\n')
    with pytest.raises(ValueError, match="package.pin"):
        metadata_provider.get_requires_for_dynamic_metadata({})


LOG = """\
\x1b[33mqt.shiboken: (demo) CLANG v20/0.64 targeting "x86_64-unknown-linux-gnu"/gnu, 64bit.\x1b[0m
qt.shiboken: (demo) /build/deps/include/demo.h:12:5: Base class 'X' of class 'Y' not found
qt.shiboken: (demo) /build/deps/include/demo.h:40:1: Base class 'X' of class 'Y' not found
Done, (demo) 2985ms, 1 warnings (36 known issues)
"""


def test_warnings_drop_paths_line_numbers_and_colours(generate):
    warnings, summary, clang = generate._warnings(LOG, ["/build/deps/include"])
    assert warnings == ["demo.h: Base class 'X' of class 'Y' not found"]
    assert summary == "1 warnings (36 known issues)"
    assert clang == "v20/0.64"
