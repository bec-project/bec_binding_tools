#!/usr/bin/env python3
"""bbt: build, audit and test PySide6 binding wheels (bec_binding_tools).

Run it from a binding repository, the directory with bindings.toml:

    python build_support/bbt.py kit 6.12.1 [--conda | --aqt | --prefix DIR]
    python build_support/bbt.py build 6.12.1 [--kit DIR] [--manylinux] [--out dist]
    python build_support/bbt.py sdist 6.12.1 [--out dist]
    python build_support/bbt.py audit dist/*.whl [--no-import]
    python build_support/bbt.py test dist/*.whl [--python 3.11 3.14] [--pyside 6.12.1 ...]
    python build_support/bbt.py abi-check 6.12.0 6.12.1 [--wheel dist/x.whl]
    python build_support/bbt.py report [OLD.whl] NEW.whl [--baseline pypi]
    python build_support/bbt.py check-updates [--write] [--summary FILE]
    python build_support/bbt.py matrix [--changed-from REF]
    python build_support/bbt.py vendor (--check | --from KIT_CHECKOUT | --stamp)

Python 3.11 or newer, standard library only. Builds and environments use uv; Qt kits come from
~/Qt, aqtinstall or conda-forge (micromamba). ELF files are read here, Mach-O files with otool
and nm.
"""

from __future__ import annotations

import argparse
import difflib
import email.parser
import hashlib
import io
import json
import os
import platform
import re
import shlex
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import tomllib
import urllib.error
import urllib.request
import zipfile
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

KIT_FILES = (
    "PySideBinding.cmake",
    "pyside_binding_generate.py",
    "pyside_binding_stubs.py",
    "pyside_binding_metadata.py",
    "bbt.py",
)
KIT_GLOBS = ("fixups/*.py", "workflows/*.yml")
PYSIDE_DISTS = ("PySide6-Essentials", "PySide6-Addons", "shiboken6")
# Libraries a manylinux wheel may take from the system (PEP 600 policies).
SYSTEM_LIBS = {
    "libc.so.6", "libm.so.6", "libdl.so.2", "librt.so.1", "libpthread.so.0", "libutil.so.1",
    "libnsl.so.1", "libresolv.so.2", "libgcc_s.so.1", "libstdc++.so.6", "libX11.so.6",
    "libXext.so.6", "libXrender.so.1", "libICE.so.6", "libSM.so.6", "libGL.so.1",
    "libgobject-2.0.so.0", "libgthread-2.0.so.0", "libglib-2.0.so.0",
    "ld-linux-x86-64.so.2", "ld-linux-aarch64.so.1",
}
RUNNERS = {
    ("linux", "x86_64"): "ubuntu-24.04",
    ("linux", "aarch64"): "ubuntu-24.04-arm",
    ("macos", "arm64"): "macos-15",
    ("macos", "x86_64"): "macos-15-intel",
}
PYPI = os.environ.get("BBT_PYPI", "https://pypi.org")


class BbtError(Exception):
    """A failure with a message for the user, no traceback."""


def log(message: str) -> None:
    print(message, file=sys.stderr, flush=True)


def run(cmd: Sequence[Any], **kwargs: Any) -> subprocess.CompletedProcess:
    cmd = [str(part) for part in cmd]
    log("+ " + shlex.join(cmd))
    kwargs.setdefault("check", True)
    try:
        return subprocess.run(cmd, **kwargs)
    except subprocess.CalledProcessError as error:
        raise BbtError(f"{cmd[0]} failed with exit code {error.returncode}") from error
    except FileNotFoundError as error:
        raise BbtError(f"{cmd[0]} not found") from error


def version_key(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in re.findall(r"\d+", version))


def series(version: str) -> str:
    return ".".join(version.split(".")[:2])


def tool(name: str, hint: str) -> str:
    found = shutil.which(name)
    if not found:
        raise BbtError(f"{name} is needed: {hint}")
    return found


def uv() -> str:
    return tool("uv", "https://docs.astral.sh/uv/getting-started/installation/")


def cache_dir() -> Path:
    path = Path(os.environ.get("BBT_CACHE", Path.home() / ".cache" / "bbt"))
    path.mkdir(parents=True, exist_ok=True)
    return path


def host_platform() -> tuple[str, str]:
    machine = platform.machine().lower()
    arch = {"amd64": "x86_64", "arm64": "arm64", "aarch64": "aarch64"}.get(machine, machine)
    if sys.platform == "darwin":
        return "macos", "arm64" if arch in ("arm64", "aarch64") else "x86_64"
    return "linux", arch


# --- bindings.toml ---------------------------------------------------------------------------

DEFAULTS: dict[str, dict[str, Any]] = {
    "package": {"pin": "patch", "pyside": ["PySide6-Essentials"], "requires": []},
    "qt": {"versions": [], "modules": ["Core", "Gui", "Widgets"], "tested-with": [],
           "aqt-modules": []},
    "platforms": {"linux": ["x86_64"], "macos": ["arm64"]},
    "test": {"command": "python -m pytest -q tests", "requires": ["pytest"],
             "pythons": ["3.11", "3.14"], "display": "offscreen"},
    "publish": {"target": "none"},
}


def parse_config(text: str, source: str = "bindings.toml") -> dict[str, Any]:
    raw = tomllib.loads(text)
    config = {table: {**values, **raw.get(table, {})} for table, values in DEFAULTS.items()}
    package = config["package"]
    for key in ("name", "version"):
        if key not in package:
            raise BbtError(f"{source}: package.{key} is missing")
    package.setdefault("import", package["name"].replace("-", "_"))
    if package["pin"] not in ("minor", "patch"):
        raise BbtError(f"{source}: package.pin must be minor or patch")
    if not config["qt"]["versions"]:
        raise BbtError(f"{source}: qt.versions is empty")
    if config["publish"]["target"] not in ("pypi", "github-release", "none"):
        raise BbtError(f"{source}: publish.target must be pypi, github-release or none")
    return config


def load_config(root: Path | None = None) -> dict[str, Any]:
    path = (root or Path.cwd()) / "bindings.toml"
    if not path.is_file():
        raise BbtError(f"no bindings.toml in {path.parent}; run bbt from the binding repo")
    return parse_config(path.read_text(encoding="utf-8"), str(path))


def set_toml_array(text: str, table: str, key: str, values: Sequence[str]) -> str:
    """Rewrite `key = [...]` in [table] and keep everything else, comments included."""
    rendered = f"{key} = [{', '.join(json.dumps(value) for value in values)}]"
    header = re.search(rf"^\[{re.escape(table)}\][ \t]*(#.*)?$", text, re.M)
    if not header:
        return text.rstrip("\n") + f"\n\n[{table}]\n{rendered}\n"
    following = re.search(r"^\[", text[header.end():], re.M)
    end = header.end() + following.start() if following else len(text)
    section = text[header.end():end]
    pattern = re.compile(rf"^{re.escape(key)}[ \t]*=[ \t]*\[[^\]]*\]", re.M)
    if pattern.search(section):
        section = pattern.sub(lambda _: rendered, section, count=1)
    else:
        section = "\n" + rendered + section
    return text[: header.end()] + section + text[end:]


# --- PyPI ------------------------------------------------------------------------------------

def http_json(url: str) -> Any:
    for attempt in range(4):
        try:
            with urllib.request.urlopen(url, timeout=60) as response:
                return json.load(response)
        except urllib.error.HTTPError as error:
            if error.code == 404:
                raise BbtError(f"not found: {url}") from error
            if attempt == 3:
                raise
        except urllib.error.URLError:
            if attempt == 3:
                raise
        time.sleep(2 ** attempt)
    raise AssertionError("unreachable")


def releases(dist: str) -> dict[str, str]:
    """Final, not yanked releases of a distribution -> upload date."""
    data = http_json(f"{PYPI}/pypi/{dist}/json")
    found = {}
    for version, files in data["releases"].items():
        if not re.fullmatch(r"\d+(\.\d+)*", version) or not files:
            continue
        if all(file.get("yanked") for file in files):
            continue
        found[version] = min(file["upload_time_iso_8601"] for file in files)[:10]
    return dict(sorted(found.items(), key=lambda item: version_key(item[0])))


def wheel_url(dist: str, version: str, where: tuple[str, str]) -> tuple[str, str]:
    """URL and file name of a wheel of <dist> <version> for (os, arch)."""
    os_name, arch = where
    data = http_json(f"{PYPI}/pypi/{dist}/{version}/json")
    for file in data["urls"]:
        name = file["filename"]
        if not name.endswith(".whl"):
            continue
        if os_name == "linux" and "linux" in name and arch in name:
            return file["url"], name
        if os_name == "macos" and "macosx" in name and (arch in name or "universal2" in name):
            return file["url"], name
    raise BbtError(f"{dist} {version} has no wheel for {os_name} {arch}")


class HttpRangeFile(io.RawIOBase):
    """A read-only, seekable remote file: zipfile reads a wheel's directory and single
    members without downloading the rest."""

    BLOCK = 1 << 16

    def __init__(self, url: str) -> None:
        self.url = url
        self.pos = 0
        request = urllib.request.Request(url, method="HEAD")
        with urllib.request.urlopen(request, timeout=60) as response:
            self.size = int(response.headers["Content-Length"])
        self.blocks: dict[int, bytes] = {}

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self.pos

    def seek(self, offset: int, whence: int = 0) -> int:
        self.pos = {0: offset, 1: self.pos + offset, 2: self.size + offset}[whence]
        return self.pos

    def _fetch(self, first: int, last: int) -> None:
        start, end = first * self.BLOCK, min(self.size, (last + 1) * self.BLOCK) - 1
        request = urllib.request.Request(self.url, headers={"Range": f"bytes={start}-{end}"})
        with urllib.request.urlopen(request, timeout=120) as response:
            data = response.read()
        for index in range(first, last + 1):
            offset = (index - first) * self.BLOCK
            self.blocks[index] = data[offset : offset + self.BLOCK]

    def read(self, size: int = -1) -> bytes:
        if size is None or size < 0:
            size = self.size - self.pos
        size = min(size, self.size - self.pos)
        if size <= 0:
            return b""
        first, last = self.pos // self.BLOCK, (self.pos + size - 1) // self.BLOCK
        missing = [index for index in range(first, last + 1) if index not in self.blocks]
        if missing:
            self._fetch(missing[0], missing[-1])
        data = b"".join(self.blocks[index] for index in range(first, last + 1))
        start = self.pos - first * self.BLOCK
        self.pos += size
        return data[start : start + size]

    def readinto(self, buffer: Any) -> int:
        data = self.read(len(buffer))
        buffer[: len(data)] = data
        return len(data)


def remote_wheel(dist: str, version: str, where: tuple[str, str]) -> zipfile.ZipFile:
    url, _ = wheel_url(dist, version, where)
    return zipfile.ZipFile(HttpRangeFile(url))


def pyside_library_index(version: str, where: tuple[str, str]) -> dict[str, str]:
    """Shared library (soname, or framework path on macOS) -> the PySide6 wheel shipping it."""
    path = cache_dir() / f"libraries-{version}-{where[0]}-{where[1]}.json"
    if path.is_file():
        return json.loads(path.read_text())
    index: dict[str, str] = {}
    for dist in PYSIDE_DISTS:
        for name in remote_wheel(dist, version, where).namelist():
            base = name.rsplit("/", 1)[-1]
            framework = re.search(r"(Qt\w+\.framework/Versions/A/Qt\w+)$", name)
            if framework:
                index.setdefault(framework.group(1), dist)
            elif re.search(r"\.so(\.\d+)*$|\.dylib$", base):
                index.setdefault(base, dist)
    path.write_text(json.dumps(index, indent=1, sort_keys=True))
    return index


# --- native files ----------------------------------------------------------------------------

@dataclass
class Native:
    """What a shared library or extension module needs and offers."""

    needed: list[str] = field(default_factory=list)
    soname: str | None = None
    rpaths: list[str] = field(default_factory=list)
    exported: set[str] = field(default_factory=set)
    undefined: set[str] = field(default_factory=set)
    versions: set[tuple[str, str]] = field(default_factory=set)  # (library, GLIBC_2.34)
    macos_min: str | None = None

    def max_version(self, prefix: str) -> tuple[int, ...] | None:
        found = [version_key(name[len(prefix):]) for _, name in self.versions
                 if name.startswith(prefix) and re.fullmatch(r"[\d.]+", name[len(prefix):])]
        return max(found) if found else None


def read_elf(data: bytes) -> Native:
    if data[:4] != b"\x7fELF":
        raise ValueError("not an ELF file")
    is64, endian = data[4] == 2, "<" if data[5] == 1 else ">"
    if is64:
        shoff = struct.unpack_from(endian + "Q", data, 0x28)[0]
        shentsize, shnum = struct.unpack_from(endian + "HH", data, 0x3A)
        section_format = endian + "IIQQQQIIQQ"
    else:
        shoff = struct.unpack_from(endian + "I", data, 0x20)[0]
        shentsize, shnum = struct.unpack_from(endian + "HH", data, 0x2E)
        section_format = endian + "IIIIIIIIII"
    sections = [struct.unpack_from(section_format, data, shoff + i * shentsize)
                for i in range(shnum)]

    def strings(index: int) -> bytes:
        section = sections[index]
        return data[section[4] : section[4] + section[5]]

    def text(table: bytes, offset: int) -> str:
        return table[offset : table.index(b"\0", offset)].decode(errors="replace")

    native = Native()
    for _, kind, _, _, offset, size, link, _, _, entsize in sections:
        if kind == 6:  # SHT_DYNAMIC
            table, step = strings(link), 16 if is64 else 8
            for position in range(offset, offset + size, step):
                tag, value = struct.unpack_from(endian + ("qQ" if is64 else "iI"), data, position)
                if tag == 0:
                    break
                if tag == 1:
                    native.needed.append(text(table, value))
                elif tag == 14:
                    native.soname = text(table, value)
                elif tag in (15, 29):  # DT_RPATH, DT_RUNPATH
                    native.rpaths += [entry for entry in text(table, value).split(":") if entry]
        elif kind == 11:  # SHT_DYNSYM
            table, step = strings(link), entsize or (24 if is64 else 16)
            for position in range(offset + step, offset + size, step):
                if is64:
                    name, info, other, shndx = struct.unpack_from(endian + "IBBH", data, position)
                else:
                    name, _, _, info, other, shndx = struct.unpack_from(
                        endian + "IIIBBH", data, position)
                symbol = text(table, name)
                if not symbol:
                    continue
                if shndx == 0:
                    native.undefined.add(symbol)
                elif info >> 4 in (1, 2) and other & 3 in (0, 3):  # global/weak, visible
                    native.exported.add(symbol)
        elif kind == 0x6FFFFFFE:  # SHT_GNU_verneed
            table, position = strings(link), offset
            while True:
                _, count, file_name, aux, next_need = struct.unpack_from(
                    endian + "HHIII", data, position)
                library, aux_position = text(table, file_name), position + aux
                for _ in range(count):
                    _, _, _, name, next_aux = struct.unpack_from(
                        endian + "IHHII", data, aux_position)
                    native.versions.add((library, text(table, name)))
                    if not next_aux:
                        break
                    aux_position += next_aux
                if not next_need:
                    break
                position += next_need
    return native


def read_macho(path: Path) -> Native:
    native = Native()
    listing = run(["otool", "-L", path], capture_output=True, text=True).stdout.splitlines()
    native.needed = [line.split(" (")[0].strip() for line in listing[1:] if line.strip()]
    commands = run(["otool", "-l", path], capture_output=True, text=True).stdout
    native.rpaths = re.findall(r"cmd LC_RPATH\n\s+cmdsize \d+\n\s+path (\S+)", commands)
    minimum = re.search(r"cmd LC_BUILD_VERSION\n(?:.*\n){2}\s+minos ([\d.]+)", commands)
    native.macos_min = minimum.group(1) if minimum else None
    identity = re.search(r"cmd LC_ID_DYLIB\n\s+cmdsize \d+\n\s+name (\S+)", commands)
    native.soname = identity.group(1) if identity else None
    if native.soname and native.needed and native.needed[0] == native.soname:
        native.needed = native.needed[1:]
    exported = run(["nm", "-gU", path], capture_output=True, text=True).stdout
    native.exported = {line.split()[-1].removeprefix("_") for line in exported.splitlines()
                       if line.strip()}
    undefined = run(["nm", "-u", path], capture_output=True, text=True).stdout
    native.undefined = {line.strip().removeprefix("_") for line in undefined.splitlines()
                        if line.strip()}
    return native


def read_native(path: Path) -> Native:
    if sys.platform == "darwin" and not path.read_bytes()[:4] == b"\x7fELF":
        return read_macho(path)
    return read_elf(path.read_bytes())


def is_native(name: str) -> bool:
    base = name.rsplit("/", 1)[-1]
    return bool(re.search(r"\.so(\.\d+)*$|\.dylib$", base))


# --- wheels ----------------------------------------------------------------------------------

def requirement_name(requirement: str) -> str:
    match = re.match(r"\s*([A-Za-z0-9][A-Za-z0-9._-]*)", requirement)
    return re.sub(r"[-_.]+", "-", match.group(1)).lower() if match else requirement


class Wheel:
    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)
        self.zip = zipfile.ZipFile(self.path)
        self.names = self.zip.namelist()
        dist_info = next(name.split("/")[0] for name in self.names
                         if name.split("/")[0].endswith(".dist-info"))
        self.dist_info = dist_info
        meta = email.parser.Parser().parsestr(self.read(f"{dist_info}/METADATA"))
        self.name: str = meta["Name"]
        self.version: str = meta["Version"]
        self.requires: list[str] = meta.get_all("Requires-Dist") or []
        self.requires_python: str = meta.get("Requires-Python", "")
        wheel = email.parser.Parser().parsestr(self.read(f"{dist_info}/WHEEL"))
        self.tags: list[str] = wheel.get_all("Tag") or []

    def read(self, name: str) -> str:
        return self.zip.read(name).decode("utf-8")

    @property
    def is_abi3(self) -> bool:
        return any("-abi3-" in tag for tag in self.tags)

    @property
    def platform_tags(self) -> list[str]:
        return [tag.split("-")[-1] for tag in self.tags]

    def binding_infos(self) -> dict[str, dict]:
        return {name: json.loads(self.read(name)) for name in self.names
                if name.endswith(".binding.json")}

    def pyside_version(self) -> str:
        for info in self.binding_infos().values():
            return info["pyside_version"]
        match = re.search(r"\.(\d+\.\d+\.\d+)$", self.version)
        if not match:
            raise BbtError(f"{self.path.name}: cannot tell its PySide6 version")
        return match.group(1)

    def stubs(self) -> dict[str, str]:
        return {name: self.read(name) for name in self.names if name.endswith(".pyi")}

    def payload(self) -> list[str]:
        return sorted(name for name in self.names
                      if not name.startswith(self.dist_info) and not name.endswith("/"))


# --- Qt kits ---------------------------------------------------------------------------------

def kit_version(prefix: Path) -> str | None:
    directory = prefix / "lib" / "cmake" / "Qt6"
    for name in ("Qt6ConfigVersionImpl.cmake", "Qt6ConfigVersion.cmake"):
        if (directory / name).is_file():
            match = re.search(r'set\(PACKAGE_VERSION "([^"]+)"\)', (directory / name).read_text())
            if match:
                return match.group(1)
    return None


def find_kit(version: str, *, prefix: str | None = None, method: str | None = None,
             modules: Sequence[str] = (), match: str = "patch") -> Path:
    """The Qt kit (headers and CMake files) to compile a binding for PySide6 <version>."""

    def fits(path: Path) -> bool:
        found = kit_version(path)
        if not found:
            return False
        return found == version or (match == "minor" and series(found) == series(version))

    if prefix:
        path = Path(prefix).expanduser().resolve()
        if not fits(path):
            raise BbtError(f"{path} is no Qt {version} kit (found {kit_version(path)})")
        return path
    os_name, _ = host_platform()
    candidates = []
    if method in (None, "local"):
        candidates.append(Path.home() / "Qt" / version / ("macos" if os_name == "macos" else "gcc_64"))
    if method in (None, "aqt"):
        candidates += sorted((cache_dir() / f"qt-{version}-aqt" / version).glob("*"))
    if method in (None, "conda"):
        candidates.append(cache_dir() / f"qt-{version}-conda")
    for candidate in candidates:
        if fits(candidate):
            return candidate
    if method == "local":
        raise BbtError(f"no Qt {version} kit in ~/Qt")
    if method == "conda" or (method is None and os.environ.get("BBT_KIT") == "conda"):
        return install_conda_kit(version)
    return install_aqt_kit(version, modules)


def install_conda_kit(version: str) -> Path:
    mamba = (os.environ.get("BBT_MICROMAMBA") or shutil.which("micromamba")
             or shutil.which("mamba") or shutil.which("conda"))
    if not mamba:
        raise BbtError("--conda needs micromamba, mamba or conda (or BBT_MICROMAMBA)")
    destination = cache_dir() / f"qt-{version}-conda"
    run([mamba, "create", "-y", "-p", destination, "-c", "conda-forge", f"qt6-main={version}",
         "libgl-devel", "libegl-devel", "libxkbcommon"])
    if kit_version(destination) != version:
        raise BbtError(f"conda-forge gave no Qt {version} kit in {destination}")
    return destination


def install_aqt_kit(version: str, modules: Sequence[str]) -> Path:
    os_name, arch = host_platform()
    host = "mac" if os_name == "macos" else ("linux_arm64" if arch == "aarch64" else "linux")
    destination = cache_dir() / f"qt-{version}-aqt"
    command = [tool("uvx", "uv provides uvx"), "--from", "aqtinstall", "aqt", "install-qt", host,
               "desktop", version, "--outputdir", destination]
    if modules:
        command += ["-m", *modules]
    run(command)
    for candidate in sorted((destination / version).glob("*")):
        if kit_version(candidate) == version:
            return candidate
    raise BbtError(f"aqt installed no Qt {version} kit under {destination}")


def cmd_kit(args: argparse.Namespace) -> int:
    config = load_config() if Path("bindings.toml").is_file() else None
    modules = config["qt"]["aqt-modules"] if config else []
    if args.cache:
        os.environ["BBT_CACHE"] = args.cache
    print(find_kit(args.version, prefix=args.prefix, method=args.method, modules=modules))
    return 0


# --- build -----------------------------------------------------------------------------------

def macos_deployment_target(version: str) -> str:
    _, name = wheel_url("PySide6-Essentials", version, host_platform())
    match = re.search(r"macosx_(\d+)_(\d+)", name)
    return f"{match.group(1)}.{match.group(2)}" if match else "14.0"


def newest_wheel(directory: Path, config: dict, version: str) -> Path:
    stem = config["package"]["name"].replace("-", "_")
    wanted = f"{stem}-{config['package']['version']}.{version}-"
    wheels = sorted(directory.glob(f"{wanted}*.whl"), key=lambda path: path.stat().st_mtime)
    if not wheels:
        raise BbtError(f"no {wanted}*.whl in {directory}")
    return wheels[-1]


def cmd_build(args: argparse.Namespace) -> int:
    config = load_config()
    version, out = args.version, Path(args.out).resolve()
    match = "minor" if config["package"]["pin"] == "minor" else "patch"
    out.mkdir(parents=True, exist_ok=True)
    build_root = Path("build").resolve()
    if args.manylinux:
        return build_manylinux(config, version, out)
    kit = find_kit(version, prefix=args.kit, method=args.method,
                   modules=config["qt"]["aqt-modules"], match=match)
    log(f"Qt kit {kit_version(kit)}: {kit}")
    env = dict(os.environ, BBT_PYSIDE_VERSION=version)
    env["CMAKE_PREFIX_PATH"] = os.pathsep.join(
        [str(kit), *filter(None, [os.environ.get("CMAKE_PREFIX_PATH")])])
    if (kit / "conda-meta").is_dir() and sys.platform.startswith("linux"):
        # conda's Qt libraries need their own dependencies (xkbcommon, ...) when linking
        env["LDFLAGS"] = f"{env.get('LDFLAGS', '')} -Wl,-rpath-link,{kit / 'lib'}".strip()
    if sys.platform == "darwin":
        env.setdefault("MACOSX_DEPLOYMENT_TARGET", macos_deployment_target(version))
    run([uv(), "build", "--wheel", "--out-dir", out, "--python", args.python,
         "-C", f"build-dir={build_root / ('qt-' + version)}"], env=env)
    print(newest_wheel(out, config, version))
    return 0


def build_manylinux(config: dict, version: str, out: Path) -> int:
    """cibuildwheel in the manylinux_2_34 image (the PySide6 6.10+ baseline): clang for
    shiboken's parser, an aqt Qt kit inside the container, the wheel retagged only."""
    aqt_modules = config["qt"]["aqt-modules"]
    modules = ("-m " + " ".join(aqt_modules)) if aqt_modules else ""
    kit = f"/opt/bbt-cache/qt-{version}-aqt"
    env = dict(os.environ)
    env.update({
        "CIBW_BUILD": "cp311-manylinux_*",
        "CIBW_ARCHS_LINUX": host_platform()[1],
        "CIBW_MANYLINUX_X86_64_IMAGE": "manylinux_2_34",
        "CIBW_MANYLINUX_AARCH64_IMAGE": "manylinux_2_34",
        "CIBW_BUILD_FRONTEND": "build[uv]",
        "CIBW_BEFORE_ALL_LINUX": (
            # clang: shiboken's parser needs its headers; libxslt: the shiboken6 binary links it;
            # GL, EGL, xkbcommon, fontconfig: Qt6Gui's CMake files and the stub generator
            "dnf install -y clang libxslt mesa-libGL-devel mesa-libEGL-devel libxkbcommon-devel "
            "fontconfig && "
            f"pipx run aqtinstall install-qt linux desktop {version} {modules} --outputdir {kit}"
        ),
        "CIBW_ENVIRONMENT_LINUX": (
            f"CMAKE_PREFIX_PATH=$(ls -d {kit}/{version}/*) BBT_PYSIDE_VERSION={version} "
            "QT_QPA_PLATFORM=offscreen"
        ),
        # Qt, libpyside and libshiboken come from the PySide6 wheels: retag, graft nothing.
        "CIBW_REPAIR_WHEEL_COMMAND_LINUX": "auditwheel repair --exclude '*' -w {dest_dir} {wheel}",
        "CIBW_TEST_SKIP": "*",
    })
    run([tool("uvx", "uv provides uvx"), "cibuildwheel", "--platform", "linux",
         "--output-dir", out], env=env)
    print(newest_wheel(out, config, version))
    return 0


def cmd_sdist(args: argparse.Namespace) -> int:
    config = load_config()
    out = Path(args.out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    run([uv(), "build", "--sdist", "--out-dir", out],
        env=dict(os.environ, BBT_PYSIDE_VERSION=args.version))
    stem = config["package"]["name"].replace("-", "_")
    print(out / f"{stem}-{config['package']['version']}.{args.version}.tar.gz")
    return 0


# --- audit -----------------------------------------------------------------------------------

@dataclass
class Findings:
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def markdown(self, title: str) -> str:
        lines = [f"### {title}", ""]
        lines += [f"- ERROR: {text}" for text in self.errors]
        lines += [f"- warning: {text}" for text in self.warnings]
        lines += [f"- {text}" for text in self.notes]
        verdict = "failed" if self.errors else "passed"
        lines += ["", f"Audit {verdict}: {len(self.errors)} errors, {len(self.warnings)} warnings."]
        return "\n".join(lines)


def wheel_target(wheel: Wheel) -> tuple[str, str]:
    tag = wheel.platform_tags[0]
    arch = next((arch for arch in ("x86_64", "aarch64", "arm64", "universal2") if arch in tag),
                host_platform()[1])
    return ("macos" if tag.startswith("macosx") else "linux"), arch


def audit_wheel(wheel: Wheel, config: dict | None, import_check: bool) -> Findings:
    found = Findings()
    pyside = wheel.pyside_version()
    target = wheel_target(wheel)
    found.notes.append(f"{wheel.path.name}: built against PySide6 {pyside}, tags "
                       f"{', '.join(wheel.tags)}")
    workdir = Path(tempfile.mkdtemp(prefix="bbt-audit-"))
    wheel.zip.extractall(workdir)
    natives = {name: read_native(workdir / name) for name in wheel.names if is_native(name)}
    in_wheel = {name.rsplit("/", 1)[-1] for name in natives}
    in_wheel |= {native.soname.rsplit("/", 1)[-1] for native in natives.values() if native.soname}

    libraries = pyside_library_index(pyside, target)
    needed_dists: dict[str, set[str]] = {}
    for name, native in natives.items():
        short = name.rsplit("/", 1)[-1]
        absolute = [entry for entry in native.rpaths
                    if not entry.startswith(("$ORIGIN", "@loader_path", "@executable_path"))]
        if absolute:
            found.errors.append(f"{short}: RPATH points outside the wheel: {absolute}")
        if any(symbol.startswith("PyInit_") for symbol in native.exported):
            others = sorted(symbol for symbol in native.exported if not symbol.startswith("PyInit_"))
            if others:
                found.errors.append(f"{short}: exports {len(others)} symbols besides PyInit_*, "
                                    f"e.g. {others[:3]}")
            else:
                found.notes.append(f"{short}: exports only "
                                   + ", ".join(sorted(native.exported)))
        for library in native.needed:
            base = library.rsplit("/", 1)[-1]
            framework = re.search(r"(Qt\w+\.framework/Versions/A/Qt\w+)$", library)
            key = framework.group(1) if framework else base
            if base in in_wheel:
                continue
            if key in libraries:
                needed_dists.setdefault(libraries[key], set()).add(key)
            elif base in SYSTEM_LIBS or library.startswith(("/usr/lib/", "/System/")):
                continue
            else:
                found.errors.append(f"{short} needs {library}: not in the wheel, not in the "
                                    f"PySide6 {pyside} wheels, not a manylinux system library")
    declared = {requirement_name(requirement) for requirement in wheel.requires}
    for dist, libs in sorted(needed_dists.items()):
        listed = ", ".join(sorted(libs))
        if requirement_name(dist) in declared or (
            dist != "shiboken6" and "pyside6" in declared
        ):
            found.notes.append(f"needs {dist} ({listed}): declared")
        else:
            found.errors.append(f"needs {dist} ({listed}) but does not require it")
    for requirement in sorted(declared):
        if requirement in ("pyside6-essentials", "pyside6-addons", "shiboken6") and not any(
            requirement_name(dist) == requirement for dist in needed_dists
        ):
            found.warnings.append(f"requires {requirement}, but links nothing from it")
        if requirement == "pyside6":
            found.warnings.append("requires the full PySide6; the linked libraries need only "
                                  + ", ".join(sorted(needed_dists)))

    if target[0] == "linux":
        glibc = max(filter(None, (native.max_version("GLIBC_") for native in natives.values())),
                    default=None)
        glibcxx = max(filter(None, (native.max_version("GLIBCXX_") for native in natives.values())),
                      default=None)
        if glibc:
            needs = f"manylinux_{glibc[0]}_{glibc[1]}"
            tag = wheel.platform_tags[0]
            allowed = re.match(r"manylinux_(\d+)_(\d+)", tag)
            if allowed and (int(allowed.group(1)), int(allowed.group(2))) < glibc:
                found.errors.append(f"tagged {tag} but needs glibc {glibc[0]}.{glibc[1]}")
            elif not allowed:
                found.warnings.append(
                    f"tagged {tag}, not manylinux: PyPI refuses it, and it needs glibc "
                    f"{glibc[0]}.{glibc[1]} ({needs}; RHEL 9 has 2.34). Build with --manylinux.")
            else:
                found.notes.append(f"needs glibc {glibc[0]}.{glibc[1]}, fits {tag}")
        if glibcxx:
            found.notes.append("needs libstdc++ GLIBCXX_" + ".".join(map(str, glibcxx)))
    else:
        pyside_min = re.search(r"macosx_(\d+)_(\d+)", wheel_url(
            "PySide6-Essentials", pyside, target)[1])
        for name, native in natives.items():
            if native.macos_min and pyside_min and version_key(native.macos_min) > (
                int(pyside_min.group(1)), int(pyside_min.group(2))
            ):
                found.warnings.append(f"{name}: needs macOS {native.macos_min}, PySide6 runs "
                                      f"from {pyside_min.group(1)}.{pyside_min.group(2)}")

    if wheel.is_abi3:
        found.errors.extend(abi3_findings(wheel, found.notes))

    if import_check and target == host_platform():
        import_name = config["package"]["import"] if config else wheel.name.replace("-", "_")
        found_import = import_in_clean_env(wheel, import_name)
        (found.notes if found_import[0] else found.errors).append(found_import[1])
    shutil.rmtree(workdir, ignore_errors=True)
    return found


def abi3_findings(wheel: Wheel, notes: list[str]) -> list[str]:
    """abi3audit's verdict on each extension module; returns the errors."""
    result = subprocess.run([tool("uvx", "uv provides uvx"), "abi3audit", "--strict", "--report",
                             str(wheel.path)], capture_output=True, text=True)
    try:
        specs = json.loads(result.stdout)["specs"]
    except (json.JSONDecodeError, KeyError):
        return [f"abi3audit failed: {(result.stdout + result.stderr).strip()[-400:]}"]
    errors = []
    for spec in specs.values():
        for extension in spec.get("wheel", []):
            name, verdict = extension["name"], extension["result"]
            if not verdict["is_abi3"]:
                errors.append(f"{name}: not an abi3 module")
            elif verdict["non_abi3_symbols"]:
                errors.append(f"{name}: uses symbols outside the stable ABI: "
                              f"{verdict['non_abi3_symbols'][:5]}")
            elif not verdict["is_abi3_baseline_compatible"]:
                errors.append(f"{name}: needs the stable ABI of Python {verdict['computed']}, "
                              f"tagged for {verdict['baseline']}")
            else:
                notes.append(f"{name}: abi3audit passed (stable ABI of Python "
                             f"{verdict['computed']}, tagged {verdict['baseline']})")
    if result.returncode != 0 and not errors:
        errors.append(f"abi3audit failed: {result.stderr.strip()[-400:]}")
    return errors


def python_floor(requires_python: str) -> str:
    match = re.search(r">=\s*(\d+\.\d+)", requires_python)
    return match.group(1) if match else "3.11"


def import_in_clean_env(wheel: Wheel, import_name: str) -> tuple[bool, str]:
    """Install the wheel with only what it declares into a fresh venv and import it."""
    python = python_floor(wheel.requires_python)
    venv = Path(tempfile.mkdtemp(prefix="bbt-import-")) / "venv"
    run([uv(), "venv", "-q", "--python", python, venv])
    run([uv(), "pip", "install", "-q", "--python", venv / "bin" / "python", wheel.path])
    installed = run([uv(), "pip", "freeze", "--python", venv / "bin" / "python"],
                    capture_output=True, text=True).stdout.split()
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
    env.pop("PYTHONPATH", None)
    result = subprocess.run([venv / "bin" / "python", "-c", f"import {import_name}"],
                            capture_output=True, text=True, env=env)
    shutil.rmtree(venv.parent, ignore_errors=True)
    if result.returncode != 0:
        return False, (f"import {import_name} failed on Python {python} with "
                       f"{' '.join(installed)}: {result.stderr.strip()[-400:]}")
    return True, f"import {import_name} works on Python {python} with {' '.join(installed)}"


def cmd_audit(args: argparse.Namespace) -> int:
    config = load_config() if Path("bindings.toml").is_file() else None
    failed = False
    for path in args.wheels:
        wheel = Wheel(path)
        findings = audit_wheel(wheel, config, import_check=not args.no_import)
        print(findings.markdown(f"Audit of {wheel.path.name}") + "\n")
        failed |= bool(findings.errors)
    return 1 if failed else 0


# --- test ------------------------------------------------------------------------------------

def default_test_versions(config: dict, built: str) -> list[str]:
    later = [version for version in config["qt"]["tested-with"]
             if series(version) == series(built) and version_key(version) > version_key(built)]
    return [built, *sorted(set(later), key=version_key)]


def run_tests(config: dict, wheel: Wheel, python: str, pyside: str, timeout: int
              ) -> tuple[bool, float, str]:
    venv = Path(tempfile.mkdtemp(prefix="bbt-test-")) / "venv"
    started = time.monotonic()
    run([uv(), "venv", "-q", "--python", python, venv])
    packages = [str(wheel.path), *(f"{dist}=={pyside}" for dist in config["package"]["pyside"]),
                f"shiboken6=={pyside}", *config["test"]["requires"]]
    run([uv(), "pip", "install", "-q", "--python", venv / "bin" / "python", *packages])
    env = dict(os.environ, VIRTUAL_ENV=str(venv), PYTHONDONTWRITEBYTECODE="1",
               PATH=f"{venv / 'bin'}{os.pathsep}{os.environ['PATH']}")
    env.pop("PYTHONPATH", None)
    command = shlex.split(config["test"]["command"])
    if config["test"]["display"] == "xvfb" and sys.platform.startswith("linux"):
        command = ["xvfb-run", "-a", "-s", "-screen 0 1280x1024x24 +extension GLX", *command]
        env["QT_QPA_PLATFORM"] = "xcb"
    else:
        env.setdefault("QT_QPA_PLATFORM", "offscreen")
    log("+ " + shlex.join(command))
    try:
        result = subprocess.run(command, env=env, capture_output=True, text=True, timeout=timeout)
        output, passed = result.stdout + result.stderr, result.returncode == 0
    except subprocess.TimeoutExpired as error:
        output, passed = f"timed out after {timeout} s\n{error.stdout or ''}", False
    shutil.rmtree(venv.parent, ignore_errors=True)
    return passed, time.monotonic() - started, output


def cmd_test(args: argparse.Namespace) -> int:
    config = load_config()
    rows, failed = [], False
    for path in args.wheels:
        wheel = Wheel(path)
        pysides = args.pyside or default_test_versions(config, wheel.pyside_version())
        for python in args.python or config["test"]["pythons"]:
            for pyside in pysides:
                passed, seconds, output = run_tests(config, wheel, python, pyside, args.timeout)
                last = next((line for line in reversed(output.strip().splitlines()) if line), "")
                rows.append(f"| {wheel.path.name} | {python} | {pyside} | "
                            f"{'passed' if passed else 'FAILED'} | {seconds:.0f} s | {last} |")
                if not passed:
                    failed = True
                    log(output[-4000:])
    print("| Wheel | Python | PySide6 | Result | Time | Last line |")
    print("|---|---|---|---|---|---|")
    print("\n".join(rows))
    return 1 if failed else 0


# --- abi-check -------------------------------------------------------------------------------

INDEX = re.compile(r"^\s*(SBK_\w+_IDX)\s*=\s*(\d+)", re.M)


def index_tables(version: str, modules: Iterable[str]) -> dict[str, dict[str, str]]:
    """PySide6's type and converter index tables, which bindings compile in."""
    archive = remote_wheel("PySide6-Essentials", version, ("linux", "x86_64"))
    tables = {}
    for module in modules:
        header = f"pyside6_qt{module.lower()}_python.h"
        member = next((name for name in archive.namelist() if name.endswith("/" + header)), None)
        if member is None:
            raise BbtError(f"PySide6 {version} has no {header}")
        tables[module] = dict(INDEX.findall(archive.read(member).decode()))
    return tables


def runtime_library(dist: str, version: str, pattern: str) -> tuple[str, Native]:
    archive = remote_wheel(dist, version, ("linux", "x86_64"))
    member = next(name for name in archive.namelist() if re.search(pattern, name))
    native = read_elf(archive.read(member))
    return native.soname or member.rsplit("/", 1)[-1], native


def cmd_abi_check(args: argparse.Namespace) -> int:
    config = load_config() if Path("bindings.toml").is_file() else None
    modules = args.modules or (config["qt"]["modules"] if config else ["Core", "Gui", "Widgets"])
    old, new = args.old, args.new
    problems, lines = [], [f"### PySide6 {old} -> {new}: what a binding built for {old} needs", ""]
    old_tables, new_tables = index_tables(old, modules), index_tables(new, modules)
    for module in modules:
        before, after = old_tables[module], new_tables[module]
        moved = sorted(name for name in before.keys() & after.keys() if before[name] != after[name])
        gone = sorted(before.keys() - after.keys())
        added = sorted(after.keys() - before.keys())
        if moved or gone:
            problems.append(f"Qt{module}")
            lines.append(f"- Qt{module} index tables: {len(moved)} renumbered, {len(gone)} removed, "
                         f"{len(added)} added (e.g. {(moved + gone)[:3]})")
        else:
            lines.append(f"- Qt{module} index tables: {len(before)} entries unchanged"
                         + (f", {len(added)} added at the end" if added else ""))
    used: set[str] | None = None
    if args.wheel:
        wheel = Wheel(args.wheel)
        workdir = Path(tempfile.mkdtemp(prefix="bbt-abi-"))
        wheel.zip.extractall(workdir)
        used = set()
        for name in wheel.names:
            if is_native(name):
                used |= read_native(workdir / name).undefined
        shutil.rmtree(workdir, ignore_errors=True)
    for dist, pattern in (("shiboken6", r"libshiboken6\.abi3\.so\.[\d.]+$"),
                          ("PySide6-Essentials", r"libpyside6\.abi3\.so\.[\d.]+$")):
        old_name, old_lib = runtime_library(dist, old, pattern)
        new_name, new_lib = runtime_library(dist, new, pattern)
        missing = old_lib.exported - new_lib.exported
        if used is not None:
            missing &= used
        scope = "used by the wheel" if used is not None else "exported"
        if old_name != new_name:
            problems.append(old_name)
            lines.append(f"- {old_name} became {new_name}: a module linked to the old soname "
                         "does not load")
        elif missing:
            problems.append(old_name)
            lines.append(f"- {old_name}: {len(missing)} symbols {scope} in {old} are gone, e.g. "
                         f"{sorted(missing)[:3]}")
        else:
            lines.append(f"- {old_name}: same soname, no symbol {scope} in {old} is gone")
    verdict = ("compatible: reuse the wheel, test it with " + new if not problems
               else "NOT compatible (" + ", ".join(problems) + "): rebuild for " + new)
    lines += ["", f"Result: {verdict}."]
    print("\n".join(lines))
    return 1 if problems else 0


# --- report ----------------------------------------------------------------------------------

def pypi_baseline(wheel: Wheel, config: dict) -> Wheel | None:
    """The newest published wheel of the same project and PySide6 series, for this platform."""
    name = wheel.name
    try:
        published = releases(name)
    except BbtError:
        return None
    built = wheel.pyside_version()
    # the PySide6 version is the last three parts: 0.6.6.11.2 is 0.6 for PySide6 6.11.2
    candidates = [version for version in published if version != wheel.version and
                  series(".".join(version.split(".")[-3:])) == series(built)]
    if not candidates:
        candidates = [version for version in published if version != wheel.version]
    if not candidates:
        return None
    version = max(candidates, key=version_key)
    target = wheel_target(wheel)
    try:
        url, filename = wheel_url(name, version, target)
    except BbtError:
        return None
    path = cache_dir() / filename
    if not path.is_file():
        urllib.request.urlretrieve(url, path)
    return Wheel(path)


def cmd_report(args: argparse.Namespace) -> int:
    config = load_config() if Path("bindings.toml").is_file() else None
    new = Wheel(args.wheels[-1])
    old = Wheel(args.wheels[0]) if len(args.wheels) > 1 else None
    if old is None and args.baseline == "pypi" and config:
        old = pypi_baseline(new, config)
    lines = [f"## {new.name} {new.version}", ""]
    if old is None:
        lines.append("No baseline wheel to compare with.")
    else:
        lines.append(f"Compared with `{old.path.name}`.")
    lines.append("")
    old_infos = old.binding_infos() if old else {}
    for name, info in new.binding_infos().items():
        before = old_infos.get(name, {})
        lines.append(f"### {info['package']}")
        lines.append(f"- Built against PySide6 {info['pyside_version']} with the Qt "
                     f"{info['qt_kit_version']} kit (match: {info['kit_match']}), "
                     f"{info['compiler']}, shiboken's clang {info.get('shiboken_clang', '?')}; "
                     f"kit {info['kit_version']}"
                     + (f" (was PySide6 {before['pyside_version']})" if before else ""))
        lines.append(f"- Wrappers: {len(info['wrappers'])}"
                     + _list_change(before.get("wrappers"), info["wrappers"]))
        lines.append(f"- shiboken: {info.get('shiboken_summary') or 'no summary'}")
        if before:
            new_warnings = sorted(set(info["shiboken_warnings"]) - set(before["shiboken_warnings"]))
            gone = sorted(set(before["shiboken_warnings"]) - set(info["shiboken_warnings"]))
            lines += [f"  - new warning: {text}" for text in new_warnings]
            lines += [f"  - gone: {text}" for text in gone]
            if not new_warnings and not gone:
                lines.append("  - the same warnings as before")
        else:
            lines += [f"  - {text}" for text in info["shiboken_warnings"]]
        for fixup in info["fixups"]:
            changed = fixup["changed_files"]
            state = (f"changed {len(changed)} files" if changed
                     else "changed nothing: maybe no longer needed")
            lines.append(f"- Fix-up {fixup['name']}: {state}")
        lines.append("")
    if old:
        if old.tags != new.tags:
            lines.append(f"### Tags: {', '.join(new.tags)} (was {', '.join(old.tags)})")
        lines.append("### Requirements" + _list_change(sorted(old.requires), sorted(new.requires)))
        added = sorted(set(new.payload()) - set(old.payload()))
        removed = sorted(set(old.payload()) - set(new.payload()))
        lines.append(f"### Files: {len(added)} added, {len(removed)} removed")
        lines += [f"- added {name}" for name in added[:20]]
        lines += [f"- removed {name}" for name in removed[:20]]
        old_stubs, new_stubs = old.stubs(), new.stubs()
        for name in sorted(old_stubs.keys() | new_stubs.keys()):
            diff = list(difflib.unified_diff(
                old_stubs.get(name, "").splitlines(), new_stubs.get(name, "").splitlines(),
                f"old/{name}", f"new/{name}", lineterm="", n=1))
            body = [line for line in diff[2:] if not line.startswith("@@")]
            if diff:
                lines += ["", f"<details><summary>{name}: {len(body)} changed lines</summary>",
                          "", "```diff", *diff[:300], "```", "</details>"]
            else:
                lines.append(f"- {name}: no API change")
    text = "\n".join(lines) + "\n"
    if args.output:
        Path(args.output).write_text(text, encoding="utf-8")
    print(text)
    return 0


def _list_change(before: list[str] | None, after: list[str]) -> str:
    if before is None or before == after:
        return ""
    added, removed = sorted(set(after) - set(before)), sorted(set(before) - set(after))
    return f" (added: {', '.join(added) or '-'}; removed: {', '.join(removed) or '-'})"


# --- check-updates ---------------------------------------------------------------------------

def plan_updates(config: dict, published: dict[str, str]) -> list[dict[str, str]]:
    """What PySide6's releases ask of this binding: build a version, or verify a patch."""
    versions = config["qt"]["versions"]
    tested = set(config["qt"]["tested-with"])
    newest_per_series: dict[str, str] = {}
    for version in versions:
        current = newest_per_series.get(series(version))
        if current is None or version_key(version) > version_key(current):
            newest_per_series[series(version)] = version
    top_series = max(newest_per_series, key=version_key)
    plan = []
    for version, date in published.items():
        group = series(version)
        if group in newest_per_series:
            if version_key(version) <= version_key(newest_per_series[group]):
                continue
            if config["package"]["pin"] == "minor":
                if version not in tested:
                    plan.append({"action": "verify", "version": version, "date": date,
                                 "against": newest_per_series[group]})
            elif version not in versions:
                plan.append({"action": "build", "version": version, "date": date})
        elif version_key(group) > version_key(top_series):
            newer = [other for other in published if series(other) == group]
            if version == max(newer, key=version_key):
                plan.append({"action": "build", "version": version, "date": date})
    return plan


def cmd_check_updates(args: argparse.Namespace) -> int:
    path = Path("bindings.toml")
    text = path.read_text(encoding="utf-8")
    config = parse_config(text)
    plan = plan_updates(config, releases("PySide6-Essentials"))
    lines = []
    for step in plan:
        if step["action"] == "build":
            lines.append(f"- PySide6 {step['version']} ({step['date']}): build new wheels")
        else:
            lines.append(f"- PySide6 {step['version']} ({step['date']}): check the "
                         f"{step['against']} wheel with it (abi-check and tests); no rebuild "
                         "if both pass")
    if not plan:
        print("bindings.toml covers every PySide6 release.")
    else:
        title = "PySide6 " + ", ".join(step["version"] for step in plan)
        body = "\n".join([f"New PySide6 releases on PyPI ({config['package']['pin']} pin "
                          "policy):", "", *lines, "",
                          "CI builds and tests the versions this pull request adds.", ""])
        print(body)
        if args.write:
            versions = [*config["qt"]["versions"],
                        *(step["version"] for step in plan if step["action"] == "build")]
            tested = [*config["qt"]["tested-with"],
                      *(step["version"] for step in plan if step["action"] == "verify")]
            text = set_toml_array(text, "qt", "versions", sorted(versions, key=version_key))
            text = set_toml_array(text, "qt", "tested-with", sorted(tested, key=version_key))
            path.write_text(text, encoding="utf-8")
        if args.summary:
            Path(args.summary).write_text(body, encoding="utf-8")
        if os.environ.get("GITHUB_OUTPUT"):
            with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
                output.write(f"changed=true\ntitle={title}\n")
    return 0


# --- matrix ----------------------------------------------------------------------------------

def matrix_entries(config: dict) -> list[dict[str, str]]:
    entries = []
    for version in sorted(config["qt"]["versions"], key=version_key):
        tests = default_test_versions(config, version)
        for os_name, arches in config["platforms"].items():
            for arch in arches:
                entries.append({"qt": version, "os": os_name, "arch": arch,
                                "runner": RUNNERS[(os_name, arch)],
                                "test-pyside": " ".join(tests)})
    return entries


def _without_versions(config: dict) -> dict:
    qt = {key: value for key, value in config["qt"].items()
          if key not in ("versions", "tested-with")}
    return {**config, "qt": qt}


def new_entries(config: dict, entries: list[dict[str, str]], base: str) -> list[dict[str, str]]:
    """When a change since <base> touched only qt.versions or qt.tested-with, the entries it
    added; otherwise all of them (a new package.version, kit or source rebuilds everything)."""
    diff = subprocess.run(["git", "diff", "--name-only", f"{base}...HEAD"],
                          capture_output=True, text=True)
    if diff.returncode != 0:
        log(f"bbt: cannot compare with {base}, so the matrix has every entry")
        return entries
    if set(diff.stdout.split()) != {"bindings.toml"}:
        return entries
    shown = subprocess.run(["git", "show", f"{base}:bindings.toml"],
                           capture_output=True, text=True)
    if shown.returncode != 0:
        return entries
    before = parse_config(shown.stdout)
    if _without_versions(before) != _without_versions(config):
        return entries
    old = matrix_entries(before)
    return [entry for entry in entries if entry not in old]


def cmd_matrix(args: argparse.Namespace) -> int:
    config = load_config()
    entries = matrix_entries(config)
    if args.changed_from:
        entries = new_entries(config, entries, args.changed_from)
    print(json.dumps({"include": entries}))
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
            output.write(f"matrix={json.dumps({'include': entries})}\n")
            output.write(f"empty={'true' if not entries else 'false'}\n")
            output.write(f"publish={config['publish']['target']}\n")
            output.write(f"versions={json.dumps(config['qt']['versions'])}\n")
    return 0


# --- vendor ----------------------------------------------------------------------------------

def kit_files(kit: Path) -> list[str]:
    names = [name for name in KIT_FILES if (kit / name).is_file()]
    for pattern in KIT_GLOBS:
        names += sorted(path.relative_to(kit).as_posix() for path in kit.glob(pattern))
    return names


def vendored_path(repo: Path, name: str) -> Path:
    """Workflows live in .github/workflows, everything else in build_support/."""
    if name.startswith("workflows/"):
        return repo / ".github" / name
    return repo / "build_support" / name


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write_stamp(stamp: Path, version: str, entries: dict[str, str],
                source: str | None = None) -> None:
    lines = [f"version = {version}", *([f"source = {source}"] if source else [])]
    lines += [f"sha256 {value}  {name}" for name, value in sorted(entries.items())]
    stamp.write_text("\n".join(lines) + "\n", encoding="utf-8")


def read_stamp(stamp: Path) -> tuple[str, dict[str, str]]:
    version, entries = "?", {}
    for line in stamp.read_text(encoding="utf-8").splitlines():
        if line.startswith("version = "):
            version = line.split("=", 1)[1].strip()
        elif line.startswith("sha256 "):
            value, name = line[len("sha256 "):].split("  ", 1)
            entries[name] = value
    return version, entries


def cmd_vendor(args: argparse.Namespace) -> int:
    here = Path(__file__).resolve().parent
    if args.stamp:  # in the kit repository; the kit's CI checks that this changes nothing
        version = (here.parent / "VERSION").read_text().strip()
        entries = {name: digest(here / name) for name in kit_files(here)}
        write_stamp(here / "KIT_VERSION", version, entries)
        print(f"stamped kit {version}: {len(entries)} files")
        return 0
    repo = Path.cwd()
    stamp = repo / "build_support" / "KIT_VERSION"
    if args.source:
        kit = Path(args.source).expanduser().resolve() / "build_support"
        version, entries = read_stamp(kit / "KIT_VERSION")
        changed = [name for name in entries if digest(kit / name) != entries[name]]
        if changed:
            raise BbtError(f"{kit} differs from its KIT_VERSION ({', '.join(changed)}); "
                           "run `bbt vendor --stamp` there first")
        for name in entries:
            destination = vendored_path(repo, name)
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(kit / name, destination)
        described = subprocess.run(["git", "-C", str(kit), "describe", "--always", "--dirty",
                                    "--tags"], capture_output=True, text=True).stdout.strip()
        write_stamp(stamp, version, entries, f"bec_binding_tools {described or 'unknown'}")
        print(f"vendored kit {version}: {len(entries)} files")
        return 0
    version, entries = read_stamp(stamp)
    problems = []
    for name, value in entries.items():
        path = vendored_path(repo, name)
        if not path.is_file():
            problems.append(f"missing {path.relative_to(repo)}")
        elif digest(path) != value:
            problems.append(f"changed {path.relative_to(repo)}")
    if problems:
        print(f"build_support differs from kit {version}:\n  " + "\n  ".join(problems))
        print("Change the kit and vendor it again; or keep the edit and say so in the PR.")
        return 1
    print(f"build_support matches kit {version} ({len(entries)} files)")
    return 0


# --- command line ----------------------------------------------------------------------------

def parser() -> argparse.ArgumentParser:
    main = argparse.ArgumentParser(prog="bbt", description=__doc__.split("\n\n")[0])
    sub = main.add_subparsers(dest="command", required=True)

    kit = sub.add_parser("kit", help="find or install the Qt kit for a PySide6 version")
    kit.add_argument("version")
    kit.add_argument("--prefix", help="use this kit")
    kit.add_argument("--cache", help="kit cache (default ~/.cache/bbt, or $BBT_CACHE)")
    method = kit.add_mutually_exclusive_group()
    method.add_argument("--aqt", dest="method", action="store_const", const="aqt")
    method.add_argument("--conda", dest="method", action="store_const", const="conda")
    method.add_argument("--local", dest="method", action="store_const", const="local")
    kit.set_defaults(func=cmd_kit)

    build = sub.add_parser("build", help="build the wheel for a PySide6 version")
    build.add_argument("version")
    build.add_argument("--kit", help="Qt kit prefix (default: bbt kit)")
    build.add_argument("--out", default="dist")
    build.add_argument("--python", default=sys.executable, help="interpreter for the build")
    build.add_argument("--manylinux", action="store_true",
                       help="build in the manylinux_2_34 image with cibuildwheel")
    build_method = build.add_mutually_exclusive_group()
    build_method.add_argument("--aqt", dest="method", action="store_const", const="aqt")
    build_method.add_argument("--conda", dest="method", action="store_const", const="conda")
    build_method.add_argument("--local", dest="method", action="store_const", const="local")
    build.set_defaults(func=cmd_build, method=None)

    sdist = sub.add_parser("sdist", help="build the sdist for a PySide6 version")
    sdist.add_argument("version")
    sdist.add_argument("--out", default="dist")
    sdist.set_defaults(func=cmd_sdist)

    audit = sub.add_parser("audit", help="check linked libraries, requirements, tags, exports")
    audit.add_argument("wheels", nargs="+")
    audit.add_argument("--no-import", action="store_true", help="skip the clean-venv import")
    audit.set_defaults(func=cmd_audit)

    test = sub.add_parser("test", help="run the test command against installed wheels")
    test.add_argument("wheels", nargs="+")
    test.add_argument("--python", nargs="+", help="default: test.pythons")
    test.add_argument("--pyside", nargs="+", help="default: the build version and tested-with")
    test.add_argument("--timeout", type=int, default=1800)
    test.set_defaults(func=cmd_test)

    abi = sub.add_parser("abi-check", help="can a wheel built for OLD run with NEW?")
    abi.add_argument("old")
    abi.add_argument("new")
    abi.add_argument("--modules", nargs="+", help="Qt modules (default: qt.modules)")
    abi.add_argument("--wheel", help="check only the symbols this wheel uses")
    abi.set_defaults(func=cmd_abi_check)

    report = sub.add_parser("report", help="what changed between two wheels, as Markdown")
    report.add_argument("wheels", nargs="+", help="[OLD] NEW")
    report.add_argument("--baseline", choices=["pypi"], help="compare with PyPI's newest")
    report.add_argument("--output", help="also write the report here")
    report.set_defaults(func=cmd_report)

    updates = sub.add_parser("check-updates", help="PySide6 releases bindings.toml misses")
    updates.add_argument("--write", action="store_true", help="add them to bindings.toml")
    updates.add_argument("--summary", help="write a pull request body here")
    updates.set_defaults(func=cmd_check_updates)

    matrix = sub.add_parser("matrix", help="CI build matrix as JSON")
    matrix.add_argument("--changed-from", help="only what bindings.toml changed since REF")
    matrix.set_defaults(func=cmd_matrix)

    vendor = sub.add_parser("vendor", help="copy the kit into this repo or check the copy")
    what = vendor.add_mutually_exclusive_group(required=True)
    what.add_argument("--check", action="store_true")
    what.add_argument("--from", dest="source", help="bec_binding_tools checkout")
    what.add_argument("--stamp", action="store_true", help="kit repo: write KIT_VERSION")
    vendor.set_defaults(func=cmd_vendor)
    return main


def main(argv: Sequence[str] | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        return args.func(args)
    except BbtError as error:
        log(f"bbt: {error}")
        return 2


if __name__ == "__main__":
    sys.exit(main())
