---
scope: craft
severity: landmine
repeat: rule
triggers: ["safetensors|checkpoint.*cach|체크포인트.*캐시", "FP8|quantiz|양자화", "weight.*load.*speed|가중치.*로딩|가중치.*속도", "duplicat.*weight|가중치.*(복제|중복|사본)"]
slots: []
sources: []
sources_withheld: true
links: [gate-the-exit-not-the-callers, results-stay-off-git]
---

# Load large weights from their stored source

Rule. Load already-stored large checkpoints directly from their source files on
the same volume. Do not persist verbatim or nearly identical weight copies on
the same volume to speed up loading, or create non-standard large cache folders
under shared `HF_HOME`. Keep key remapping, view slicing and slab pinning in
memory against the source file. One-time staging from slow storage (such as an
HDD) onto an owner-specified fast runtime volume (such as an NVMe SSD) is
allowed when headroom permits; once staged there, reuse the staged copy without
re-copying or falling back to HDD. Remove temporary `.tmp`, `.part` and
`.incomplete` files on every exit. Do not add cache size caps or eviction:
legitimate downloaded models may occupy hundreds of gigabytes. Gate new
same-volume duplicate writes and leftover temporary files at the turn and
measurement exits, and stop runaway local writes inside watched roots or
falling disk headroom while the producer is still running.

| Do | Do not |
| --- | --- |
| Load the original checkpoint and transform its views in memory | Save an already-FP8 checkpoint again as a same-volume loading cache |
| Stage once from slow HDD to an owner-specified SSD runtime path and reuse it | Keep streaming large weights directly off HDD when SSD headroom allows staging |
| Use standard HF model blobs and snapshots | Populate shared `HF_HOME/converted-weights/` with checkpoint copies |
| Clean unfinished output on every exit | Leave huge `.tmp` or `.incomplete` files after failure |
| Stop unnecessary writes and keep a free-space floor | Cap the legitimate cache size or evict downloaded models |

Why. An `ad-video-maker` run copied already-FP8 20.17 GB H3 transformers and
7.12 GB Qwen weights into `converted-weights/`. It wrote about 53 GB while
downloading zero bytes and left only 34 GB free on the system SSD. A new name
or a nearly equal tensor layout does not make that second disk copy necessary.
A cache ceiling would discard legitimate models without fixing the duplicate
producer. The runtime watch and the exit audit implement the objective checks;
the backend review checks why a new weight-writing path needs to exist.
