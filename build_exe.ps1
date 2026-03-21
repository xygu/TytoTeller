# Build single-file PDFAccessibleHtml.exe (PyInstaller + PyMuPDF).
# Requires: project venv at .\pdfreader\ with pymupdf + pyinstaller installed.

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $root

$py = Join-Path $root "pdfreader\Scripts\python.exe"
if (-not (Test-Path $py)) {
    Write-Error "Venv not found: $py — create venv and: pip install -r requirements.txt pyinstaller"
}

& $py -m pip install -q pyinstaller
& $py -m PyInstaller --noconfirm --clean PDFAccessibleHtml.spec

Write-Host ""
Write-Host "Output: $root\dist\PDFAccessibleHtml.exe"
Write-Host ""
Write-Host "Associate .pdf with this exe (Windows 11 / 10):"
Write-Host "  Settings -> Apps -> Default apps -> Choose defaults by file type -> .pdf -> PDFAccessibleHtml.exe"
Write-Host "Or right-click a .pdf -> Open with -> Choose another app -> PDFAccessibleHtml.exe -> Always."
Write-Host "Double-clicking a PDF will export HTML to a temp folder and open it in your default browser."
Write-Host ""
