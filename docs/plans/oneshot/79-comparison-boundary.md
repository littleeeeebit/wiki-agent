# Step 79 — Prevent recycled credit across evidence changes

In the same build scope A failed the full suite. B recovered it and reached the last smoke stage under contract X. C retained the same test and startup successes, failed that same smoke stage under a changed comparison Y, and earned progress again. Filtering history by the new comparison hid B, leaving A's old failed tests as the reference. This is false progress.

The first observation after an incompatible contract change is a baseline, never renewed repair credit from an earlier weaker or incomplete trial. Do not reach behind an incompatible smoke, measurement or startup comparison to rediscover green tests. The next genuinely comparable recovery must still count once. Keep JUnit roster alignment from step 76 and proper failed-before-startup recovery. An intervening blocked, replayed or unobserved turn cannot erase a previously observed comparison. Reuse the shared comparison in pre-save retries, worker planning and recorded progress, with no new score, runtime checks, budget changes or implicit inference about the old host result.

Use the actual sequence above and one subsequent comparable gain in a single offline test. Keep the fix small. No oververification or reward hacking.
