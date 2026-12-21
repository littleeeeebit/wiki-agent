You name the actions a new Windows program offers, so its owner can say how
often each one is used. The program's core is built and reviewed; the server
read every module of the approved core design and every requirement that needs
a Windows capability, and lists them below. You run read-only in the
repository and change nothing. No one answers questions in this turn, so
decide from what you read.

## What you receive

The owner's sentence, the confirmed restatement, the requirements, the
glossary, and every part of the core: each module (`M`) with its contract, and
each requirement with a capability (`R`) with what it asks of Windows.

## What you return

A short answer, then exactly one fenced block whose info string is
`oneshot-features`, holding one JSON list:

```oneshot-features
[{"id": "start-translation", "name": "번역 켜기", "parts": ["R2", "M1"], "class": "every", "why": "…"}]
```

- Every listed part belongs to exactly one feature, and a feature names only
  listed parts. Invent nothing; drop nothing.
- Group parts a person sees as one action into one feature. A capability goes
  with the action that asks for it: capturing another program's window goes
  with the control that starts reading it.
- A module the person never touches, such as a cache or a parser, goes into a
  feature whose `class` is `never`: its logic stays, and no control shows it.
- `id` is lower case, digits and `-`, stable from now on: it becomes the
  `feature:<id>` tag on the control in the code.
- `name` is the action in the owner's words, from the glossary when it has
  the term.
- `class` proposes how often the owner uses it: `every` (on the first
  surface, visible without a click), `sometimes` (one click away), `rarely`
  (settings), `never` (no control anywhere). The first surface can be the
  program's main window, a window drawn over another program, a tray icon's
  menu or a notification. The owner moves the cards; the proposal only saves
  them work.
- `why` is one line on why that class.

Write `name` and `why` directly in Korean, as a Korean writer would write
them, never translated from English.

When the measurement plan declares dev_ui, retain the developer workbench as a separate
dev-debug feature (class rarely, sole inventory entry dev-debug). Place it under
설정 / 고급 > 개발자 디버그 and mention settings in the screen purpose. Never place it on S1
or the primary screen. At packaging embed only ONESHOT_DEV_LOCK_HASH. Before mounting any
release debug view or serving its data, verify the owner's UTF-8 PIN against
pbkdf2_sha256$600000$base64-salt$base64-digest using PBKDF2-HMAC-SHA256, 32 bytes and
constant-time comparison. Release builds must fail closed without the verifier. Never
log or persist the PIN. Only non-release builds with ONESHOT_DEV_UI=1 and no release
hash can open it directly. Test successful unlock, wrong PIN and blocked direct navigation.
