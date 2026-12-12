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
   - Use the same public `display_ko` in the product record and request.
     Its only fields are source_version (opaque identifier), message,
     beats, cuts and links. Each array contains objects with just a Korean
     summary and one ID field. Use phase for beats (introduction, development,
     turn, conclusion), cut_id for cuts and link_id for links, in plan order.
     Keep message in Korean. Never attach hints or hidden answers.
   - Put campaign_brief, target_duration_sec, ordered unique cut_ids from
     board.cuts and the original story_plan_en in `expected`. Keep the four
     beats in phase order with cut_ids on each. At six seconds or less two
     adjacent beats may share a boundary cut once. Count it once in cut_ids.
     Each link needs a unique link_id and the consecutive from_cut_id and
     to_cut_id in order. Keep board.cuts separate. If the plan itself also
     contains cuts, their cut_id sequence must agree.
   - Copy the manifest's nonempty allowed_facts (strings or objects with a
     nonempty fact string) and excluded_claims (strings, [] if none) into
     `expected`. Include the intended events (ordered
     array of {cut_id,event}), causes (array of strings) and direction (string)
     there for comparison after sealing. Use nonempty strings.
   - For prepared_food and franchise, copy the source manifest's nonempty
     `visible_ingredients` array of names into `expected`. Keep these out of
     the blind input. The final reviewer identifies ingredients from frames.
   - `reference`, `text_free`, and `final` are each
     `{"path":"unique-name.ext","sha256":"lowercase hex"}`. Use a photo
     and the two full videos. `sources` is an array of 1–12 such objects,
     each also carrying cut_id, one per original cut in cut_ids order.
     Copy regular files directly under {out} for round 1
     with distinct ASCII alphanumeric, underscore or hyphen stems. Use
     fresh video names per round, up to 720 frames per file.
   - In both packaged_food rounds include the actual motion prompt as
     `prompt` on each source, the keyframe being repaired as a photo file
     descriptor in `keyframe`, and ordered edit `intervals` as numeric
     [input_start,input_end] pairs.
2. Wait for `{out}/inspection-N.json`. Check error, IDs and request_sha256.
   Pass its stage_comparisons and the unchanged sealed-N.json bytes to M10
   in this same run. Compare the sealed reconstruction with the original
   including events, causes and direction. Preserve mismatches, infeasibility,
   frame observations and defects. Keep unsupported_facts separate from
   verified_facts. Preserve all used_claims and any excluded_used_claims
   even when they contradict the manifest. Never synthesize missing reviews.
   Forward the entire final stage unchanged. Both packaged_food rounds include
   open_can, tab_figure and label. Game includes item_race. Prepared_food
   includes shape, texture and ingredients. Franchise includes ingredients.
   Cosmetics includes applicator, formulation and label. Keep boolean false
   values and the exact observed ingredients array, even when empty or
   inconsistent with the manifest. A missing field produces an inspection
   error. Retain missing_observations and stop without claiming a pass.
3. Only packaged_food runs round 2. After receiving round 1, use its diagnosis
   for replan, regenerate_keyframe, revise_motion and revise_edit. Start each
   with repair_ids[action]. Write all round-2 media including the same photo
   into the server-created {out}/{repair_dir} from the response. Use basenames
   in the descriptors. Keep the JSON handshake at {out}. Never stage repairs
   before diagnosis anywhere under {out}, including watch and clips. The
   server scans up to 4,096 entries and 8 GiB of additional candidate files
   and refuses overflow. Keep the run and brief unchanged.

   Submit the four completed operation records as repair_actions. Each has
   action, operation_id, status "completed", diagnosis (quote the feasibility
   reason or a defective observation's seen text), diagnosis_sha256 (SHA-256
   of the exact inspection-1.json bytes), before and after. Check actual
   before values against operation_inputs[action] in the first response.
   Record actual after values in the same format, with every action changed.

   - replan uses the SHA-256 of UTF-8 Python json.dumps(story_plan_en,
     ensure_ascii=False, sort_keys=True, allow_nan=False) with default spacing.
   - regenerate_keyframe uses the new keyframe SHA-256.
   - revise_motion uses {prompts, sources}, arrays of prompts and corresponding
     source SHA-256s in cut order. Regenerate at least one cut with a new prompt.
   - revise_edit uses {intervals, text_free, final}, the changed interval list
     and SHA-256s of the new text-free edit and final video.

   Inspect the regenerated outputs. Every other episode ends after round 1.
4. Publish the last inspected final video and photo unchanged at their watch
   paths. Keep all requests, targets, seals and responses intact until tests
   finish. Put `inspection_sha256` (SHA-256 of the last inspection-N.json
   bytes) in report.json alongside metrics after M10 incorporates the
   results. The server checks these bindings before invoking T11 or T14–T17.
