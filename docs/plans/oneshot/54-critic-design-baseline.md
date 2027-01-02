# Step 54 — Distinguish accepted design from implementation edits

The preliminary critic rejected an owner-approved design change as an unauthorized edit by the builder. The cumulative comparison included the server's design commit. Simply starting at the latest test pin would also discard earlier implementation edits that still need review.

Keep full static safety checks and the existing comparison anchor policy. For the existing model review, omit a server-owned design file from the implementation patch only when the recorded design commit is on the applicable slice ancestry and the candidate still has exactly that committed file. Keep real changes before and after the design commit, including any later changes to design files. Missing or unverifiable baselines keep the original view. Never trust a worker-supplied baseline. Apply this before clipping. Use the existing scope budget to prioritize owner-revised requirements when present.

## No oververification or reward hacking

No directory-wide exemption, weaker static checks, additional calls, rerunning successful checks or bypassing findings on implementation changes. One offline case with an earlier implementation edit, an approved design change and a later edit suffices. Stop on success.
