# M13 implementation and verification plan

Base `develop@e252ad0`. Work on `m13-reader-pipeline-hardening`, with regression tests before each change, reviewable commits, and the post-milestone checkpoint in `docs/PLAN.md`.

## Reader state and storage

- [x] A warning-only result reaches ERROR without scheduling a retry.
- [x] Retranslate starts one higher-generation job after ERROR.
- [x] A stale success and failure are ignored after a same-ID chapter reopen.
- [x] A stale success cannot replace visible rendered bytes, including generation-zero box edits.
- [x] Originals survive eviction and individual images larger than the memory budget.
- [x] Reloading, leaving the reader, and shutdown release prior chapter bytes.
- [x] Existing Space peek and translated image rendering still pass UI tests.
- [x] Space peek reuses the decoded render until a new page result arrives.

## Scheduler and batch

- [x] Navigation emits promotion of queued work with no overlapping batch.
- [x] Promotion preserves the Future and puts queued work ahead of prefetch.
- [x] Deduplicated subscribers see each completed page once, including prior progress.
- [x] Page index and chapter and page generations participate in deduplication.
- [x] A late batch error leaves an already delivered page READY.
- [x] A bad page during preparation or rendering leaves later pages independently usable.
- [x] A failed page stage logs its own index and generation with the shared job ID.
- [x] Cancellation stops queued work and signals running work.
- [x] Cancel and reopen while the gate is running preserve the new chapter request.
- [x] Canceling an AGY turn releases the worker without retrying the turn.
- [x] A blocked AGY stdin honors both cancellation and the turn deadline.
- [x] An AGY single-page fallback failure preserves valid batch results.

## Exit checks

- [x] Run the focused regression tests and the complete pytest suite using the project venv.
- [x] Run Ruff over `src tests benchmarks` and verify the architecture boundaries.
- [x] Verify the real ONNX detector and sample page in integration tests.
- [ ] Verify live MangaDex and AGY. Live MangaDex hit Windows socket error 10013, and AGY production was unavailable in this session.
- [x] Review the diff and record the post-milestone audit in `docs/PLAN.md`.
- [ ] Push the milestone branch and open the PR into `develop`. GitHub port 443 was unreachable.
