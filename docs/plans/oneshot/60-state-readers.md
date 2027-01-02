# Step 60 — Let live state writers publish while the host observes progress

A desktop launch failed in atomic replacement of a task snapshot on Windows. The host readiness path already uses common.file_lock.shared_reader. The live chapter view also reads the same state through oneshot_chapter_engine.document using ordinary reads. A concurrent reader is a possible contributor. Do not claim an identified lock owner.

Make live task snapshot reading consistent at the shared reader boundary. Use the existing shared_reader for the relevant host file reads, release the file before JSON parsing or other processing, and preserve strict validation, bounded size, path safety, error handling and support for partial startup. Keep archived evidence behavior intact. No changes to the product or state schema. Never skip a failed state, promote stale data to ready, or clear a file to avoid a conflict. Shared access reduces contention but does not guarantee Windows replacement.

## No oververification or reward hacking

No new polling or timing experiments, broad retries, changes to pass criteria, manufactured logs, new app launches or repeated green checks. One focused offline case that proves shared access and release before parsing is sufficient. Stop on success.
