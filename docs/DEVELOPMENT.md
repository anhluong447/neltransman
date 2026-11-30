# NelManTrans — Developer Notes

End-user install and usage live in the [README](../README.md). Engineering rules (Clean
Architecture + MVI boundaries, branching, quality gates) live in [AGENTS.md](../AGENTS.md).

## Environment

```powershell
uv venv .venv --python 3.12
uv pip install --python .\.venv\Scripts\python.exe -e ".[dev]"
.\.venv\Scripts\nelmantrans.exe --log-level DEBUG
```

Never install into the global interpreter; always use `.venv`.

## Configuration

### Gemini keys (`.env`)

Users normally paste keys in the first-run dialog / **Settings → Dịch → Nhập key…**. The app
writes `GEMINI_API_KEYS` into the `.env` it loaded, otherwise `<data_dir>\.env`, keeping every
other line. Lookup order when loading:

1. OS environment variables (`GEMINI_API_KEYS` or `GEMINI_API_KEY`) — override any file.
2. `<repo>\.env` when running from a checkout.
3. `<data_dir>\.env`.

Supported variables (see `.env.example`):

| Variable | Purpose |
| :--- | :--- |
| `GEMINI_API_KEYS` | Comma-separated keys; rotated on `429` / `401` / `403` |
| `GEMINI_MODELS` | Model priority list, first is tried first |
| `GEMINI_ACTIVE_KEY_INDEX` | Starting key index |
| `GEMINI_BASE_URL` | OpenAI-compatible Gemini endpoint |

Keys are never stored in SQLite, AppState or logs (only masked previews / counts).

### Paths

| Variable | Default |
| :--- | :--- |
| `NELMANTRANS_MODEL_PATH` | `<repo>\models\comictextdetector.pt.onnx` in a checkout, else `<data_dir>\models\…` |
| `NELMANTRANS_DATA_DIR` | `<repo>\data` in a checkout, else `%LOCALAPPDATA%\NelManTrans` (Windows) / `~/.local/share/nelmantrans` |

The data dir holds the SQLite DB (schema migrated in place via `PRAGMA user_version`), cover
cache, work files and diagnostics logs.

### Translation backends

- `ocr_gemini_api` (default): Chrome Lens OCR + Gemini API text translation with key/model
  rotation and 1/3/5-page text batching.
- `agy_cli` (advanced, opt-in): persistent `agy` stream-json workers. Nothing is bundled for it;
  the app only checks `shutil.which("agy")` and warns when this backend is selected without it.

## Diagnostics

Logs are JSONL UTF-8 under `<data_dir>\logs` (override with `--log-dir`). Each session keeps up
to four 5 MiB files; closed sessions older than seven days are pruned at startup. Recorded
context is allow-listed in `infrastructure/diagnostics/records.py` — images, prompts, manga
data, tokens and full URLs are never written.

## Tests, lint, build

```powershell
Remove-Item Env:PYTHONIOENCODING, Env:PYTHONUTF8 -ErrorAction SilentlyContinue
$env:QT_QPA_PLATFORM = 'offscreen'

.\.venv\Scripts\ruff.exe check src tests benchmarks
.\.venv\Scripts\pytest.exe -v
uv build --wheel --python .\.venv\Scripts\python.exe
```

Live smoke tests (real Gemini / catalog network) are skipped unless `NELMANTRANS_LIVE_TEST=1`.
For readable offscreen screenshots set `$env:QT_QPA_FONTDIR = 'C:\Windows\Fonts'`.

Known flake: `tests/ui/test_full_ui_interactions.py::test_full_ui_interactions_across_all_screens`
fails intermittently offscreen at the hover-wake step (synthetic `MouseMove` to a child widget
without mouse tracking).

## Portable Windows build & release

Build the standalone onedir Windows zip locally (requires dev dependencies installed in `.venv`):

```powershell
powershell -ExecutionPolicy Bypass -File packaging\build.ps1
```

The script runs PyInstaller (`packaging\nelmantrans.spec`), verifies the frozen binary headlessly
with `dist\NelManTrans\NelManTrans.exe --self-check`, and archives `dist\NelManTrans-<version>-win64.zip`.
The ONNX text-detector model is intentionally excluded from the zip and downloaded on first run
with SHA-256 verification.

### Cutting a GitHub Release

1. Update version in `pyproject.toml` and `src/nelmantrans/__init__.py` so `nelmantrans.__version__`
   matches the target release version (`X.Y.Z`).
2. Tag and push:
   ```powershell
   git tag vX.Y.Z
   git push origin vX.Y.Z
   ```
3. `.github/workflows/release.yml` validates the tag matches `nelmantrans.__version__`, runs
   `ruff` + `pytest`, builds the portable zip via `packaging\build.ps1`, uploads the zip artifact,
   and publishes the GitHub Release automatically. To test a build without publishing a Release,
   trigger the workflow manually via `workflow_dispatch`.
