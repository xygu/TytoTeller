"""
Block `pymupdf.layout` so pymupdf4llm stays on the legacy PyMuPDF path (no ONNX layout).

Install before `import pymupdf4llm`. TytoTeller does not need the layout model; this shrinks
PyInstaller bundles and avoids pulling onnxruntime into the frozen app when combined with spec excludes.
"""

from __future__ import annotations

import importlib.util
import sys

_INSTALLED = False


class _RejectPymupdfLayoutLoader:
    def create_module(self, spec):  # noqa: D401
        return None

    def exec_module(self, module) -> None:
        raise ImportError("TytoTeller: pymupdf.layout disabled (lean build)")


class _RejectPymupdfLayoutFinder:
    def find_spec(self, fullname, path, target=None):
        if fullname == "pymupdf.layout" or fullname.startswith("pymupdf.layout."):
            return importlib.util.spec_from_loader(fullname, _RejectPymupdfLayoutLoader())
        return None


def install() -> None:
    global _INSTALLED
    if _INSTALLED:
        return
    sys.meta_path.insert(0, _RejectPymupdfLayoutFinder())
    _INSTALLED = True
