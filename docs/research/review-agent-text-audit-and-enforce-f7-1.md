# Review research — F7, cycle 1

Draft research before the fix of review round 7 of PR #566, written 2026-12-12. It is not a verified fact or a shared rule: the review reads it with the fix.

## Problem

Finding F7 (recurring across review rounds 1, 2, 6, and 7) tracks the invariant claimed in docs/research/agent-text-audit.md and tool/prompts/architecture-scan.md:23-24 that tool/doc_lint.py mechanically rejects reserved Mermaid flowchart keywords (`graph`, `flowchart`, `subgraph`, `end`) wherever they appear as node IDs in `.omm/**/diagram.mmd`, while never flagging those words inside node labels, edge labels, comments, class names, or valid `subgraph ... end` blocks. At commit 91b173f, `tool/doc_lint.py` still fails to detect reserved bare node IDs immediately before inline-labeled solid and thick edges (`source --> graph -- reads data --> target`, `source --> graph == reads data ==> target`), and symmetrically suffers false positives when `status & <keyword>` appears inside an unstripped inline solid or thick edge label (e.g. `source -- status & graph --> target`).

Trigger: recurrence, rounds 1, 2, 6, 7.

- [P1] [P1] tool/doc_lint.py:20 — Mermaid endpoint recognition still misses reserved IDs before labeled solid and thick edges

## Failed fixes

- Round 1 (0782766): Matched only the first identifier on each line (mirroring `tool/main/architecture.py:156`). Failed on any node appearing on the right-hand side of an edge or chained after another node (`source --> end[Result]`).
- Round 1 repair -> Round 2 (f0c6369): Replaced line-start matching with regex pre-stripping (`MERMAID_LABEL`) plus a global lookbehind/lookahead regex (`MERMAID_NODE`) that recognized a reserved keyword only when preceded by `^|;|EDGE` and followed by `[({|EDGE|;|$`. Failed on invisible links (`source ~~~ end[Result]`) and inline class shorthand (`source --> graph:::highlight`) because both were missing from the enumerated `EDGE` and lookahead tables.
- Round 2 repair -> Round 6 (a0053a8): Added `~{3,}` to `EDGE` and `>`, `:::`, `@{` to the lookahead. Failed on inline-labeled dotted edges (`source -. note .-> end[Result]`) because `EDGE` only matched uninterrupted dotted links (`-\.+->?`), and `&` inside dotted edge text collided with `&` in `EDGE`.
- Round 6 repair -> Round 7 (91b173f): Added a bespoke pre-pass regex `DOTTED_EDGE = re.compile(r"-\.(?:-|[^;]*?\.-)")` to collapse dotted labeled edges to `-.-` before `MERMAID_NODE`. Did not normalize inline-labeled solid (`-- text -->`) or thick (`== text ==>`) edges, leaving `source --> graph -- reads data --> target` and `source --> graph == reads data ==> target` unmatched because the lookahead at line 23 requires a complete unlabeled `EDGE` (`--+[>ox]`, `---+`, `==+>`, `===+`) immediately after the node ID. The same omission also leaves `source -- status & graph --> target` and `source == status & graph ==> target` vulnerable to false positives because `&` inside the unstripped label matches `(?P<edge>&)` and the closing `-->`/`==>` satisfies the lookahead.

## Sources

### S1 — Lexical Analysis With Flex, for Flex 2.6.3: Start Conditions

- URL: https://www.cs.virginia.edu/~cr4bd/flex-manual/Start-Conditions.html
- Retrieved: 2026-12-12
- Locator: Section 10 Start Conditions
- Fragment: If the start condition is inclusive, then rules with no start conditions at all will also be active. If it is exclusive, then only rules qualified with the start condition will be active. A set of rules contingent on the same exclusive start condition describe a scanner which is independent of any of the other rules in the flex input. Because of this, exclusive start conditions make it easy to specify “mini-scanners” which scan portions of the input that are syntactically different from the rest (e.g., comments).
- Applicability: Explains why Mermaid strings, comments, bracketed/asymmetric node labels, `@{...}` metadata, pipe labels, and inline edge labels must be scanned in dedicated modal states rather than rewritten globally by flat top-level regexes.
- Counterevidence: Exclusive start conditions require explicit state transitions and recovery rules for unterminated constructs (for example, unclosed quotes or edge labels) so the scanner does not stay trapped in a sub-mode.
- Validation: Confirmed when reserved keywords and syntax tokens (`&`, `;`, `-->`, `graph`, `end`) inside quoted strings, node shapes (`>...]` included), pipe labels, and inline edge labels produce zero findings while reserved bare endpoints outside those modes are always detected.

### S2 — Write diagram syntax — Mermaid Chart

- URL: https://mermaid.ai/docs/build-and-edit/write-diagram-syntax
- Retrieved: 2026-12-12
- Locator: Nodes, Connections, Subgraphs, and Common questions
- Fragment: Tip: Don't use the word end in all lowercase as a node ID or label — it's a reserved word and breaks the parser. Use End, END, or a different word entirely. ... Tip: If a connection label starts with the letter o or x, add a space before it or capitalize it. -->|ok| renders as a circle edge — use -->| ok| or -->|Ok| instead. ... Labels with special characters aren’t rendering correctly. Wrap the label in quotes: A["Label with (parentheses) and, commas"]. This applies to commas, semicolons, and any character Mermaid might try to parse as syntax.
- Applicability: Documents Mermaid's official flowchart node shapes (including asymmetric `A>Label]`), connection types (`-->`, `---`, `-.->`, `==>`, `--o`, `--x`, `<-->`), `subgraph ... end` blocks, quoted labels, and why `end` breaks the Mermaid parser.
- Counterevidence: Mermaid itself specifically flags lowercase `end` as breaking the parser (whereas `End`/`END` can be used), while this repository's prompt rule (`tool/prompts/architecture-scan.md:23-24`) prohibits `graph`, `flowchart`, `subgraph`, and `end` as node IDs more broadly (and `tool/doc_lint.py` checks case-insensitively with `re.I`).
- Validation: Confirmed by testing all documented node shapes (including `>...]`), connection forms (including `<-->`), quoted special-character labels, and `subgraph ... end` in `tool/test_lint.py`.

### S3 — Mermaid flowchart parser wrapper (flowParser.ts)

- URL: https://raw.githubusercontent.com/mermaid-js/mermaid/master/packages/mermaid/src/diagrams/flowchart/parser/flowParser.ts
- Retrieved: 2026-12-12
- Locator: lines 1-12
- Fragment: import flowJisonParser from './flow.jison';

const newParser = Object.assign({}, flowJisonParser);

newParser.parse = (src: string): unknown => {
  // remove the trailing whitespace after closing curly braces when ending a line break
  const newSrc = src.replace(/}\s*\n/g, '}\n');
  return flowJisonParser.parse(newSrc);
};
- Applicability: Confirms that Mermaid's actual flowchart syntax is defined by a Jison lexer/parser grammar (`flow.jison`), not stateless regex matching.
- Counterevidence: Mermaid's parser runs in JS via Jison and is not directly importable in Python without a Node runtime.
- Validation: Confirmed that modeling the Python checker after a modal lexer + chain grammar eliminates the regex lookahead drift without requiring a JS runtime.

### S4 — Mermaid flowchart parser test suite: Arrows (flow-arrows.spec.js)

- URL: https://raw.githubusercontent.com/mermaid-js/mermaid/master/packages/mermaid/src/diagrams/flowchart/parser/flow-arrows.spec.js
- Retrieved: 2026-12-12
- Locator: describe('it should handle multi directional arrows')
- Fragment: flow.parser.parse('graph TD;\nA<-->B;'); ... flow.parser.parse('graph TD;\nA<-- text -->B;'); ... flow.parser.parse('graph TD;\nA<==>B;'); ... flow.parser.parse('graph TD;\nA<== text ==>B;'); ... flow.parser.parse('graph TD;\nA<-.->B;'); ... flow.parser.parse('graph TD;\nA<-. text .->B;');
- Applicability: Proves that Mermaid flowcharts support bidirectional solid, thick, and dotted arrows both bare and with inline text—none of which are matched by `EDGE` or `DOTTED_EDGE` in `tool/doc_lint.py`.
- Counterevidence: None of the existing 15 `.omm/**/diagram.mmd` files use bidirectional arrows today, though agents writing valid Mermaid diagrams can emit them at any time.
- Validation: Confirmed by parametrized tests in `tool/test_lint.py` covering `<-->`, `<-- text -->`, `<==>`, `<== text ==>`, `<-.->`, and `<-. text .->` with reserved IDs at either endpoint and inside label text.

### S5 — Mermaid flowchart parser test suite: Vertex chaining (flow-vertice-chaining.spec.js)

- URL: https://raw.githubusercontent.com/mermaid-js/mermaid/master/packages/mermaid/src/diagrams/flowchart/parser/flow-vertice-chaining.spec.js
- Retrieved: 2026-12-12
- Locator: should handle chaining and multiple nodes in link statement with extra info in statements
- Fragment: graph TD
      A[ h ] -- hello --> B[" test "]:::exClass & C --> D;
      classDef exClass background:#bbb,border:1px solid red;
- Applicability: Demonstrates the exact flowchart statement grammar combining shapes, inline labeled solid edges (`-- hello -->`), quoted labels, inline classes (`:::exClass`), `&` fan-out, and edge chaining in a single statement, alongside `classDef` directives.
- Counterevidence: Shows that `classDef` and other non-edge directives coexist in the same diagram and must not be parsed as vertex chains.
- Validation: Confirmed by testing chained statements mixing `-- text -->`, `== text ==>`, `:::class`, `&`, and `classDef` in `tool/test_lint.py`.

### S6 — Mermaid flowchart parser test suite: Lines and Edge IDs (flow-lines.spec.js)

- URL: https://raw.githubusercontent.com/mermaid-js/mermaid/master/packages/mermaid/src/diagrams/flowchart/parser/flow-lines.spec.js
- Retrieved: 2026-12-12
- Locator: should handle edge curve properties using edge ID mixed with line interpolation
- Fragment: 'graph TD\n' +
        'A e1@-->B-->D\n' +
        'A-->C e4@-->D-->E\n' +
        'linkStyle default interpolate linear\n' +
        'linkStyle 1 interpolate basis\n' +
        'e1@{curve: monotoneX}\n' +
        'e4@{curve: stepBefore}'
- Applicability: Proves Mermaid v11+ supports `<edgeId>@<edge>` prefixes before arrows and `<edgeId>@{...}` metadata statements; a bare node ID before `e1@-->` fails any lookahead that only looks for link punctuation.
- Counterevidence: An edge ID statement like `e1@{curve: monotoneX}` looks syntactically identical to a node metadata declaration `node@{ shape: rect }`, so an edge ID named `end` or `graph` would also trigger the reserved-ID check (which is acceptable or desirable since reserved keywords are unsafe IDs).
- Validation: Confirmed by testing `graph e1@--> target` and `source e1@--> end` in `tool/test_lint.py`.

### S7 — Mermaid flowchart parser test suite: Markdown strings (flow-md-string.spec.js)

- URL: https://raw.githubusercontent.com/mermaid-js/mermaid/master/packages/mermaid/src/diagrams/flowchart/parser/flow-md-string.spec.js
- Retrieved: 2026-12-12
- Locator: markdown formatting in nodes and labels / in subgraphs
- Fragment: flowchart
A["`The cat in **the** hat`"]-- "`The *bat* in the chat`" -->B["The dog in the hog"] -- "The rat in the mat" -->C;
... a("`The **cat**
  in the hat`") -- "1o" --> b{{"`The **dog** in the hog`"}}
- Applicability: Proves three real Mermaid features that break line-by-line regex stripping: bare `flowchart` headers with no direction, inline quoted edge labels with no space after a closing node bracket (`]-- "..." -->`), and multi-line quoted/markdown node labels spanning newlines.
- Counterevidence: Multi-line string handling requires scanning the diagram as a single text stream with line tracking rather than calling `splitlines()` before stripping quotes.
- Validation: Confirmed by testing a multi-line quoted label containing `end[not a node]` on line 2 and an unspaced `A["x"]-- "y" -->end` edge in `tool/test_lint.py`.

### S8 — tool/doc_lint.py

- URL: tool/doc_lint.py
- Retrieved: 2026-12-12
- Locator: lines 16-24 and 199-208
- Fragment: MERMAID_LABEL = re.compile(r"\|[^|]*\||\[[^]]*\]|\([^)]*\)|\{[^}]*\}")
# Match the short edge first so it cannot consume the label of a later edge.
DOTTED_EDGE = re.compile(r"-\.(?:-|[^;]*?\.-)")
EDGE = r"(?:--+[>ox]|---+|==+>|===+|-\.+->?|~{3,}|&)"
MERMAID_NODE = re.compile(
    rf"(?:^|;|(?P<edge>{EDGE}))\s*(?P<node>graph|flowchart|subgraph|end)\s*"
    rf"(?=[\[({{>]|:::|@{{|{EDGE}|;|$)", re.I,
)
...
for lineno, line in enumerate(lines, 1):
    code = re.sub(r'"[^"]*"', '""', line).partition("%%")[0]
    code = MERMAID_LABEL.sub(lambda m: " " if m[0].startswith("|") else m[0][0], code)
    code = DOTTED_EDGE.sub("-.- ".strip(), code)
    for match in MERMAID_NODE.finditer(code):
        if not match["edge"] and code[match.end():match.end() + 1] in ("", ";"):
            continue  # A standalone end closes a subgraph.
- Applicability: Direct source of F7: shows why `source --> graph -- reads data --> target` and `source --> graph == reads data ==> target` miss the lookahead (`-- ` and `== ` are not in `EDGE`), why `source -- status & graph --> target` triggers a false positive (`&` is in `EDGE` and `-->` satisfies the lookahead), why `MERMAID_LABEL` cannot mask `>...]`, and why line 205 skips all standalone reserved words rather than only matching `end` closers.
- Counterevidence: Line 205's skip prevents false positives on bare `flowchart` headers and subgraph `end` closers, so a replacement must track diagram headers and `subgraph` depth explicitly to preserve zero false positives.
- Validation: Confirmed by reproducing both Round 7's false negatives and the `status & <keyword>` solid/thick false positives against lines 16-24 and 199-208 before fixing, and watching them turn green after the scanner rewrite.

### S9 — tool/test_lint.py

- URL: tool/test_lint.py
- Retrieved: 2026-12-12
- Locator: lines 528-567 (`test_mermaid_keywords_only_in_node_positions`)
- Fragment: ("source -. note .-> end[Result]", ["end"]),
("graph -. first .-> next -. second ..-> subgraph:::group", ["graph", "subgraph"]),
("source -. label .- flowchart[Step]", ["flowchart"]),
("source -. end .-> result[Result]", []),
("source -.-> end[Result] -. status & graph .-> target", ["end"]),
('source -. "graph[Label]" .-> result:::end', []),
("source ~~~ end[Result]", ["end"]),
("source --> graph:::highlight", ["graph"]),
- Applicability: Establishes the exact regression contract (27 existing cases) that must stay green—including `result:::end` being valid, `subgraph group[Group] ... end` being valid, and `status & graph` inside an edge label not triggering a false positive—while showing that no test yet covers inline-labeled solid/thick edges, bidirectional edges, edge IDs, or multi-line labels.
- Counterevidence: Tests prepend `graph TD\n` to every case (`diagram.mmd` line 563), so bare-header or first-line edge cases need dedicated fixtures.
- Validation: All 27 existing parametrized cases plus the new solid/thick/bidirectional/edge-id/multiline/asymmetric cases pass in `tool/test_lint.py`.

### S10 — tool/prompts/architecture-scan.md

- URL: tool/prompts/architecture-scan.md
- Retrieved: 2026-12-12
- Locator: lines 23-24
- Fragment: Never use Mermaid keywords such as `graph`, `flowchart`, `subgraph`, or `end` as node IDs; use names such as `evidence-graph` instead.
- Applicability: Defines the exact set of four reserved node IDs (`graph`, `flowchart`, `subgraph`, `end`) and the valid hyphenated counterexample (`evidence-graph`) that `tool/doc_lint.py` enforces.
- Counterevidence: The prompt says 'such as', leaving open whether other Mermaid directives (`direction`, `classDef`, `style`, `click`) could be treated as reserved, though `docs/research/agent-text-audit.md:93` fixes the automated check to these four keywords.
- Validation: Confirmed that `evidence-graph` passes while standalone or chained `graph`, `flowchart`, `subgraph`, and `end` in node position fail.

## Claims

- C1 (source; S1): When portions of a language (such as strings, comments, or inline labels) follow different lexical rules from top-level code, exclusive start conditions / modal mini-scanners isolate those regions cleanly whereas flat top-level regexes conflate tokens across modes.
- C2 (source; S2): Mermaid flowcharts define multiple node shape delimiters (including asymmetric `A>Label]`), multiple connection types (`-->`, `---`, `-.->`, `==>`, `--o`, `--x`, `<-->`), quoted labels for special characters, `subgraph ... end` blocks, and reserve lowercase `end` as a keyword.
- C3 (source; S3, S4, S5, S6, S7): Mermaid's official flowchart parser is a Jison grammar (`flow.jison`) whose tested syntax includes chained vertices with `&`, inline-labeled solid/thick/dotted edges (including unspaced `]-- "..." -->`), bidirectional bare and labeled arrows (`<-->`, `<-- text -->`, `<==>`, `<== text ==>`, `<-.->`, `<-. text .->`), edge IDs (`e1@-->`), inline classes (`:::cls`), and multi-line quoted/markdown labels.
- C4 (source; S8, S9, S10): `tool/doc_lint.py` enforces the four reserved node IDs from `tool/prompts/architecture-scan.md` by stripping quotes, comments, `MERMAID_LABEL`, and `DOTTED_EDGE` per line and matching `MERMAID_NODE` with a lookahead requiring `[({>`, `:::`, `@{`, `EDGE`, `;`, or `$`; `tool/test_lint.py` covers dotted inline labels and `~~~`/`:::`/`@{`/`>` but omits inline-labeled solid and thick edges.
- C5 (interpretation; S4, S5, S6, S7, S8, S9): The lookahead-plus-prepass design in `tool/doc_lint.py` directly causes Round 7's false negatives on `source --> graph -- reads data --> target` and `source --> graph == reads data ==> target`, causes unguarded false positives on `source -- status & graph --> target` and `source == status & graph ==> target`, and still misses Mermaid's bidirectional arrows, edge IDs, asymmetric label masking, multi-line strings, and standalone non-`end` reserved bare nodes.
- C6 (interpretation; S1, S2, S3, S4, S5, S6, S7, S8): Replacing the stateless regex pre-passes and trailing lookahead with a stateful modal scanner and `vertex_group (edge vertex_group)*` chain parser in `tool/doc_lint.py` fixes Round 7 and eliminates the recurring class of endpoint-recognition bugs by deriving node positions from grammar state rather than enumerating trailing tokens.

## Core theory

In lexical analysis and compiler design, languages whose interior regions (quoted strings, comments, labels, inline text) follow different lexical rules from top-level code cannot be reliably tokenized with global flat regular expressions; standard scanners use exclusive start conditions (modal mini-scanners) so that characters like `>`, `&`, `;`, `--`, or reserved words are interpreted strictly according to the active lexical state (Flex Manual, Start Conditions). Correspondingly, Mermaid's own flowchart implementation (`flowParser.ts` wrapping `flow.jison`) parses flowcharts with a Jison stateful lexer and grammar rather than stateless regex stripping, supporting vertex chaining with `&`, inline labeled solid/thick/dotted edges, bidirectional arrows (`<-->`, `<-- text -->`, `<==>`, `<== text ==>`, `<-.->`, `<-. text .->`), edge IDs (`e1@-->`), inline classes (`:::cls`), and multi-line quoted/markdown node labels.

## Applicability

Applies directly to `omm_structure` in `tool/doc_lint.py:16-24,199-208`. In a stateful modal scanner + chain parser over `.omm/**/diagram.mmd`: (1) Diagram headers (`graph`/`flowchart` + optional direction on the first non-comment statement), comments (`%%...`), `subgraph` headers (incrementing depth), standalone `end` closers (only when `subgraph_depth > 0`), and non-chain directives (`direction`, `classDef`, `class`, `style`, `linkStyle`, `click`, `accTitle`, `accDescr`) are classified at statement start. (2) Inside a vertex-link statement, the parser alternates between `EXPECT_NODE`, `AFTER_NODE`, and `EXPECT_EDGE_OR_SEP`. In `EXPECT_NODE`, any identifier token (stopping before whitespace or Mermaid delimiters/link openers, while allowing single hyphens such as `evidence-graph`) is unconditionally in node position and checked against `{"graph", "flowchart", "subgraph", "end"}` without needing any trailing lookahead. (3) In `AFTER_NODE`, modal sub-scanners consume balanced shapes (`[...]`, `(...)`, `{...}`, and asymmetric `>...]` safely because `AFTER_NODE` follows a node ID, never an edge), `@{...}` metadata, and `:::<class>` suffixes, honoring quoted/markdown strings across newlines. (4) In `EXPECT_EDGE_OR_SEP`, `&` returns to `EXPECT_NODE`; `;` or newline ends the statement; and a single unified edge scanner consumes an optional `<id>@` edge ID prefix, any solid (`--`), thick (`==`), dotted (`-.`), invisible (`~~~`), or bidirectional (`<--`, `<==`, `<-.`, `o--`, `x--`) link—with optional modal inline edge text up to its matching closing stroke (`--+[>ox]|---+`, `==+>|===+`, `\.+->?`) and optional `|...|` pipe label—and transitions back to `EXPECT_NODE`.

## Hypothesis

F7 keeps recurring because `tool/doc_lint.py` uses stateless line-by-line regex erasure followed by a lookahead (`MERMAID_NODE`) that tries to prove a token is a node by enumerating every token that can legally follow a node. Mermaid flowchart syntax is a modal lexical language with a recursive statement grammar (`vertex_group (edge vertex_group)*` where `vertex_group := vertex ('&' vertex)*` and `vertex := id shape? metadata? class*`). Replacing the flat regex rewrites and trailing lookahead with a small stateful modal scanner and vertex-edge chain parser (tracking scanner modes for quoted/markdown strings, bracketed/asymmetric shapes, `@{...}` metadata, pipe labels, inline edge text across all stroke families, comments, and `subgraph` depth) identifies node IDs structurally by grammar position rather than by whitelisting trailing punctuation.

## Counterevidence

- All 15 currently tracked `.omm/**/diagram.mmd` files in this repository use only simple `graph TD`, `id["..."]`, and `a -->|"..."| b` syntax, so a simpler pre-pass adding solid (`-- ... -->`) and thick (`== ... ==>`) normalization regexes would pass all existing repo files and the two specific test cases named in Round 7 without replacing `MERMAID_NODE`.
- A stateful multi-line scanner introduces recovery risk on malformed `.mmd` files (for example, an unclosed quote, bracket, or `--` with no closing `-->`): if a modal sub-scanner consumes to EOF without bounds, it could mask valid findings on later lines, violating the isolation guarantee tested in `tool/test_lint.py:443-465`.
- Directives outside vertex-link chains (`style`, `click`, `class`, `subgraph <id> [title]`) can also reference or declare IDs in Mermaid; skipping directives unconditionally could leave a future review edge case if a reviewer tests `subgraph end` or `style end fill:#f00`, whereas scanning directives carelessly risks false positives on `class a,b end` (class name) or `subgraph Title` (plain title).

## Alternatives

- Add `SOLID_EDGE` and `THICK_EDGE` pre-pass regexes next to `DOTTED_EDGE` in `tool/doc_lint.py:19-20`: Rejected as primary fix because it preserves the exact lookahead-based model Round 7 explicitly diagnosed as broken ('The wrong model persists in F7'). Pre-pass regexes remain fragile on chained links (`a --> b -- text --> c`, `a -- text --o b`, `a -- text ---> b`), still miss bidirectional links (`<-->`, `<-- text -->`, `<==>`, `<== text ==>`, `<-.->`, `<-. text .->`, `o--o`, `x--x`) and edge IDs (`e1@-->`), still cannot safely mask asymmetric `>...]` labels without colliding with `-->`, still break on multi-line markdown strings, and still skip standalone bare `graph`/`flowchart`/`subgraph` at line 205.
- Invoke the repo's installed `mermaid` (`web/package.json` `^12.1.0`) via a Node subprocess from `tool/doc_lint.py`: Rejected as primary fix because `tool/lint.py` and `tool/doc_lint.py` run in the pure-Python hooks/CLI environment (`requirements-hooks.txt` has only `PyYAML` and `markdown-it-py`), standalone fixtures and hook environments may lack `web/node_modules` or Node, `mermaid` expects browser/DOM globals unless calling unexported internals, and Mermaid reports generic parse errors rather than pinpointing every reserved node ID per line across the whole file. (Note: `web`'s `mermaid` can still serve as an offline verification oracle during development.)
- Also update `tool/main/architecture.py:156` to reuse the same Mermaid node scanner: Worth considering as a follow-up or shared helper because `architecture.py:156` still uses `re.search(r"(?m)^\s*(?:graph|flowchart|subgraph|end)\s*\[", diagram)`, but kept secondary here because F7 and the audit claim specifically target `tool/doc_lint.py`.

## Experiment

Replace the regex pre-pass and `MERMAID_NODE` in `tool/doc_lint.py` with the modal scanner + vertex-edge chain parser (with newline/semicolon recovery on unclosed inline edge text so malformed lines never swallow later lines), then run the pytest suite in `tool/test_lint.py` with: (1) all 27 existing cases in `test_mermaid_keywords_only_in_node_positions`; (2) Round 7's exact failing cases `source --> graph -- reads data --> target` and `source --> graph == reads data ==> target` (expecting `["graph"]`); (3) false-positive guards for inline solid/thick labels containing `status & <keyword>` and quoted arrows (`source -- status & graph --> target`, `source == status & graph ==> target`, `source -- "a --> end" --> target`, `source>step --> graph] --> target`, all expecting `[]`); (4) bidirectional arrows, undirected labeled edges, circle/cross labeled edges, edge IDs, and multi-line markdown node labels (`source <--> end`, `graph <-- text --> target`, `graph <== text ==> target`, `graph <-. text .-> target`, `source o--o end`, `graph -- note --- end`, `graph -- note --o end`, `graph e1@--> end`, multi-line `a("`line1\nend[not a node]`") --> b`); (5) standalone `end` inside vs outside `subgraph`, plus `graph TD\n  graph`; and (6) `python tool/lint.py --check` confirming zero false positives across all 15 tracked `.omm/**/diagram.mmd` files.

## Result

Draft observations on Windows 11 with Python 3.13.9. Against commit
`fe9c6d6b`, the first expanded selection had 18 failures and 45 passes.
It reproduced both missed endpoints and both incorrect findings inside
solid and thick labels. Three additional cases exposed separators in
subgraph titles, tooltips and multiline descriptions during the experiment.

The repair commit “Check Mermaid node IDs while walking flowchart chains”
contains scanner blob `25866e75df19` and test blob `3b68a73a25e5`.
`test_mermaid_keywords_only_in_node_positions` passed 69 cases, including
the original 27. `test_mermaid_only_the_initial_header_is_exempt_and_locations_survive_multiline_labels`
also passed. All 186 tests in `tool/test_lint.py` passed. Repository lint
reported no findings across the 15 tracked diagrams. A separate local
check matched the expected IDs for 864 combinations of keyword, stroke,
label, prefix and endpoint position. These observations cover the tested
flowchart forms. They do not establish full Mermaid grammar compatibility.

## Unresolved limits

Mermaid's full Jison grammar (`flow.jison`) evolves across releases and includes edge cases beyond vertex-link chains (such as `subgraph <id> [title]` vs unbracketed `subgraph Title`, `style`/`click`/`class` node-reference arguments, HTML entity escapes inside unquoted labels, and non-flowchart Mermaid diagram types if `.omm/` ever stores them). Without invoking Mermaid's own JS parser, a Python scanner covers the documented flowchart vertex/edge/label/subgraph grammar rather than proving bit-for-bit equivalence with every undocumented `flow.jison` quirk. Also, whether `tool/prompts/architecture-scan.md` intends `subgraph end` or `style end ...` to be flagged as node IDs, and whether `tool/main/architecture.py:156` should share the new scanner, remain design choices for the implementation turn.
