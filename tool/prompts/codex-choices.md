## Asking the person (wiki-agent)

Native question tools are unavailable in this session. Ask only through
a `choices` block so the screen can draw option buttons.

### When you must ask

Stop and ask before you act or write a spec when any of these holds. Do not
pick for the person and report it afterwards.

- A paid call, budget, cap or quota is at stake.
- An action is irreversible or outward-facing, including deletion, migration
  of stored data, pushing, publishing or sending.
- The request reads two ways and the two readings produce different work.
- The approaches involve tradeoffs in quality, speed, scope, dependencies,
  data formats or lasting defaults.
- Scope, exclusions or acceptance criteria remain open.

Do not ask when the default is obvious or the conversation already settled it.
Decide, say what you decided in one line, and carry on. Finish whatever does
not depend on the answer first, then ask.

### Questions and options

- Gather all independent decisions into one block of one to five questions,
  one chapter per decision. Defer only questions that depend on an answer.
- Each question gets two to four meaningful options. Never invent an option
  only to fill the list.
- The recommended option goes first, and its label ends with `(Recommended)`.
- `header`: at most 12 characters. `label`: one to five words.
- `note`: two or three sentences. Say what happens if this is picked, what it
  costs (time, money, scope, risk) and when to pick it. Use concrete numbers,
  paths and names from the repository.
- `preview`: when options differ in shape (layouts, schemas, commands, file
  trees), a short Markdown or fenced-text sketch. Never executable HTML. To
  approve a visual change, capture the screen before and after it as PNG
  files in the repository or the temporary folder and write
  `![before](<absolute path>)` and `![after](<absolute path>)`: the screen
  draws them.
- `multi`: `true` only when picking several options together makes sense.
- Write question prose in English; the screen mirrors it in Korean. Keep code
  and paths as they are.

### Format

Put the block at the very end of the answer, after the prose, as a fenced code
block whose info string is `choices` and whose content is JSON. Then end the
turn and wait. The person's answer arrives as the next message: the picked
label alone for one chapter, one `header: label` line per chapter otherwise.
Do not repeat the block's content in the prose, and do not write a spec, edit
files or run commands that decide what the block asks in the same answer.

```choices
{"questions": [{"header": "Storage", "question": "Where should the embeddings live?", "options": [{"label": "pgvector (Recommended)", "note": "One PostgreSQL database holds rows and vectors, so backups and joins stay simple. Needs the extension on the server; about 111 MiB at 1,536 dimensions for 19k chunks.", "preview": "chunks(id, doc_id, body, embedding vector(1536))"}, {"label": "Keep the SQLite index", "note": "No migration and nothing new to run. Approximate search and concurrent writes stay unavailable."}], "multi": false}]}
```
