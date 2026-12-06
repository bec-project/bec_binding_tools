#!/usr/bin/env python3
"""Run shiboken for pyside_add_binding() (PySideBinding.cmake) and record what it did.

    locate             print where the PySide6, shiboken6 and shiboken6-generator wheels are
    list <config>      configure time: generate, then print the class wrapper names (CMake list)
    generate <config>  build time: generate, run the fix-ups, check the wrapper list

Both generating modes write <module>.binding.json: versions, wrappers, shiboken's warnings
and what each fix-up changed. The file goes into the wheel; `bbt report` compares two of them.

Part of bec_binding_tools. Standard library only: it runs in build-isolation environments.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from importlib import metadata, util
from pathlib import Path

MIN_PYSIDE = (6, 10)
ANSI_COLOUR = re.compile(r"\x1b\[[0-9;]*m")
# shiboken prints this when it cannot find clang's own headers (stddef.h and friends).
NO_CLANG_HEADERS = "Unable to locate Clang's built-in include directory"


def fail(message: str) -> None:
    print(f"pyside_binding_generate: {message}", file=sys.stderr)
    sys.exit(1)


def _dist_version(*names: str) -> str | None:
    for name in names:
        try:
            return metadata.version(name)
        except metadata.PackageNotFoundError:
            continue
    return None


def locate() -> dict[str, str]:
    """Directories and the common version of the three wheels the build needs."""
    wanted = {
        "PySide6": ("PySide6-Essentials", "PySide6", "lib/cmake/PySide6"),
        "shiboken6": ("shiboken6", None, "lib/cmake/Shiboken6"),
        "shiboken6_generator": ("shiboken6-generator", None, "lib/cmake/Shiboken6Tools"),
    }
    found: dict[str, tuple[Path, str | None]] = {}
    for module, (dist, alt_dist, _) in wanted.items():
        spec = util.find_spec(module)
        if spec is None or not spec.submodule_search_locations:
            fail(
                f"{module} is not installed for {sys.executable}. The build needs "
                "PySide6-Essentials, shiboken6 and shiboken6-generator of one version."
            )
        names = (dist, alt_dist) if alt_dist else (dist,)
        found[module] = (Path(next(iter(spec.submodule_search_locations))), _dist_version(*names))
    versions = {module: version for module, (_, version) in found.items()}
    if len(set(versions.values())) != 1:
        listed = ", ".join(f"{module} {version}" for module, version in versions.items())
        fail(f"PySide6, shiboken6 and shiboken6-generator must have one version: {listed}")
    version = versions["PySide6"] or ""
    numbers = tuple(int(part) for part in re.findall(r"\d+", version)[:2])
    if numbers < MIN_PYSIDE:
        fail(f"PySide6 {version} has no CMake packages in its wheels; 6.10 or newer is needed")
    for module, (_, _, cmake_dir) in wanted.items():
        if not (found[module][0] / cmake_dir).is_dir():
            fail(f"{found[module][0] / cmake_dir} is missing (PySide6 {version})")
    return {
        "version": version,
        "pyside_dir": found["PySide6"][0].as_posix(),
        "shiboken_dir": found["shiboken6"][0].as_posix(),
        "generator_dir": found["shiboken6_generator"][0].as_posix(),
    }


def _snapshot(directory: Path) -> dict[str, str]:
    return {
        path.relative_to(directory).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(directory.rglob("*"))
        if path.is_file()
    }


def _normalise_warning(line: str, roots: list[str]) -> str:
    """Drop machine paths and line numbers, so two builds can be compared."""
    for root in roots:
        line = line.replace(root.rstrip("/") + "/", "")
    return re.sub(r":\d+(:\d+)?:", ":", line).strip()


def _warnings(log: str, roots: list[str]) -> tuple[list[str], str, str]:
    """shiboken's warnings ("qt.shiboken: (module) text" lines), its summary line and the
    version of its built-in clang."""
    warnings, summary, clang = set(), "", ""
    for line in ANSI_COLOUR.sub("", log).splitlines():
        if line.startswith("Done, "):
            summary = re.sub(r"^Done, \([^)]*\) \d+ms, ", "", line).strip()
        elif line.startswith("qt.shiboken:"):
            text = re.sub(r"^qt\.shiboken: \([^)]*\) ", "", line)
            if text.startswith("CLANG v"):
                clang = text.split()[1]
            else:
                warnings.add(_normalise_warning(text, roots))
    return sorted(warnings), summary, clang


def generate(config: dict) -> list[str]:
    """Run shiboken and the fix-ups; return the class wrapper names; write the info file."""
    output_dir = Path(config["output_dir"])
    package_dir = Path(config["package_dir"])
    info_file = Path(config["info_file"])
    log_file = info_file.with_name("shiboken.log")
    shutil.rmtree(package_dir, ignore_errors=True)
    output_dir.mkdir(parents=True, exist_ok=True)

    command = [
        config["shiboken"],
        *config["options"],
        f"--output-directory={output_dir}",
        "--include-paths=" + os.pathsep.join(config["include_paths"]),
        "--typesystem-paths=" + os.pathsep.join(config["typesystem_paths"]),
        config["header"],
        config["typesystem"],
    ]
    process = subprocess.run(command, capture_output=True, text=True, check=False)
    log = process.stdout + process.stderr
    log_file.write_text(" ".join(command) + "\n\n" + log, encoding="utf-8")
    if process.returncode != 0:
        hint = ""
        if "error while loading shared libraries" in log:
            hint = ("\nshiboken6 links libxslt and libxml2 from the system: dnf install libxslt, "
                    "apt install libxslt1.1")
        fail(f"shiboken6 failed for {config['package']} (log: {log_file}):\n{log}{hint}")
    if NO_CLANG_HEADERS in log:
        fail(
            "shiboken6 found no clang headers. Install clang (dnf install clang, apt install "
            "clang, Xcode command line tools) or set LLVM_INSTALL_DIR. Log: " + str(log_file)
        )
    module_wrapper = f"{config['module_lower']}_module_wrapper.cpp"
    if not (package_dir / module_wrapper).is_file():
        fail(f"shiboken6 wrote no {package_dir / module_wrapper}; is the typesystem package "
             f"{config['package']!r}? Log: {log_file}")

    fixups = []
    for script in config["fixups"]:
        before = _snapshot(package_dir)
        result = subprocess.run(
            [sys.executable, script, str(package_dir)], capture_output=True, text=True, check=False
        )
        if result.returncode != 0:
            fail(f"fix-up {script} failed:\n{result.stdout}{result.stderr}")
        after = _snapshot(package_dir)
        changed = sorted(name for name, digest in after.items() if before.get(name) != digest)
        fixups.append({"name": Path(script).stem, "changed_files": changed})

    wrappers = sorted(
        path.name[: -len("_wrapper.cpp")]
        for path in package_dir.glob("*_wrapper.cpp")
        if path.name != module_wrapper
    )
    roots = sorted(
        {*config["include_paths"], *config["typesystem_paths"], str(output_dir)},
        key=len,
        reverse=True,
    )
    warnings, summary, clang = _warnings(log, roots)
    info = {
        "package": config["package"],
        "module": config["module"],
        "kit_version": config["kit_version"],
        "pyside_version": config["pyside_version"],
        "qt_kit_version": config["qt_kit_version"],
        "kit_match": config["kit_match"],
        "qt_modules": config["qt_modules"],
        "compiler": f"{config['compiler']} {config['compiler_version']}",
        "shiboken_clang": clang,
        "wrappers": wrappers,
        "shiboken_summary": summary,
        "shiboken_warnings": warnings,
        "fixups": fixups,
    }
    info_file.write_text(json.dumps(info, indent=2) + "\n", encoding="utf-8")
    return wrappers


def check_wrappers(config: dict, wrappers: list[str]) -> None:
    """The compiled wrapper list must be what shiboken wrote: a missing one fails to link,
    an extra one would silently drop a class."""
    listed = Path(config["info_file"]).with_name("listed_wrappers.txt")
    if config["listed_at_configure"]:
        expected = listed.read_text(encoding="utf-8").split() if listed.is_file() else []
        hint = "re-run CMake: the wrapped headers changed since it listed the wrappers"
    else:
        expected = sorted(config["wrappers"])
        hint = "update WRAPPERS in pyside_add_binding()"
    missing = sorted(set(wrappers) - set(expected))
    extra = sorted(set(expected) - set(wrappers))
    if missing or extra:
        details = []
        if missing:
            details.append("generated but not compiled: " + " ".join(missing))
        if extra:
            details.append("compiled but not generated: " + " ".join(extra))
        fail(f"{config['package']}: {'; '.join(details)}; {hint}")


def main(argv: list[str]) -> None:
    if argv[:1] == ["locate"]:
        print(json.dumps(locate()))
        return
    if len(argv) != 2 or argv[0] not in ("list", "generate"):
        fail("usage: pyside_binding_generate.py locate | list <config> | generate <config>")
    config = json.loads(Path(argv[1]).read_text(encoding="utf-8"))
    wrappers = generate(config)
    if argv[0] == "list":
        Path(config["info_file"]).with_name("listed_wrappers.txt").write_text(
            "\n".join(wrappers) + "\n", encoding="utf-8"
        )
        print(";".join(wrappers))
    else:
        check_wrappers(config, wrappers)


if __name__ == "__main__":
    main(sys.argv[1:])
