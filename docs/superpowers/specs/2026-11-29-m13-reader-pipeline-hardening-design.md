# M13 Reader pipeline hardening

## Baseline and scope

M13 starts at `e252ad0` on `develop`. The audit found a retry loop, overwritten partial successes, stale results on reopening, premature image eviction, overlapping translation jobs, a blocked loading gate, and incorrect page attribution in batch logs.

## Design

- Each reader load has a chapter generation. The reducer and byte store validate the same identity before applying a result. Page generations continue to distinguish explicit retries.
- Automatic scheduling starts idle pages. A failed page keeps its original and can be retried explicitly. Navigation raises the priority of queued work using its existing page identities.
- Batch subscribers receive page-indexed progress. Per-page failures leave finished pages intact and allow later pages to run. The gate receives enough information to open with originals and any available translations.
- The active chapter keeps originals and renders under a bounded in-memory LRU with temporary backing for evicted bytes. Chapter switches and shutdown release that backing.
- Cancellation propagates from chapter switches and shutdown to the scheduler and AGY wait. Native detector and renderer calls cooperate between calls. The app executor can move past a canceled gate.
- Page-specific operations bind the matching page index and generation. Batch-wide operations use the shared job identity and page count.

The implementation follows the project's DTO, application, adapter, and MVI boundaries. Persistent translation cache identity remains the SHA-256 of the raw image.
