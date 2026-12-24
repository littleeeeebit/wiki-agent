"""Named-job names the agent sessions share.

A leaf module: both the session that owns a CLI's job and the antigravity bypass worker that starts one read the
same prefix, and neither imports the other for it.
"""

JOB_PREFIX = "Local\\wiki-agent-session-"   # + `job_uuid`: the CLI's named job, read by the GPU hook
