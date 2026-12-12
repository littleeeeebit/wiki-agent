# Review research — F7, cycle 2

Draft research before the fix of review round 8 of PR #566, written 2026-12-12. It is not a verified fact or a shared rule: the review reads it with the fix.

## Problem

F7 concerns the distinction between reserved Mermaid node IDs and legitimate uses of the same words. At 7341e21, a valid three-line YAML front matter block followed by `graph TD` produces an erroneous `OMM Mermaid 키워드` finding on line 4. The invariant is that adding valid diagram metadata preserves every node-ID finding and changes its source line only by the number of inserted lines. Metadata and the initial diagram declaration must produce no findings. Genuine reserved vertices must remain detectable. [C1, C2, C5]

Trigger: recurrence, rounds 1, 2, 6, 7, 8.

- [P1] [P1] tool/doc_lint.py:303 — Valid Mermaid YAML front matter causes the diagram header to be reported as a reserved node ID

## Failed fixes

- Round 1, 0782766. Checking the first identifier on each line missed right-hand endpoints and chained declarations. [C3]
- Round 2, f0c6369. Expanding recognition through edge and node lookarounds recovered ordinary endpoints but omitted invisible links and inline classes. [C3]
- Round 6, a0053a8. Adding invisible links and more node suffixes still required an uninterrupted dotted edge, missing `source -. note .-> end[Result]`. [C3]
- Round 7, 91b173f. Normalizing labeled dotted edges left equivalent solid and thick forms outside the lookahead model. [C3]
- Round 8, 7341e21. The cycle 1 repair replaced the lookahead model with a stateful chain scanner. That addressed the reported edge failures. Its entry point still begins at character zero and treats every non-boundary statement as consuming the initial-header exemption. The existing parameterized tests prepend `graph TD` before every exercise, and the separate header test covers a leading comment. Neither exercises metadata before the header. [C2, C4, C5]

## Sources

### S1 — Architecture scan prompt

- URL: tool/prompts/architecture-scan.md
- Retrieved: 2026-12-12
- Locator: Lines 18-24
- Fragment: Prefer `graph TD` so diagrams remain readable in a narrow app pane; use `graph LR` only for a short pipeline. ... Never use Mermaid keywords such as `graph`, `flowchart`, `subgraph`, or `end` as node IDs; use names such as `evidence-graph` instead.
- Applicability: The same word is legitimate in the diagram declaration and prohibited in a node-ID position.
- Counterevidence: The prompt does not define Mermaid front matter syntax or require a general syntax validator.
- Validation: A valid header produces no finding while a reserved vertex immediately beneath it does.

### S2 — Current Mermaid keyword scanner and OMM lint entry point

- URL: tool/doc_lint.py
- Retrieved: 2026-12-12
- Locator: Lines 169-183, 247-275, 294-325 and 342-349
- Fragment: first = True
    depth = pos = 0
...
            if (first and _HEADER.match(text, pos)) or _DIRECTIVE.match(text, pos):
                pos = _directive_end(text, pos)
...
            else:
                pos = _chain(text, pos, nodes)
            first = False
...
    line, previous = 1, 0
    for offset, name in nodes:
        line += text.count("\n", previous, offset)
        yield line, name
        previous = offset
- Applicability: The scanner initializes the cursor before metadata and consumes the first-statement exemption independently of successful vertex recognition. Its absolute-offset reporting already supports skipping a prefix.
- Counterevidence: Blank lines and `%%` comments take the boundary branch, so they do not consume the exemption. The defect is specific to input entering the non-boundary branch before the header.
- Validation: Trace `first`, `pos`, `depth` and collected node offsets on the paired round 8 fixtures before and after the change.

### S3 — Mermaid lint regression fixtures

- URL: tool/test_lint.py
- Retrieved: 2026-12-12
- Locator: Lines 528-622, especially 556-559, 581-589 and 599-622
- Fragment: (folder / "diagram.mmd").write_text("graph TD\n" + line, encoding="utf-8")
...
        '%% comment\nflowchart\nnode["`first\nend[example]`"] --> graph\nflowchart\n', encoding="utf-8")
    findings = omm_structure(tmp_path)
    assert len(findings) == 2
    for (_, message), location in zip(findings, ("diagram.mmd:4", "diagram.mmd:5")):
        assert location in message
- Applicability: The main table exercises statement parsing after an already-recognized header. The separate complete-document test establishes that locations and subsequent header-shaped IDs must survive.
- Counterevidence: The suite covers many edge and malformed-statement cases. Absence of leading YAML coverage does not invalidate those checks.
- Validation: Add independent complete-document fixtures and paired prefix-invariance assertions without weakening the current table.

### S4 — F7 cycle 1 research and recorded repair results

- URL: docs/research/review-agent-text-audit-and-enforce-f7-1.md
- Retrieved: 2026-12-12
- Locator: Failed fixes, lines 13-18. Experiment and Result, lines 196-216. Unresolved limits, lines 218-220.
- Fragment: Round 6 repair -> Round 7 (91b173f): Added a bespoke pre-pass regex `DOTTED_EDGE = re.compile(r"-\.(?:-|[^;]*?\.-)")` to collapse dotted labeled edges to `-.-` before `MERMAID_NODE`. ... `test_mermaid_keywords_only_in_node_positions` passed 69 cases, including the original 27. ... These observations cover the tested flowchart forms. They do not establish full Mermaid grammar compatibility.
- Applicability: Documents the progression from local pattern extensions to a chain scanner and explicitly limits the previous validation to tested forms.
- Counterevidence: It is a draft record of previous execution. Its green results do not independently verify the present head or YAML support.
- Validation: Retain all prior regression cases and add a separate dimension for document prefixes.

### S5 — Locked Mermaid dependency

- URL: web/package-lock.json
- Retrieved: 2026-12-12
- Locator: Lines 6062-6065, node_modules/mermaid
- Fragment: "node_modules/mermaid": {
      "version": "12.1.0",
      "resolved": "https://registry.npmjs.org/mermaid/-/mermaid-12.1.0.tgz"
- Applicability: Identifies the upstream version against which delimiter behavior should be compared.
- Counterevidence: A lockfile identifies the intended dependency resolution. It does not establish what an individual running machine has installed.
- Validation: Use the 12.1.0 source and tests as the comparison baseline and revisit them when the lockfile changes.

### S6 — Architecture diagram rendering

- URL: web/src/components/Architecture.tsx
- Retrieved: 2026-12-12
- Locator: Lines 6-8, 23-36 and 73-90
- Fragment: const { default: mermaid } = await import('mermaid')
...
        const result = await mermaid.render(`architecture${id}g${ticket}`, diagram)
- Applicability: The app delegates diagram processing to Mermaid after replacing supported human labels. The example's unquoted title and fences survive that replacement.
- Counterevidence: The translation overlay can change quoted or pipe-delimited text. It does not establish byte-for-byte identity for every diagram.
- Validation: Check the plain-title reproduction against the same Mermaid version used by this component.

### S7 — Mermaid Diagram Syntax — Frontmatter for diagram code

- URL: https://mermaid.js.org/intro/syntax-reference.html
- Retrieved: 2026-12-12
- Locator: Frontmatter for diagram code, opening paragraph and example
- Fragment: Frontmatter is the term for adding YAML metadata at the start of code. ... This 'triple dash' MUST be the only character on the first line.
- Applicability: Establishes the documented leading-metadata form in the review's example.
- Counterevidence: The public syntax description is stricter about the first line than the pinned implementation's indentation support. Malformed YAML can still break rendering.
- Validation: Use the documented two-fence form with a title and a valid flowchart header as the minimum passing fixture.

### S8 — Mermaid 12.1.0 — diagram preprocessing

- URL: https://raw.githubusercontent.com/mermaid-js/mermaid/mermaid@12.1.0/packages/mermaid/src/preprocess.ts
- Retrieved: 2026-12-12
- Locator: preprocessDiagram, lines 54-84
- Fragment: const normalizedCode = cleanupText(code);
  const frontMatterResult = processFrontmatter(normalizedCode);
  const directiveResult = processDirectives(frontMatterResult.text);
- Applicability: Shows that front matter extraction precedes directive handling. The following code calculates `frontmatterLineOffset` from removed newlines for source mapping.
- Counterevidence: The renderer also performs unrelated HTML, directive and configuration processing that this ID linter does not need to reproduce.
- Validation: Compare keyword identities and original line locations before and after adding a valid metadata prefix.

### S9 — Mermaid 12.1.0 — front matter extent matcher

- URL: https://raw.githubusercontent.com/mermaid-js/mermaid/mermaid@12.1.0/packages/mermaid/src/diagram-api/regexes.ts
- Retrieved: 2026-12-12
- Locator: frontMatterRegex and matchFrontMatter, lines 1-10 and 96-180
- Fragment: export const frontMatterRegex = /^([^\S\n\r]*)-{3}\s*[\n\r](.*?)[\n\r]\1-{3}\s*[\n\r]+/s;
...
if (lastClosingFence === -1) {
    return undefined;
  }
- Applicability: The published expression specifies the anchored opening, horizontal indent capture, matching closing indent and required line breaks. The internal scanner implements these conditions with bounded forward passes, choosing the longest viable opening and first subsequent closing fence.
- Counterevidence: The exported regex is retained for compatibility and has quadratic backtracking behavior. Its literal translation is unsuitable as the implementation recommendation.
- Validation: Exercise matching and mismatched indents, trailing whitespace, multiline scalar contents, blank runs, repeated delimiters and absence of a completed leading block.

### S10 — Mermaid 12.1.0 — front matter extraction regression tests

- URL: https://raw.githubusercontent.com/mermaid-js/mermaid/mermaid@12.1.0/packages/mermaid/src/diagram-api/frontmatter.spec.ts
- Retrieved: 2026-12-12
- Locator: extractFrontmatter tests, lines 3-100
- Fragment: returns text unchanged if frontmatter lacks closing delimiter ... handles empty frontmatter ... does not try to parse frontmatter at the end
- Applicability: Provides upstream controls for missing closing delimiters, empty blocks, trailing blocks, multiple delimiters and indented triple dashes in multiline strings.
- Counterevidence: These tests exercise extraction independently of flowchart parsing. The repository must separately assert the keyword and source-line contract.
- Validation: Adapt these inputs into Python boundary tests and append both valid and deliberately prohibited node IDs.

### S11 — Shared wiki Markdown front matter reader

- URL: tool/wiki/wikilib.py
- Retrieved: 2026-12-12
- Locator: front_matter, lines 17-44
- Fragment: if not text.startswith("---"):
        if strict:
            raise ValueError("front matter가 없다")
        return {}, text
    end = text.find("\n---", 3)
...
    return (meta if isinstance(meta, dict) else {}), text[end + 4 :].lstrip("\n")
- Applicability: Explains why the helper already imported by `doc_lint.py` cannot directly supply Mermaid's precise source extent.
- Counterevidence: It is suitable for ordinary wiki front matter and would happen to split the review's simple example.
- Validation: Distinguish an empty closed block from a missing block and verify indentation and original line locations independently of parsed mapping truthiness.

### S12 — Mermaid 12.1.0 — extraction and YAML interpretation

- URL: https://raw.githubusercontent.com/mermaid-js/mermaid/mermaid@12.1.0/packages/mermaid/src/diagram-api/frontmatter.ts
- Retrieved: 2026-12-12
- Locator: extractFrontMatter, lines 23-64
- Fragment: const match = matchFrontMatter(text);
  if (!match) {
    return {
      text,
      metadata: {},
    };
  }
...
text: text.slice(match.length)
- Applicability: Separates recognition of the prefix extent from the interpretation of its YAML values. The ID linter needs the former.
- Counterevidence: Mermaid also dedents and parses YAML before returning the remaining text. Delimiter recognition alone cannot certify valid configuration.
- Validation: Check that an absent match leaves all input available and that a valid matched prefix shields its contents from vertex recognition.

### S13 — Mermaid 12.1.0 — render and parse preparation

- URL: https://raw.githubusercontent.com/mermaid-js/mermaid/mermaid@12.1.0/packages/mermaid/src/mermaidAPI.ts
- Retrieved: 2026-12-12
- Locator: processAndSetConfigs, lines 70-83. renderDiagram, lines 454-470.
- Fragment: const processed = preprocessDiagram(text);
...
const processed = processAndSetConfigs(text);
...
let code: DiagramCode = processed.code;
  text = code.cleaned;
- Applicability: Connects the preprocessing source to the renderer invoked by the architecture component.
- Counterevidence: Static inspection of the tagged source does not constitute a browser execution.
- Validation: Use a renderer comparison for valid front matter and test intentional ID violations through the repository's independent rule.

### S14 — Agent text audit — automated OMM constraints

- URL: docs/research/agent-text-audit.md
- Retrieved: 2026-12-12
- Locator: Architecture scan prompt inventory, line 240. OMM classification, lines 320-321 and 443 onward.
- Fragment: Read-only analyzer contract + JSON schema + Mermaid constraints (enforced on `.omm/` by `doc_lint.omm_structure`).
- Applicability: The audit attributes the mechanical rule to the Python OMM check, making its false positives relevant to the acceptance criteria.
- Counterevidence: The audit is a statement of intended coverage. It is not independent proof that every supported input has been tested.
- Validation: Require both the new fixtures and clean repository lint before treating this failure as resolved.

## Claims

- C1 (source; S1, S2, S14): The repository permits `graph TD` as a declaration and prohibits Mermaid keywords in node-ID positions. The audit assigns enforcement to `doc_lint.omm_structure`.
- C2 (source; S3): The main regression table inserts the header before the tested text. The separate initial-header test covers a comment, multiline label and later reserved IDs, without a YAML prefix.
- C3 (interpretation; S4): The earlier repairs repeatedly extended a pattern-based endpoint model to cover a newly exposed edge or suffix form, leaving neighboring grammar forms uncovered.
- C4 (source; S3, S4): Cycle 1 records successful validation of the chain scanner for its tested forms and explicitly disclaims complete grammar compatibility. Current fixtures retain the previously failing solid and thick examples.
- C5 (interpretation; S2, S3, S4): The opening metadata delimiter consumes the current scanner's initial-header exemption even when `_chain` finds no vertex. The subsequent header is consequently interpreted as a node. This explains the round 8 false positive independently of the round 7 edge repairs.
- C6 (source; S5, S6, S7, S8, S13): The application renders through Mermaid, locked to 12.1.0. The documented leading YAML form is processed before the diagram body on the tagged renderer path.
- C7 (source; S5, S7, S9, S10): Mermaid 12.1.0 uses a leading-only matcher with corresponding indentation and required line breaks, including special handling for whitespace runs and multiple delimiters. The implementation accepts some indentation beyond the public guide's minimal example.
- C8 (source; S10, S12): Upstream extraction preserves unmatched input, recognizes a properly delimited empty block, and leaves trailing metadata-like text alone.
- C9 (interpretation; S2, S3, S8, S9, S10): Initializing the flowchart cursor after a complete leading prefix while retaining absolute offsets should preserve the existing body scanner and original source line reporting. Paired prefixed and unprefixed fixtures can directly falsify this prediction.
- C10 (interpretation; S9, S10, S11): The shared wiki front matter helper has different delimiter and whitespace semantics from the pinned Mermaid matcher. A dedicated extent helper is the narrower repair.
- C11 (interpretation; S1, S7, S12): Recognizing the front matter boundary is sufficient for the proposed reserved-ID check. This does not establish that the YAML itself is valid or that Mermaid will render every fenced document.

## Core theory

Mermaid documents YAML front matter as metadata at the beginning of diagram code, enclosed by triple-dash delimiters. The locked Mermaid 12.1.0 implementation normalizes line endings, extracts front matter, processes directives and cleans comments before diagram processing. It separately retains a line offset for mapping positions to the original source. Its front matter matcher is anchored at the beginning, requires a matching closing fence at the opening indentation, and distinguishes an indented fence inside a multiline YAML scalar. Its tests require unchanged input when the closing delimiter is absent or metadata appears at the end. These are document-level conditions that precede the flowchart grammar. [C6, C7, C8]

## Applicability

In `tool/doc_lint.py:294-324`, introduce a small Mermaid-specific helper that returns the absolute end offset of a complete leading front matter block, or zero when there is no match. Initialize `pos` from that helper while retaining `first = True` and `depth = 0`. Match the opening fence at the beginning of the document, capture its horizontal indentation, and recognize a closing fence only at that same indentation with the required trailing whitespace and line break. Follow the pinned matcher's handling of blank lines and multiple possible fences. Use a forward scan with bounded passes. Leave the original text intact and retain `line, previous = 1, 0`, so the existing newline count includes skipped metadata exactly once. Do not feed YAML content to `_chain`, `_directive_end` or subgraph depth tracking. No changes to edge recognition, the renderer, prompt wording or orchestration are indicated. [C5, C7, C9, C10]

## Hypothesis

The remaining defect is a missing document preprocessing step at the entry to `_mermaid_keywords`. The scanner starts in flowchart statement mode before locating the diagram body. The opening `---` reaches `_chain`, where `_ID` cannot match its initial double dash. Even though no vertex was consumed, line 313 unconditionally sets `first = False`. Subsequent YAML lines also enter the statement scanner. By line 4 the header exemption is unavailable, so `_chain` records `graph` as a reserved vertex. The earlier chain repair should be retained. A bounded, leading-only front matter scan should establish the initial cursor before any flowchart state changes. [C5, C6, C7]

## Counterevidence

- Cycle 1 records 69 passing node-position cases, a passing header/location test, 186 passing lint tests, 15 clean tracked diagrams and 864 successful combinations. This supports the current chain scanner for the tested forms. Those results do not establish front matter coverage. [C4]
- The public syntax guide requires a triple dash alone on the first line. Mermaid 12.1.0 additionally implements matching horizontal indentation and whitespace handling. A strict literal-only interpretation of the guide would cover the reported example while omitting forms accepted by the pinned implementation. [C6, C7]
- The repository's wiki YAML helper already handles ordinary front matter. Its delimiter search and body trimming differ from Mermaid's matching rules, and its empty metadata result cannot distinguish every valid empty block from absent metadata. [C8, C10]
- The renderer's acceptance of YAML does not imply that every malformed YAML document should be accepted by the linter. This finding concerns reserved node IDs, and the current check has no general YAML-validation responsibility. [C1, C6, C11]

## Alternatives

- Retain `first` until a header matches. This would allow later header-shaped reserved vertices to evade detection and would continue interpreting YAML as flowchart content. The current tests deliberately require a later standalone `flowchart` to be reported. [C2, C5]
- Ignore individual `---` lines or toggle metadata mode whenever one occurs. YAML content would still consume state in the first approach. The second could suppress genuine vertices after an unterminated opener or a delimiter occurring inside the diagram. [C7, C8]
- Strip the prefix and pass the shortened string to the current scanner. This can work with explicit line-offset compensation. Starting the cursor in the original text is simpler because the scanner already stores absolute node offsets. [C5, C9]
- Reuse `wiki.front_matter` directly. Its `startswith` and substring search accept delimiter prefixes, its closing search does not implement matching indentation, and it trims leading newlines from the body. A Mermaid-specific extent matcher avoids changing shared wiki behavior. [C10]
- Invoke Mermaid through Node for every linted diagram. The renderer is useful as a development reference, but the Python lint path should retain precise per-ID diagnostics, including multiple findings and recovery after malformed statements. A renderer parse result alone does not supply that contract. [C2, C4, C6]

## Experiment

First add complete-document fixtures through `omm_structure(tmp_path)` in `tool/test_lint.py`, without the parameterized test's automatic header prefix. On 7341e21, reproduce the review's five-line document `---\ntitle: Example\n---\ngraph TD\n  source --> target\n` and record the unexpected line-4 `graph`. Change only the target to `end[Result]` and require exactly one finding for `end` at `diagram.mmd:5`. After introducing the prefix-offset helper, require both cases to pass. Then compare each existing full diagram D with a prefixed version P+D, asserting the same ordered keywords and line numbers shifted by exactly `P.count('\n')`. Include `flowchart LR`, comments between metadata and header, an empty block `---\n\n---\n`, nested config, a multiline YAML title containing an indented `---` and reserved-looking text, a later standalone `flowchart`, and the round 7 solid/thick chains. Include a CRLF file through the actual file-reading path. Test the helper separately with an unclosed opener, a mismatched closing indentation, an inline `---` substring and delimiters after the diagram starts. These must not discard the remaining document. Confirm that an unclosed opener cannot hide a later genuine reserved vertex. Compare the boundary fixtures with the pinned Mermaid 12.1.0 front matter tests, especially the multiple-delimiter cases. Run the `mermaid` selection in `tool/test_lint.py` first, then the full file and `python tool/lint.py --check`. The server owns the `python -m ruff check tool laya` round check. The hypothesis is refuted if beginning at the correct body offset still produces the header finding, changes the ordered endpoint findings, or loses original line locations. [C2, C5, C7, C8, C9]

## Result

Draft observations on Windows 11 with Python 3.13.9. Commit `2ff44930`
retained the scanner from `7341e219`. Eight added cases failed before the
repair. With LF and CRLF the scanner flagged the header on line 4, even
when the only reserved vertex appeared on line 5.

The commit “Skip leading Mermaid front matter without shifting node diagnostics”
contains scanner blob `54a156728e34` and test blob `c10f2783902e`.
`test_mermaid_front_matter_keeps_only_real_vertex_findings` now reports
nothing for the valid file and only the line 5 vertex for the other file.
`test_mermaid_metadata_only_shifts_vertex_locations`,
`test_mermaid_body_starts_after_only_a_complete_leading_block` and
`test_mermaid_unclosed_front_matter_keeps_later_vertices` passed.
The Mermaid selection passed all 90 cases.

Five prefixes applied to 85 documents, including all 15 tracked diagrams,
preserved keyword order in all 425 comparisons. Each finding moved by
exactly the number of lines added. The installed Mermaid 12.1.0 matcher
agreed on all 7,218 tested offsets, including repeated delimiters. In offline
Chromium 149.0.7827.55 the same Mermaid version rendered the valid example
as an SVG with two nodes and one edge. The scanner checks the extent of
the prefix and leaves YAML interpretation to the renderer.

## Unresolved limits

This is a read-only diagnosis based on the supplied review reproduction, current repository sources and the upstream source tagged mermaid@12.1.0. No files were edited and no tests or renderer executions were performed in this research turn. Cycle 1 test results are historical observations. The proposed helper identifies the extent of front matter without validating YAML semantics. Exact parity for unusual whitespace runs, repeated fences and future Mermaid versions requires differential fixtures. Other flowchart grammar gaps remain possible and are outside this specific diagnosis.
