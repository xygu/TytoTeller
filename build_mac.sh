#!/usr/bin/env bash
# Build single-file TytoTeller for macOS (PyInstaller).
# Always uses .venv-pack/ (same lean flow as build_exe.ps1 on Windows).
#
# From repo root:
#   chmod +x build_mac.sh && ./build_mac.sh
#
# If python3 on PATH is not the one you want for venv creation:
#   TYTO_PYTHON=/Library/Frameworks/Python.framework/Versions/3.12/bin/python3 ./build_mac.sh

set -euo pipefail
root="$(cd "$(dirname "$0")" && pwd)"
cd "$root"

venv="$root/.venv-pack"
py="$venv/bin/python3"
creator="${TYTO_PYTHON:-python3}"

if [[ ! -x "$py" ]]; then
  if ! command -v "$creator" >/dev/null 2>&1; then
    echo "Not found: $creator (set TYTO_PYTHON to a Python 3.10+ binary)" >&2
    exit 1
  fi
  echo "Creating lean venv at .venv-pack (using $creator)..."
  "$creator" -m venv "$venv"
fi

echo "Using: $py"

"$py" -m pip install -U pip
"$py" -m pip install -r "$root/requirements-pack.txt"

# Drop layout/ONNX stack; TytoTeller uses pymupdf4llm legacy path (_tytoteller_import_hook.py).
echo "Trimming layout/ONNX stack from venv (smaller app)..."
"$py" -m pip uninstall -y \
  pymupdf-layout onnxruntime numpy networkx sympy pyyaml protobuf flatbuffers \
  coloredlogs humanfriendly pyreadline3 mpmath \
  2>/dev/null || true

"$py" -m PyInstaller --noconfirm --clean "$root/TytoTeller.spec"

echo ""
echo "Output: $root/dist/TytoTeller"
echo ""
echo "Note: Tk file dialog needs a Python build with Tcl/Tk (e.g. python.org installer)."
echo ""
