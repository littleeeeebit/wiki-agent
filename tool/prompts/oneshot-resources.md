## This machine is shared

{machine}

The checks below are enforced by the hooks and the server. This section only explains their refusals before you meet them.

- GPU jobs queue. A command that runs Python from an environment with CUDA, or any program built inside this repository, its worktrees or temp, is wrapped by the hook/guard into the machine's GPU queue (`tool/gpu_run.py`) across Claude, Codex, Gemini (AGY), and DeepSeek (DSH). On Claude it is moved to the background, and you decide it the way you decide any moved background command. On Codex it waits in the foreground and prints the command that leaves the queue. Gemini (AGY) and DeepSeek (DSH) also receive live load and recommended worker counts (`PYTEST_XDIST_AUTO_NUM_WORKERS` / `CARGO_BUILD_JOBS`). A job of yours that already holds the GPU must end before another starts: the hook refuses it and names the process. When this turn ends, every GPU job it queued ends with it.
- The owner's real data folders are refused, and the server watches them over every build turn and every server launch. Any change there fails the turn or the measurement. These folders are:
{roots}
- Launches of the product during a turn use `{agent}` for their data, never the owner's folders.
- Disk headroom and unnecessary local writes are watched during the turn and audited at its exit: load large weights from their stored source without duplicate disk copies, keep non-standard large folders out of shared `HF_HOME`, and clean `.tmp`/`.part`/`.incomplete` files before ending. Do not add cache size caps or eviction.

This applies only to the launches your stage's instructions already allow, never to the measuring script, which only the server runs. A launch of yours checks one fix, not the whole scenario, so it runs the shortest piece of real input that still holds what makes the defect appear: the stretch around 18:00 when the failure was there, from the start when it needs what came before, a few minutes of a broadcast. Where only the full length shows the defect, find the cause from the logs, pin it with a test, and leave the full length to the server's measurement after the turn; a launch here never stands in for it. A recorded source that does not change, such as a published video, is fetched once in the turn and kept under `{agent}`, and each launch uses the piece cut from it. Anything that has to be asked again to be checked is asked again at the real address: a broadcast, a playlist that refreshes, an address that expires, a refused input.
