#!/usr/bin/env python3
"""Write the .pyi stub of an installed binding module (install step of pyside_add_binding).

Runs with the build interpreter against the module in the install tree. The PySide6 modules
the binding uses are imported first, so the module's Qt, libpyside and libshiboken
dependencies resolve to the libraries already loaded, wherever its RPATH points.

Part of bec_binding_tools.
"""

from __future__ import annotations

import argparse
import importlib
import logging
import os
import sys
from pathlib import Path
from types import SimpleNamespace


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--package", required=True, help="typesystem package, e.g. pkg.Native")
    parser.add_argument("--dir", required=True, type=Path, help="installed module directory")
    parser.add_argument("--preload", default="", help="Qt modules to import first: Core,Gui")
    args = parser.parse_args()

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    for qt_module in filter(None, args.preload.split(",")):
        importlib.import_module(f"PySide6.Qt{qt_module}")

    # pkg.Native lives in <dir> = <root>/pkg: import it from <root> under its full name.
    root = args.dir
    for _ in range(args.package.count(".")):
        root = root.parent
    sys.path.insert(0, str(root))

    try:
        from PySide6.support.signature.lib.pyi_generator import generate_pyi
    except ImportError:  # older layouts expose it only through shiboken's support package
        import shiboken6  # noqa: F401  (registers shibokensupport)
        from shibokensupport.signature.lib.pyi_generator import generate_pyi

    logging.basicConfig(level=logging.WARNING)
    options = SimpleNamespace(
        quiet=True,
        outpath=str(args.dir),
        sys_path=None,
        feature=[],
        modules=[args.package],
        _pyside_call=True,
        is_ci=False,
        logger=logging.getLogger("bec_binding_tools.stubs"),
    )
    generate_pyi(args.package, str(args.dir), options)

    module = args.package.rsplit(".", 1)[-1]
    if not (args.dir / f"{module}.pyi").is_file():
        sys.exit(f"bec_binding_tools.stubs: no {args.dir / (module + '.pyi')} was written")


if __name__ == "__main__":
    main()
