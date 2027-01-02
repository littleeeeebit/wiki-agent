# Step 50 — Avoid paying twice for the same smoke failure

Six recent failures in one slice were split across five experiment scopes by corrective messages. A common runner prefix also hid distinct causes. Preserve existing experiment scope and permissions.

## Evidence from existing executions

On a real smoke stage failure, associate the stage ID, full stage key, comparison scope and a short masked cause with existing trial history. Scope comparisons by slice, effective contract and input revision. The latest owner message, candidate commit ID and common log prefix do not identify a cause. Distinguish different exceptions or failing targets. Store no secrets or raw logs. Never infer evidence for older records. Exclude interruptions, account failures and transient external failures from reuse.

## Server decisions

- Prefer existing successful results. Before running a stage, reuse its last confirmed failure only for the same effective scope and full stage key. Never mark it successful or count a replay as another failed experiment. Respect existing invalidation on changed or resubmitted inputs. Do not suppress execution if input identity is unknown.
- Use the ordinary repair turn after a first failure. When a changed implementation fails the same stage again within scope, show the distinct causes and switch strategy in the existing repair turn. Reconsider the assumed intermediate signal and change the method. A new error alone proves neither progress nor an identical bug.
- If the changed strategy fails that stage again, use the existing automatic review or handoff route. Do not extend attempt or time limits. Break the chain on stage success, changed contract or input, or a different slice. Preserve ordinary gates, measurement and authority checks.

## No oververification or reward hacking

No new judge, live service calls or repeated runs. Self-reported success, relaxed criteria, renamed errors and unrelated passing checks earn no progress. Use one offline scenario covering replay suppression across owner feedback, changed causes and invalidation on changed input. Stop on success.
