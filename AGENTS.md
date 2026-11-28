# NelManTrans — Project Engineering Rules

These rules are mandatory for every AI agent and contributor working in `D:\Shits\Prj\nelmantrans`.

## 1. Python Environment Isolation (STRICT)
- **NEVER** install packages into the global Python interpreter.
- **ALWAYS** use the project-local virtual environment at `D:\Shits\Prj\nelmantrans\.venv`.
- Run Python, pytest, and ruff strictly via:
  - `.venv\Scripts\python.exe`
  - `.venv\Scripts\pytest.exe`
  - `.venv\Scripts\ruff.exe`
  - `uv pip install --python .venv\Scripts\python.exe ...`

## 2. Clean Architecture + MVI Rules (STRICT)
Dependencies MUST point **inward only** (`composition` -> `presentation`/`infrastructure` -> `application` -> `domain`).
Automated AST boundary enforcement lives in `tests/unit/test_architecture_boundaries.py` and **MUST** pass on every milestone.

### Layer Responsibilities & Import Boundaries

1. **`src/nelmantrans/domain/`**
   - Contains: Immutable entities/value objects (`@dataclass(frozen=True)`), domain enums, domain exceptions, `Protocol` ports, and pure domain algorithms (e.g. manga right-to-left reading-order sorting, glossary delta merge rules).
   - **FORBIDDEN imports:** `application`, `infrastructure`, `presentation`, `composition`, `PySide6`, `cv2`, `onnxruntime`, `PIL`, `fastapi`, `aiohttp`, `sqlite3`, `subprocess`.

2. **`src/nelmantrans/application/`**
   - Contains: Use cases (`TranslatePageUseCase`, `RetranslatePageUseCase`, etc.), DTOs, chapter/glossary coordination, prefetch scheduler orchestration.
   - Allowed imports: Python stdlib + `nelmantrans.domain`.
   - **FORBIDDEN imports:** `infrastructure`, `presentation`, `composition`, `PySide6`, `cv2`, `onnxruntime`, `fastapi`, `aiohttp`.

3. **`src/nelmantrans/infrastructure/`**
   - Contains: Concrete adapters implementing `domain.ports` (`agy` CLI/SDK translator adapter, `comic-text-detector` ONNX detector, OpenCV/Pillow renderer, SQLite repositories, local HTTP MangaDex bridge).
   - Allowed imports: `nelmantrans.domain`, `nelmantrans.application` (DTOs only if needed), third-party libraries.
   - **FORBIDDEN imports:** `presentation`, `composition`, `PySide6`.

4. **`src/nelmantrans/presentation/` (Strict MVI — Model-View-Intent)**
   - Every UI screen/feature MUST follow unidirectional MVI data flow:
     - `intents.py`: Immutable `Intent` dataclasses representing every user/system action.
     - `state.py`: Single immutable `State` (`@dataclass(frozen=True)`) representing the entire UI state.
     - `effects.py`: Immutable one-shot `Effect` dataclasses (toasts, error banners, async work triggers).
     - `reducer.py`: Pure deterministic function `reduce(state, intent) -> tuple[State, tuple[Effect, ...]]` with zero I/O and zero Qt dependency.
     - `store.py` / `mvi.py`: `Store` holding current `State`, running `reduce`, notifying subscribers, and executing effects via injected Application use cases.
     - `views/`: Thin PySide6 widgets that ONLY render `State` and dispatch `Intent`s. Zero business logic, zero direct DB/ONNX/CLI calls.
   - **FORBIDDEN imports in `presentation`:** `infrastructure`, `composition`, `cv2`, `onnxruntime`, `sqlite3`, `subprocess`.

5. **`src/nelmantrans/composition/`**
   - The **ONLY** layer allowed to import concrete `infrastructure` adapters and wire them into `application` use cases and `presentation` MVI stores (`container.py`, `main.py`).

## 3. Milestone, Branching & Testing Discipline (STRICT)
- **Per-Milestone Git Branching (`M<n>`):**
  - Each milestone is identified as `M0`, `M1`, `M2`, ... (`M0` is the baseline currently on `develop`; `main` holds release-only code).
  - Starting from `M1` onward, **EVERY milestone MUST be developed on its own dedicated branch cut from `develop`** using the naming convention `m<n>-<slug>` (e.g., `m1-agy-translator`, `m2-detector-som`).
  - **NEVER** commit milestone implementation work directly to `develop` or `main`.
  - **Frequent Feature Commits & Pushes:** Inside a milestone branch `m<n>-<slug>`, commit and push frequently after completing each discrete feature/sub-task (`feat(...)`, `test(...)`, `fix(...)`) so progress is incremental, reviewable, and safely backed up on `origin`.
  - **PR / Merge Request Workflow (M3+):** Once all checklist items, exit criteria, tests/lint, and the Post-Milestone Brainstorm Checkpoint are complete on `m<n>-<slug>`:
    1. Push all commits to `origin/m<n>-<slug>`.
    2. Open a Pull Request (MR) into `develop` with a full descriptive title (e.g., `feat(m3): Adaptive Vietnamese renderer and SQLite WAL storage`) and structured summary (changes, brainstorm findings, test results).
    3. Merge into `develop` via the PR (`gh pr merge`) once checks pass — never silently merge locally without an MR unless `gh` is unavailable and the user approves a local `--no-ff` merge.
- **Post-Milestone Brainstorm & Verification Checkpoint:**
  - After finishing each milestone `M<n>` and passing its test suite, pause to run an explicit **Brainstorm & Audit Checkpoint** before merging into `develop`:
    1. Re-verify Clean Architecture + MVI boundaries, edge cases, and real/interactive smoke behavior.
    2. Identify any flaws, UX friction, performance bottlenecks, or spec adjustments discovered during `M<n>`.
    3. Update `docs/PLAN.md` (and `AGENTS.md` if needed) with findings/adjustments for `M<n+1>` before cutting the next branch.
- **Testing & Quality Gates:**
  - Every milestone MUST include automated tests covering new domain logic, MVI reducers/stores, adapter contracts, and integration/interactive smoke checks.
  - Do not bypass, skip, or weaken `tests/unit/test_architecture_boundaries.py`.
  - Before merging any milestone branch or reporting it complete, run `.venv\Scripts\pytest.exe -v` and `.venv\Scripts\ruff.exe check src tests benchmarks` and confirm zero errors.

## 4. Manga Translation Domain Guardrails
- Validate `agy` outputs against `schemas/manga_page_translation.schema.json` and provide a graceful fallback when output is malformed.
- Merge `glossary_updates` incrementally (delta merge); never wipe existing series glossary terms on a single-page failure.
- Cache translations keyed by `sha256` of raw image bytes; always support instant original-image display and Space-key peek toggle.
