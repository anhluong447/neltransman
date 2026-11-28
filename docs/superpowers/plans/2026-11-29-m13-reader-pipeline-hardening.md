# M13 implementation and verification plan

Base `develop@e252ad0`. Work on `m13-reader-pipeline-hardening`, with regression tests before each change, reviewable commits, and the post-milestone checkpoint in `docs/PLAN.md`.

## Reader state and storage

- [ ] A warning-only result reaches ERROR without scheduling a retry.
- [ ] Retranslate starts one higher-generation job after ERROR.
- [ ] A stale success and failure are ignored after a same-ID chapter reopen.
- [ ] A stale success cannot replace visible rendered bytes.
- [ ] Originals survive eviction and individual images larger than the memory budget.
- [ ] Reloading and closing release prior chapter bytes.
- [ ] Existing Space peek and translated image rendering still pass UI tests.

## Scheduler and batch

- [ ] Navigation emits promotion of queued work with no overlapping batch.
- [ ] Promotion preserves the Future and puts queued work ahead of prefetch.
- [ ] Deduplicated subscribers see each completed page once, including prior progress.
- [ ] Page index and chapter and page generations participate in deduplication.
- [ ] A late batch error leaves an already delivered page READY.
- [ ] A bad page during preparation or rendering leaves later pages independently usable.
- [ ] A failed page stage logs its own index and generation with the shared job ID.
- [ ] Cancellation stops queued work and signals running work.
- [ ] Cancel and reopen while the gate is running preserve the new chapter request.
- [ ] Canceling an AGY turn releases the worker without retrying the turn.

## Exit checks

- [ ] Run the focused regression tests and the complete pytest suite using the project venv.
- [ ] Run Ruff over `src tests benchmarks` and verify the architecture boundaries.
- [ ] Verify real fixtures and record which live dependencies the environment can reach.
- [ ] Review the diff, document the post-milestone audit, and follow the branch and PR workflow.
