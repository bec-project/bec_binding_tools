# bec_binding_tools

One build pipeline for PySide6 (Shiboken6) bindings of C++/Qt libraries. A binding repository describes
itself in `bindings.toml`, calls one CMake function, and gets the same wheel layout, audits, tests and CI as
every other binding. A new PySide6 release becomes a pull request that CI checks, instead of a manual edit of
CI files.

The kit is vendored, not installed: `bbt vendor --from <kit checkout>` copies it into a binding repository as
`build_support/` and `.github/workflows/bindings-*.yml`, and `build_support/KIT_VERSION` records the kit release
and the hash of every file. Change the kit here and vendor it again; `bbt vendor --check` (run by CI) reports
copies that were edited in place.

## What is in it

| File | Role |
|---|---|
| `build_support/PySideBinding.cmake` | `pyside_add_binding()`: runs shiboken, compiles the module, installs it with its libraries, data, stub and RPATHs into the wheel; `pyside_binding_subbuild_cache()` for libraries built with ExternalProject |
| `build_support/pyside_binding_generate.py` | finds the PySide6 wheels, runs shiboken and the fix-ups, writes `<module>.binding.json` (versions, wrappers, shiboken warnings, what each fix-up changed) |
| `build_support/pyside_binding_stubs.py` | writes `<module>.pyi` with PySide6's own stub generator |
| `build_support/pyside_binding_metadata.py` | scikit-build-core metadata provider: wheel version and requirements from `bindings.toml` and the PySide6 of the build |
| `build_support/bbt.py` | the command line: kit, build, sdist, audit, test, abi-check, report, check-updates, matrix, vendor |
| `build_support/fixups/` | shared fix-ups for shiboken output, run with `POST_GENERATE` |
| `build_support/workflows/` | `bindings-wheels.yml` (build, audit, test, publish) and `bindings-bump.yml` (daily PySide6 check) |
| `example/` | a small binding the kit's CI builds, audits and tests on Linux and macOS |

Everything is Python 3.11+ standard library and CMake 3.22+; builds and test environments use
[uv](https://docs.astral.sh/uv/).

## A binding repository

```
bindings.toml          what to build: versions, pin policy, platforms, tests, publishing
pyproject.toml         static; version and dependencies come from the metadata provider
CMakeLists.txt         include(build_support/PySideBinding.cmake), then pyside_add_binding()
build_support/         the vendored kit
.github/workflows/     the vendored workflows
```

`pyproject.toml`:

```toml
[build-system]
requires = ["scikit-build-core>=1.1"]
build-backend = "scikit_build_core.build"

[project]
name = "pyside6-qtermwidget"
dynamic = ["version", "dependencies"]
requires-python = ">=3.11"

[[tool.dynamic-metadata]]
provider = { path = "build_support", module = "pyside_binding_metadata" }

[tool.scikit-build]
wheel.py-api = "cp311"   # one abi3 wheel per platform
wheel.packages = []      # everything comes from the CMake install
```

`CMakeLists.txt`:

```cmake
include(build_support/PySideBinding.cmake)
find_package(Qt6 REQUIRED COMPONENTS Core Gui Widgets)
pyside_add_binding(pyside6_qtermwidget
    PACKAGE pyside6_qtermwidget  HEADER src/bindings.h  TYPESYSTEM src/typesystem.xml
    QT_MODULES Core Gui Widgets  LINK qtermwidget6  BUNDLE qtermwidget6  STUBS)
```

The arguments are documented at `pyside_add_binding()` in `PySideBinding.cmake`. Shiboken, libshiboken and
libpyside come from the CMake packages in the PySide6, shiboken6 and shiboken6-generator wheels (6.10 or newer);
the Qt kit (C++ headers) comes from `CMAKE_PREFIX_PATH`. At run time the module loads the Qt of the installed
PySide6 wheels, never the kit's.

### bindings.toml

```toml
[package]
name = "pyside6-qtermwidget"
version = "0.7"                  # wheels are 0.7.<PySide6 version>
pin = "minor"                    # or "patch"
pyside = ["PySide6-Essentials"]  # the PySide6 wheels the binding links; add "PySide6-Addons" if needed
requires = []                    # more runtime requirements

[qt]
versions = ["6.10.3", "6.11.0", "6.12.0"]  # PySide6 versions that get wheels
modules = ["Core", "Gui", "Widgets"]
tested-with = ["6.11.1", "6.12.1"]         # later patches the wheels are verified with

[platforms]
linux = ["x86_64"]
macos = ["arm64"]

[test]
command = "python -m pytest -q tests"
requires = ["pytest"]
pythons = ["3.11", "3.14"]

[publish]
target = "pypi"                  # or "github-release", "none"
```

### Pin policy

PySide6 promises binary compatibility only within a minor series, and only for public Qt API.

- `pin = "minor"` (public Qt API only, like QTermWidget): one wheel per series, built against the oldest patch
  you support, requiring `>=6.12.0,<6.13`. A later patch is added to `qt.tested-with`, and CI runs abi-check
  and the tests of the series' wheel with it instead of building a new one. The Qt kit only has to be of the
  same series (`PYSIDE_KIT_MATCH=minor`).
- `pin = "patch"` (private Qt API such as QRhi, like gigachart): one wheel per patch, requiring `==6.12.1`,
  built with a Qt kit of exactly that version.

## bbt

Run it from the binding repository: `python build_support/bbt.py <command>`.

| Command | What it does |
|---|---|
| `kit 6.12.0 [--conda \| --aqt \| --local \| --prefix DIR]` | finds or installs the Qt kit: `~/Qt/<version>`, aqtinstall or conda-forge, cached in `~/.cache/bbt` |
| `build 6.12.0 [--kit DIR] [--manylinux] [--out dist]` | builds the wheel with `uv build`; `--manylinux` builds in the manylinux_2_34 container with cibuildwheel |
| `sdist 6.12.0` | the sdist for one PySide6 version (building it pins that version) |
| `audit WHEEL...` | every linked library is in the wheel, in a required PySide6 wheel or a manylinux system library; requirements match what is linked; RPATHs stay in the wheel; only `PyInit_*` exported; glibc and macOS minimums; abi3audit; import in a clean venv with only the declared requirements |
| `test WHEEL... [--python ...] [--pyside ...]` | the `[test]` command in a fresh venv per Python and PySide6 version |
| `abi-check OLD NEW [--wheel WHEEL]` | can a wheel built for OLD run with NEW: PySide6's type index tables, libshiboken/libpyside sonames and the symbols the wheel uses |
| `report [OLD] NEW [--baseline pypi]` | Markdown: versions, shiboken warnings that came or went, fix-ups that changed nothing, requirement, tag and file changes, the `.pyi` diff |
| `check-updates [--write] [--summary FILE]` | PySide6 releases on PyPI that `bindings.toml` does not cover, sorted into "build" and "verify" |
| `matrix [--changed-from REF]` | the CI matrix; when only `qt.versions`/`qt.tested-with` changed since REF, only the new entries |
| `vendor --from KIT \| --check \| --stamp` | copy the kit in, check the copy, or (here) restamp `KIT_VERSION` |

## CI

`bindings-wheels.yml` runs on pushes to main, pull requests and dispatch: plan (vendor check, matrix), then per
version and platform build, audit, test, abi-check of the tested later patches and a report against the newest
published wheel, all in the job summary; sdists; on main, publishing with `skip-existing`.

`bindings-bump.yml` runs daily: `bbt check-updates --write`, then a pull request on `bindings/pyside-bump`. Pull
requests opened with `GITHUB_TOKEN` start no workflows, so it starts the wheels workflow on the branch itself.

## Releasing the kit

Change the files, bump `VERSION`, run `python build_support/bbt.py vendor --stamp` and commit `KIT_VERSION`
with them (the kit's CI fails if the stamp is stale). Then in each binding repository:
`python build_support/bbt.py vendor --from ../bec_binding_tools`.
