# Step 17 — Downloads stay under the owner's line

The overall design is in the [overview](0-overview.md). Whatever wiki-agent and its agents download on the
owner's PC shares one ceiling. The owner sets that ceiling in the settings screen. It is 50 Mbps unless they
change it.

## Why this step exists

| What happened | What it showed |
| --- | --- |
| 2026-11-30 10:52–11:05: a plan-15b gate check run by an Orca session (`seahare`) started `vtuber-app.exe`, which fetched a whole video at 92–98 Mbps | The owner's internet stopped working for everything else on the line. Stopping the app (PID 33064) brought it to 0.2 Mbps within seconds |
| The owner saw the line go over 100 Mbps more than once while runs downloaded and built | Every download starts at line speed: a product's whole-video fetch, the 12 GB runtime and models, `uv`/`pip`, `cargo`, `git`, `yt-dlp` |
| Windows has no receive-side limit to set. QoS policies throttle only what a PC sends | A ceiling has to sit on the path the bytes come in through |
| The download came from a session outside the app, not from a process the server started | Covering only the server's children is not enough. Every agent shell call has to be covered, wherever the session runs |

## Decided with the owner (2026-11-30)

| Question | Decision |
| --- | --- |
| Who enforces it | wiki-agent itself, not a limiter program or the router |
| How much | One total for everything wiki-agent and its agents start, 50 Mbps by default |
| Where it is set | The settings screen. Other PCs have other lines, so the number is the owner's to change |

## Design

### One shared ceiling

- `tool/netcap.py` is a forward proxy on `127.0.0.1`. It handles HTTP and `CONNECT` for HTTPS. Every connection
  through it draws from one shared token bucket at the ceiling, so ten downloads at once share the same total.
- The proxy reads the ceiling from the machine settings file about once a second. A change in the settings screen
  takes effect without a restart. Because the proxy tunnels `CONNECT`, it never sees what is inside HTTPS.
- One proxy serves the whole machine. Whoever needs it first starts it: the server, or a hook. Its port and process
  are kept in the machine's state folder. A lock makes a second starter use the running one, and a dead one is
  replaced.
- `0` in the setting means no ceiling. The proxy then passes traffic through unthrottled, and the path stays the
  same.

### What goes through it

- Every process the server starts gets `HTTP_PROXY`, `HTTPS_PROXY` and `ALL_PROXY` in its environment, in upper and
  lower case. That covers gates, builds, measurement scripts and the launched product. They also get `NO_PROXY` set
  to `localhost,127.0.0.1,::1`, so a product's own local API is never proxied. Node gets `NODE_USE_ENV_PROXY=1`,
  because Node's `fetch` ignores the proxy variables without it.
- The PreToolUse hook gives every agent shell call the same variables. That covers Claude, DeepSeek and Codex, in
  the app and in Orca alike. It writes them in front of the call in the call's own shell, as
  `gpu_job.wrapped` already does for a GPU job. A call made only of inspection commands (`INSPECT`) is left as it
  is.
- The agent CLIs' own API traffic does not go through the proxy. It is small, and a model call waiting behind a
  video download would stall the turn.
- `guard_grant` treats a proxy variable as a reason a `git` call may reach another host. The proxy's own
  `127.0.0.1` address is exempted from that check, and any other proxy still counts.

### What it cannot cover

Traffic that ignores the proxy variables is not slowed: UDP (QUIC) and a program that reads only the Windows system
proxy. The tools listed above all read the variables. The ceiling also does not cover what the owner runs
themselves (a browser, a game). A `git` call made only to read the repository (`log`, `status`) is inspection and
is left alone; a `clone`, `fetch`, `pull`, `submodule` or `lfs` call downloads and goes through the proxy.

## Done when

Tests show:

- one download and four parallel ones through the proxy, each total averaging within 10% of the ceiling, and a
  ceiling changed mid-download taking effect within two seconds;
- `CONNECT` tunnelling an HTTPS fetch unchanged;
- `0` passing traffic through unthrottled;
- a second starter reusing the running proxy, and a dead proxy replaced;
- the environment of a gate, a measurement launch and a hooked shell call in bash, PowerShell and Codex carrying
  the variables, `NO_PROXY` keeping `127.0.0.1` local, and an inspection-only call left unchanged;
- `guard_grant` passing a `git` call through the wiki-agent proxy and refusing one through any other proxy;
- the settings screen reading, validating and saving the ceiling.

On this PC, an HTTPS download by `curl` through the proxy at an 8 Mbps ceiling ran at 7.3 Mbps (2026-11-30). The
owner's whole-video measurement downloading at no more than 50 Mbps, as the adapter's counter reads it, is checked
once the app runs this change.

## Steps

| # | Step | Status |
| --- | --- | --- |
| 17a | The proxy and its shared bucket, the setting and its screen, the server's children and the hook's calls routed through it, the `guard_grant` exemption | In progress — one pull request |
