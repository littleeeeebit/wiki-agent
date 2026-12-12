## In-episode ad inspection

For M10, declare `{"evaluation":{"target":"video","inspection":"ad"}}`
on each of packaged_food, game, prepared_food, franchise and cosmetics in
that order. Declare watch.reference and watch.output. The server supplies
the measuring command with JSON in `ONESHOT_INSPECTION` for the current
commit, build_id, executable_sha256 (desktop), run_id and scenario_id.
Persist these before generation. Forward the IDs to M10 and use the actual
commit and executable hash in its build_identity along with the contract version.

1. Keep the command running. For each round N atomically publish UTF-8
   `{out}/inspect-N.json` by renaming a temporary file. Copy all fields
   from ONESHOT_INSPECTION at the top level and add the following fields.
   - `round_id` is the string `"1"` or `"2"`.
   - `display_ko` is only the public translated plan. Put answers separately
     in `expected` with campaign_brief, ordered cut_ids, story_plan_en,
     allowed_facts and excluded_claims.
   - `reference`, `text_free`, and `final` are each
     `{"path":"unique-name.ext","sha256":"lowercase hex"}`. Use a photo
     and the two full videos. `sources` is an array of 1–12 such objects,
     one per original cut used. Copy regular files directly under {out}
     with distinct ASCII alphanumeric, underscore or hyphen stems. Use
     fresh video names per round, up to 720 frames per file.
2. Wait for `{out}/inspection-N.json`. Check error, IDs and request_sha256.
   Pass its stage_comparisons and the unchanged sealed-N.json bytes to M10
   in this same run. Compare the sealed reconstruction with the original
   including events, causes and direction. Preserve mismatches, infeasibility,
   frame observations and defects. Never synthesize missing reviews.
3. Only packaged_food runs round 2. After receiving round 1, use its diagnosis
   for replan, regenerate_keyframe, revise_motion and revise_edit. Include
   the four repair_actions in inspect-2.json, each with action, operation_id
   (use the ID from the first response's repair_ids[action] when starting
   that action), diagnosis and diagnosis_sha256 (SHA-256 of the exact
   inspection-1.json bytes). Keep run, photo and brief unchanged. Inspect
   the regenerated outputs. Every other episode ends after round 1.
4. Publish the last inspected final video and photo unchanged at their watch
   paths. Keep all requests, targets, seals and responses intact until tests
   finish. Put `inspection_sha256` (SHA-256 of the last inspection-N.json
   bytes) in report.json alongside metrics after M10 incorporates the
   results. The server checks these bindings before invoking T11 or T14–T17.
