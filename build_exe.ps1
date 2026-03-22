# Build single-file TytoTeller.exe (PyInstaller).
# Always uses .\.venv-pack\ (creates it if missing). Same lean flow as build_mac.sh.
# PyInstaller only bundles packages installed in the interpreter that runs it.

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $root

$venvPackRoot = Join-Path $root ".venv-pack"
$venvPackPy = Join-Path $venvPackRoot "Scripts\python.exe"

if (-not (Test-Path -LiteralPath $venvPackPy)) {
    Write-Host "Creating lean venv at .venv-pack ..."
    $made = $false
    if (Get-Command py -ErrorAction SilentlyContinue) {
        & py -3 -m venv $venvPackRoot 2>$null
        if (Test-Path -LiteralPath $venvPackPy) { $made = $true }
        if (-not $made) {
            & py -m venv $venvPackRoot
            if (Test-Path -LiteralPath $venvPackPy) { $made = $true }
        }
    }
    if (-not $made -and (Get-Command python -ErrorAction SilentlyContinue)) {
        & python -m venv $venvPackRoot
    }
    if (-not (Test-Path -LiteralPath $venvPackPy)) {
        Write-Error "Could not create .venv-pack. Install Python 3 and ensure the venv module is available."
    }
}

$py = $venvPackPy
Write-Host "Using: $py (lean .venv-pack)"

$reqPack = Join-Path $root "requirements-pack.txt"
& $py -m pip install -U pip
& $py -m pip install -r $reqPack

# Drop layout/ONNX and transitive deps; TytoTeller uses pymupdf4llm legacy path (_tytoteller_import_hook.py).
Write-Host "Trimming layout/ONNX stack from .venv-pack (smaller exe)..."
$trim = @(
    "pymupdf-layout", "onnxruntime", "numpy", "networkx", "sympy", "pyyaml",
    "protobuf", "flatbuffers", "coloredlogs", "humanfriendly", "pyreadline3", "mpmath"
)
& $py -m pip uninstall -y @trim 2>$null | Out-Null

& $py -m PyInstaller --noconfirm --clean TytoTeller.spec

Write-Host ""
Write-Host "Output: $root\dist\TytoTeller.exe"
Write-Host ""
