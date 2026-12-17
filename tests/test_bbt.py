"""Unit tests of bbt's pure parts: configuration, update plans, matrix, wheels, vendoring."""

import json
import subprocess
import sys
import sysconfig
import zipfile
from pathlib import Path

import pytest

CONFIG = """\
# comment kept
[package]
name = "pyside6-demo"
version = "0.7"
pin = "minor"

[qt]
# versions comment kept
versions = ["6.11.0", "6.12.0"]
tested-with = []  # trailing comment
"""

RELEASES = {"6.10.3": "2026-04-02", "6.11.0": "2026-03-23", "6.11.1": "2026-05-13",
            "6.12.0": "2026-10-08", "6.12.1": "2026-12-01", "6.13.0": "2027-03-01",
            "6.13.1": "2027-04-01"}


def test_parse_config_fills_defaults(bbt):
    config = bbt.parse_config(CONFIG)
    assert config["package"]["import"] == "pyside6_demo"
    assert config["qt"]["modules"] == ["Core", "Gui", "Widgets"]
    assert config["publish"]["target"] == "none"


@pytest.mark.parametrize("text, message", [
    ('[package]\nname = "x"\n[qt]\nversions = ["6.12.0"]', "package.version"),
    ('[package]\nname = "x"\nversion = "1"\npin = "major"\n[qt]\nversions = ["6.12.0"]', "pin"),
    ('[package]\nname = "x"\nversion = "1"\n', "qt.versions"),
])
def test_parse_config_refuses(bbt, text, message):
    with pytest.raises(bbt.BbtError, match=message):
        bbt.parse_config(text)


def test_set_toml_array_keeps_comments_and_other_keys(bbt):
    text = bbt.set_toml_array(CONFIG, "qt", "tested-with", ["6.12.1"])
    assert 'tested-with = ["6.12.1"]  # trailing comment' in text
    assert "# versions comment kept" in text and "# comment kept" in text
    assert 'versions = ["6.11.0", "6.12.0"]' in text
    assert bbt.parse_config(text)["qt"]["tested-with"] == ["6.12.1"]


def test_set_toml_array_adds_missing_key_and_table(bbt):
    text = bbt.set_toml_array(CONFIG, "qt", "modules", ["Core"])
    assert bbt.parse_config(text)["qt"]["modules"] == ["Core"]
    text = bbt.set_toml_array(CONFIG, "platforms", "linux", ["x86_64", "aarch64"])
    assert bbt.parse_config(text)["platforms"]["linux"] == ["x86_64", "aarch64"]


def test_plan_minor_pin_verifies_patches_and_builds_new_series(bbt):
    plan = bbt.plan_updates(bbt.parse_config(CONFIG), RELEASES)
    assert [(step["action"], step["version"]) for step in plan] == [
        ("verify", "6.11.1"), ("verify", "6.12.1"), ("build", "6.13.1")]
    assert plan[1]["against"] == "6.12.0"


def test_plan_skips_tested_patches_and_older_series(bbt):
    config = bbt.parse_config(bbt.set_toml_array(CONFIG, "qt", "tested-with", ["6.11.1"]))
    plan = bbt.plan_updates(config, RELEASES)
    assert "6.11.1" not in [step["version"] for step in plan]
    assert "6.10.3" not in [step["version"] for step in plan]


def test_plan_patch_pin_builds_every_patch(bbt):
    config = bbt.parse_config(CONFIG.replace('pin = "minor"', 'pin = "patch"'))
    plan = bbt.plan_updates(config, RELEASES)
    assert [(step["action"], step["version"]) for step in plan] == [
        ("build", "6.11.1"), ("build", "6.12.1"), ("build", "6.13.1")]


def test_matrix_entries_test_later_patches_of_the_series(bbt):
    config = bbt.parse_config(bbt.set_toml_array(CONFIG, "qt", "tested-with",
                                                 ["6.11.1", "6.12.1"]))
    entries = bbt.matrix_entries(config)
    assert {entry["runner"] for entry in entries} == {"ubuntu-24.04", "macos-15"}
    by_version = {entry["qt"]: entry["test-pyside"] for entry in entries}
    assert by_version == {"6.11.0": "6.11.0 6.11.1", "6.12.0": "6.12.0 6.12.1"}


def _git(repo, *args):
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


def _commit(repo, text, message):
    (repo / "bindings.toml").write_text(text)
    _git(repo, "add", "-A")
    _git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", message)


@pytest.fixture
def repo(tmp_path, monkeypatch):
    _git(tmp_path, "init", "-q", "-b", "main")
    _commit(tmp_path, CONFIG, "base")
    _git(tmp_path, "tag", "base")
    monkeypatch.chdir(tmp_path)
    return tmp_path


def test_new_entries_after_a_version_bump(bbt, repo):
    _commit(repo, CONFIG.replace('"6.12.0"]', '"6.12.0", "6.13.1"]'), "bump")
    config = bbt.load_config()
    entries = bbt.new_entries(config, bbt.matrix_entries(config), "base")
    assert {entry["qt"] for entry in entries} == {"6.13.1"}


def test_every_entry_after_a_package_version_change(bbt, repo):
    _commit(repo, CONFIG.replace('"6.12.0"]', '"6.12.0", "6.13.1"]')
            .replace('version = "0.7"', 'version = "0.8"'), "release")
    config = bbt.load_config()
    entries = bbt.new_entries(config, bbt.matrix_entries(config), "base")
    assert len(entries) == len(bbt.matrix_entries(config))


def test_every_entry_when_other_files_change(bbt, repo):
    (repo / "CMakeLists.txt").write_text("project(x)\n")
    _commit(repo, CONFIG.replace('"6.12.0"]', '"6.12.0", "6.13.1"]'), "bump and source")
    config = bbt.load_config()
    assert len(bbt.new_entries(config, bbt.matrix_entries(config), "base")) == 6


def test_every_entry_when_the_base_is_unknown(bbt, repo):
    config = bbt.load_config()
    entries = bbt.matrix_entries(config)
    assert bbt.new_entries(config, entries, "0000000000000000000000000000000000000000") == entries


def _wheel(path, version="0.7.6.12.0", tag="cp311-abi3-linux_x86_64", info=None):
    dist_info = f"pyside6_demo-{version}.dist-info"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(f"{dist_info}/METADATA", f"Metadata-Version: 2.2\nName: pyside6-demo\n"
                         f"Version: {version}\nRequires-Python: >=3.11\n"
                         "Requires-Dist: PySide6-Essentials<6.13,>=6.12.0\n")
        archive.writestr(f"{dist_info}/WHEEL", f"Wheel-Version: 1.0\nTag: {tag}\n")
        archive.writestr("pyside6_demo/", "")
        archive.writestr("pyside6_demo/__init__.py", "")
        if info is not None:
            archive.writestr("pyside6_demo/demo.binding.json", json.dumps(info))
    return path


def test_wheel_reads_metadata_and_binding_info(bbt, tmp_path):
    wheel = bbt.Wheel(_wheel(tmp_path / "a.whl", info={"pyside_version": "6.12.0"}))
    assert wheel.name == "pyside6-demo" and wheel.is_abi3
    assert wheel.requires == ["PySide6-Essentials<6.13,>=6.12.0"]
    assert wheel.pyside_version() == "6.12.0"
    assert wheel.payload() == ["pyside6_demo/__init__.py", "pyside6_demo/demo.binding.json"]


def test_wheel_without_binding_info_takes_the_version_suffix(bbt, tmp_path):
    wheel = bbt.Wheel(_wheel(tmp_path / "b.whl", version="0.6.6.11.2", tag="cp311-cp311-x"))
    assert wheel.pyside_version() == "6.11.2" and not wheel.is_abi3


def test_requirement_name_normalises(bbt):
    assert bbt.requirement_name("PySide6_Essentials==6.11.2") == "pyside6-essentials"
    assert bbt.requirement_name("shiboken6<6.13,>=6.12.0") == "shiboken6"


@pytest.mark.skipif(sys.platform != "linux", reason="ELF")
def test_read_elf_lists_the_init_function_of_an_extension(bbt):
    dynload = Path(sysconfig.get_path("platstdlib")) / "lib-dynload"
    extension = next(iter(sorted(dynload.glob("*.so"))), None)
    if extension is None:
        pytest.skip("no shared extension modules in this Python")
    native = bbt.read_elf(extension.read_bytes())
    assert f"PyInit_{extension.name.split('.')[0]}" in native.exported


@pytest.mark.skipif(not Path("/bin/ls").is_file() or sys.platform != "linux", reason="ELF")
def test_read_elf_reads_symbol_versions(bbt):
    native = bbt.read_elf(Path("/bin/ls").read_bytes())
    assert native.max_version("GLIBC_") >= (2, 2)
    assert any(library.startswith("libc.so") for library, _ in native.versions)


@pytest.mark.skipif(sys.platform != "linux", reason="ELF")
def test_read_elf_reads_rpath_and_soname(bbt, tmp_path):
    library = tmp_path / "libdemo.so.1"
    source = tmp_path / "demo.c"
    source.write_text("int demo_function(void) { return 42; }\n")
    compiler = sysconfig.get_config_var("CC") or "cc"
    try:
        subprocess.run([*compiler.split()[:1], "-shared", "-fPIC", "-o", str(library), str(source),
                        "-Wl,-soname,libdemo.so.1", "-Wl,-rpath,$ORIGIN/../lib"], check=True)
    except (OSError, subprocess.CalledProcessError):
        pytest.skip("no C compiler")
    native = bbt.read_elf(library.read_bytes())
    assert native.soname == "libdemo.so.1"
    assert native.rpaths == ["$ORIGIN/../lib"]
    assert "demo_function" in native.exported


def test_findings_markdown_verdict(bbt):
    findings = bbt.Findings(errors=["broken"], warnings=["odd"], notes=["fine"])
    text = findings.markdown("Audit")
    assert "- ERROR: broken" in text and "Audit failed: 1 errors, 1 warnings." in text
    assert "Audit passed" in bbt.Findings().markdown("Audit")


def test_aqt_modules_by_version(bbt):
    config = bbt.parse_config(
        '[package]\nname = "x"\nversion = "1"\n'
        '[qt]\nversions = ["6.11.3"]\naqt-modules = ["qtshadertools", "qtcanvaspainter>=6.12"]\n')
    assert bbt.aqt_modules(config, "6.11.3") == ["qtshadertools"]
    assert bbt.aqt_modules(config, "6.12.0") == ["qtshadertools", "qtcanvaspainter"]
    assert bbt.aqt_modules(None, "6.12.0") == []


def test_cmake_module_reads_the_package_version():
    import bec_binding_tools

    package = Path(bec_binding_tools.__file__).parent
    cmake = (package / "cmake" / "PySideBinding.cmake").read_text()
    assert '"${PYSIDE_BINDING_KIT_DIR}/__init__.py"' in cmake
    assert (package / "generate.py").is_file() and (package / "stubs.py").is_file()
    assert (package / "fixups" / "dedupe_inherited_overloads.py").is_file()


def test_wheel_python_of_a_version_specific_wheel(bbt, tmp_path):
    def wheel(tag):
        path = tmp_path / f"x-1.0.6.12.1-{tag}.whl"
        with zipfile.ZipFile(path, "w") as archive:
            archive.writestr("x-1.0.6.12.1.dist-info/WHEEL",
                             f"Wheel-Version: 1.0\nRoot-Is-Purelib: false\nTag: {tag}\n")
            archive.writestr("x-1.0.6.12.1.dist-info/METADATA",
                             "Metadata-Version: 2.1\nName: x\nVersion: 1.0.6.12.1\n")
        return bbt.Wheel(path)

    assert wheel("cp313-cp313-linux_x86_64").python == "3.13"
    assert wheel("cp311-abi3-linux_x86_64").python is None
