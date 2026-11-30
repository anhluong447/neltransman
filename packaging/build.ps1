# Build the portable Windows zip: dist\NelManTrans-<version>-win64.zip
# Usage (from repo root): powershell -ExecutionPolicy Bypass -File packaging\build.ps1
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

$python = Join-Path $root ".venv\Scripts\python.exe"
if (-not (Test-Path $python)) { throw "Missing .venv - run: uv venv .venv --python 3.12; uv pip install -e "".[dev]""" }
$version = & $python -c "import nelmantrans; print(nelmantrans.__version__)"

Remove-Item -Recurse -Force build, dist\NelManTrans -ErrorAction SilentlyContinue
& $python -m PyInstaller --noconfirm --clean --distpath dist --workpath build packaging\nelmantrans.spec
if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed ($LASTEXITCODE)" }

# Windowed exe has no console: use the exit code, keep data out of the real profile.
$checkDir = Join-Path ([System.IO.Path]::GetTempPath()) ("nelmantrans-selfcheck-" + [guid]::NewGuid())
$previousDataDir = $env:NELMANTRANS_DATA_DIR
$env:NELMANTRANS_DATA_DIR = $checkDir
try {
    $proc = Start-Process -FilePath "dist\NelManTrans\NelManTrans.exe" -ArgumentList "--self-check" -Wait -PassThru -WindowStyle Hidden
    if ($proc.ExitCode -ne 0) {
        Get-ChildItem -LiteralPath $checkDir -Filter "*.jsonl" -Recurse -ErrorAction SilentlyContinue |
            ForEach-Object { Get-Content -LiteralPath $_.FullName -Encoding UTF8 }
        throw "NelManTrans.exe --self-check failed (exit $($proc.ExitCode)). Logs: $checkDir"
    }
} finally {
    $env:NELMANTRANS_DATA_DIR = $previousDataDir
}
Remove-Item -Recurse -Force $checkDir -ErrorAction SilentlyContinue

$zip = "dist\NelManTrans-$version-win64.zip"
Remove-Item -Force $zip -ErrorAction SilentlyContinue
Compress-Archive -Path dist\NelManTrans -DestinationPath $zip -CompressionLevel Optimal
$size = [math]::Round((Get-Item $zip).Length / 1MB, 1)
Write-Host "Built $zip ($size MB)"
