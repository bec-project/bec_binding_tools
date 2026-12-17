"""bec_binding_tools: build, audit and test PySide6 (Shiboken6) binding wheels.

A binding repository lists `bec-binding-tools` in build-system.requires. The package gives it the
CMake module PySideBinding (pyside_add_binding()), the scikit-build-core metadata provider
bec_binding_tools.metadata and the `bbt` command.
"""

__version__ = "0.2.0"  # set by semantic-release from the commits
