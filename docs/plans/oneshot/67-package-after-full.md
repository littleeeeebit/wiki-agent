# Step 67 — Honor separate app packaging after the full test runner

A desktop plan declares app.build separately. The fast path runs it. An opted-in full producer gate successfully ran the pinned tests and went straight to startup, which rejected the missing output folder.

Use the existing package command and candidate-bound judge for a normal build whose full gate is exactly the test runner and whose app has a separate packaging command. Run it once after the successful gate and before startup and smoke. Share the existing fast path behavior where possible, including candidate identity and error handling. Keep the private full-test input out of packaging. Leave package suffixes, the verification-only review path, non-app tasks, and the pinned tests unchanged. No edits to the product runner, worktrees or measurement settings. Never rely on an old build folder.

## No oververification or reward hacking

Do not skip, duplicate or weaken tests, change exit codes, claim absent evidence or invent a replacement package. Use one focused offline case showing the host packages the same candidate once after the full gate. No extra verification, broad suite, downloads or live runs. Stop on success.
