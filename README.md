# bec_binding_tools

One build pipeline for PySide6 (Shiboken6) bindings of C++/Qt libraries. A binding repository describes
itself in `bindings.toml`, calls one CMake function, and gets the same wheel layout, audits, tests and CI as
every other binding. A new PySide6 release becomes a pull request that CI checks, instead of a manual edit of
CI files.

The kit is a Python package, `bec-binding-tools` on PyPI, and two reusable GitHub workflows. A binding
repository lists the package in `build-system.requires` and calls the workflows; it holds no copy of the kit.

## What is in it

The package `bec_binding_tools` (in `src/`):

| File | Role |
|---|---|
| `cmake/PySideBinding.cmake` | `pyside_add_binding()`: runs shiboken, compiles the module, installs it with its libraries, data, stub and RPATHs into the wheel; `pyside_binding_subbuild_cache()` for libraries built with ExternalProject |
| `generate.py` | finds the PySide6 wheels, runs shiboken and the fix-ups, writes `<module>.binding.json` (versions, wrappers, shiboken warnings, what each fix-up changed) |
| `stubs.py` | writes `<module>.pyi` with PySide6's own stub generator |
| `metadata.py` | scikit-build-core metadata provider: wheel version and requirements from `bindings.toml` and the PySide6 of the build |
| `bbt.py` | the `bbt` command: kit, build, sdist, audit, test, abi-check, report, check-updates, matrix |
| `fixups/` | shared fix-ups for shiboken output, run with `POST_GENERATE` |
| `.github/workflows/wheels.yml`, `bump.yml` | reusable workflows: build, audit and test; the daily PySide6 check |
| `example/` | a small binding the kit's CI builds, audits and tests on Linux and macOS |

Everything is Python 3.11+ standard library and CMake 3.22+; builds and test environments use
[uv](https://docs.astral.sh/uv/).

## A binding repository

```
bindings.toml          what to build: versions, pin policy, platforms, tests, publishing
pyproject.toml         static; requires bec-binding-tools; version and dependencies from its provider
CMakeLists.txt         include(PySideBinding), then pyside_add_binding()
.github/workflows/     two short callers of the kit's workflows
```

`pyproject.toml`:

```toml
[build-system]
requires = ["scikit-build-core>=1.2", "bec-binding-tools~=0.2.0"]
build-backend = "scikit_build_core.build"

[project]
name = "pyside6-qtermwidget"
dynamic = ["version", "dependencies"]
requires-python = ">=3.11"

[[tool.dynamic-metadata]]
provider = "bec-binding-tools"

[tool.scikit-build]
wheel.py-api = "cp311"   # one abi3 wheel per platform
wheel.packages = []      # everything comes from the CMake install
```

`CMakeLists.txt`:

```cmake
include(PySideBinding)   # scikit-build-core finds it in the bec-binding-tools package
find_package(Qt6 REQUIRED COMPONENTS Core Gui Widgets)
pyside_add_binding(pyside6_qtermwidget
    PACKAGE pyside6_qtermwidget  HEADER src/bindings.h  TYPESYSTEM src/typesystem.xml
    QT_MODULES Core Gui Widgets  LINK qtermwidget6  BUNDLE qtermwidget6  STUBS)
```

The arguments are documented at `pyside_add_binding()` in `cmake/PySideBinding.cmake`. Shiboken, libshiboken and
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
aqt-modules = []                           # extra Qt modules for aqt kits, e.g. "qtcanvaspainter>=6.12"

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

`pip install bec-binding-tools` (or `uvx --from bec-binding-tools bbt <command>`), then run `bbt <command>` in the
binding repository.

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

## CI

The binding repository calls the kit's workflows at the tag of the kit version it requires:

`.github/workflows/wheels.yml`:

```yaml
name: Wheels
on:
  push:
    branches: [main]
  pull_request:
  workflow_dispatch:  # the bump workflow starts it on its branch
concurrency:
  group: ${{ github.workflow }}-${{ github.ref }}
  cancel-in-progress: ${{ github.event_name != 'push' }}
permissions:
  contents: read
jobs:
  wheels:
    uses: bec-project/bec_binding_tools/.github/workflows/wheels.yml@v0.2.0
    # with private submodules, pass a token that can read them:
    # secrets:
    #   checkout-token: ${{ secrets.GH_READ_TOKEN }}
  publish:  # in the binding repo, with its CI_PYPI_TOKEN secret, as in the other BEC repositories
    needs: wheels
    if: github.event_name == 'push' && needs.wheels.outputs.built == 'true'
    runs-on: ubuntu-24.04
    steps:
      - uses: actions/download-artifact@v8
        with:
          path: dist
          merge-multiple: true
      - uses: pypa/gh-action-pypi-publish@release/v1
        with:
          password: ${{ secrets.CI_PYPI_TOKEN }}
          attestations: false
          skip-existing: true
```

`.github/workflows/bump.yml`:

```yaml
name: PySide6 bump
on:
  schedule:
    - cron: "17 5 * * *"
  workflow_dispatch:
permissions:
  contents: write
  pull-requests: write
  actions: write
jobs:
  bump:
    uses: bec-project/bec_binding_tools/.github/workflows/bump.yml@v0.2.0
```

`wheels.yml` plans the matrix, then per version and platform builds, audits, tests, runs abi-check against the
tested later patches and reports against the newest published wheel, all in the job summary, and uploads the
wheels and sdists as artifacts. Publishing stays in the binding repository (PyPI, a GitHub release, or
nothing for a private binding).

`bump.yml` runs `bbt check-updates --write` and opens a pull request on `bindings/pyside-bump`. Pull requests
opened with `GITHUB_TOKEN` start no workflows, so it starts the binding's `wheels.yml` on the branch itself.

## Releasing the kit

As in the other BEC repositories: every push to `main` runs python-semantic-release
(`.github/workflows/semantic_release.yml`). It derives the version from the Conventional Commits since the last
tag (`feat` minor, `fix`/`perf` patch; before 1.0 a breaking change raises the minor version), commits it to
`src/bec_binding_tools/__init__.py`, tags `v<version>`, makes a GitHub release and uploads to PyPI with the
`CI_PYPI_TOKEN` secret; it pushes with the `CI_DEPLOY_SSH_KEY` deploy key.

Bindings pick up patch releases through `~=0.2.0`; a new minor release is a change of that requirement and of
the workflow tag in each binding.
