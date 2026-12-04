import { memo, useContext } from 'react'
import Markdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import { Candidates } from '@/components/Candidates'
import { Picture } from '@/components/Picture'
import { IMAGE, InLink, keepSources } from '@/lib/picture'
import { fileLink } from '@/lib/links'
import type { OpenCitation, ReviewSource } from '@/lib/api'

// Inline code that looks like a citation: `tool/main/app.py:118`, `docs/x.md`, a
// git commit identifier.
const FILE = /^([\w./-]+\.(?:py|md|ts|tsx|js|json|toml|ya?ml|cmd|txt|css|html|jsonl))(?::(\d+)(?:[-–]\d+)?)?$/
const SHA = /^[0-9a-f]{7,40}$/
// The same citation written bare. The prompt asks for inline code, but haiku
// also writes `craft/x.md:16` without the backticks — a line number is what
// tells it from a file merely named. `query.CITE` counts it for the draft.
const BARE = /((?<![\w./-])[\w./-]+\.(?:py|md|ts|tsx|js|json|toml|ya?ml|cmd|txt|css|html|jsonl):\d+(?:[-–]\d+)?)/

type Node = { type: string; value?: string; children?: Node[] }

/** Bare citations in the parsed text become inline code. On the tree, not the
 *  string: a link's destination and every kind of code block are not text
 *  nodes, so they stay as written. A link's own text is left alone too. */
function citations(node: Node, pattern: RegExp) {
  if (!node.children || node.type === 'link' || node.type === 'linkReference') return
  node.children = node.children.flatMap((child) => {
    if (child.type !== 'text') {
      citations(child, pattern)
      return [child]
    }
    // Split on the one capture group: odd parts are the citations.
    return (child.value ?? '').split(pattern)
      .map((value, i) => ({ type: i % 2 ? 'inlineCode' : 'text', value }))
      .filter((part) => part.value)
  })
}
const remarkCitations = () => (node: Node) => citations(node, BARE)

// The review protocol accepts any repository filename, including extensionless files.
const FINDING_PATH = /(?<=^\[P[012]\] )([^\s`]+:\d+)(?=\s|$)/m
const remarkReviewCitations = () => (node: Node) => citations(node, FINDING_PATH)

export type AnswerProps = {
  text: string
  korean: boolean
  remote: string
  onPeek: OpenCitation
  review?: ReviewSource
  onDecide?: (candidate: string, target: 'wiki' | 'claude_md' | 'drop') => Promise<string>
}

/** The answer body. Tables and code blocks arrive often, and gfm holds those.
 *
 *  Links open in a new tab. Almost every link in an answer is a commit
 *  permalink, and the conversation must not disappear while the person is
 *  off comparing against the original.
 *
 *  Inline code shaped like a path or a SHA becomes clickable — "all the way
 *  to the original". A path opens that line in the side drawer; a SHA goes to
 *  GitHub.
 *
 *  Memoized: a running turn re-renders the whole pane on every event, and
 *  parsing every earlier answer and step again held the page ~0.4 s an event. */
export const Answer = memo(function Answer({ text, korean, remote, onPeek, onDecide, review }: AnswerProps) {
  const open = (path: string, line: number) => onPeek(path, line, review)
  return (
    <div className="prose-answer">
      <Markdown
        remarkPlugins={review ? [remarkGfm, remarkReviewCitations, remarkCitations] : [remarkGfm, remarkCitations]}
        urlTransform={(href, key) => fileLink(href) ? href : keepSources(href, key)}
        components={{
          img: ({ src, alt }) => <Picture src={typeof src === 'string' ? src : undefined} alt={alt} />,
          a: function Anchor({ href, children }) {
            // A link inside a link's text (a footnote reference in it) stays words: anchors do not nest.
            if (useContext(InLink)) return <span>{children}</span>
            const file = fileLink(href ?? '')
            // A picture inside the link, however deep in its formatting, is its content and opens the link.
            const text = <InLink.Provider value>{children}</InLink.Provider>
            const cite = file && <button type="button" className="cite" onClick={() => open(file.path, file.line)}>
              {text}
            </button>
            // Agents link a result picture more often than they embed it: drawn, with the link where it cannot be.
            if (file && IMAGE.test(file.path)) return <Picture src={file.path} fallback={cite}
              alt={typeof children === 'string' ? children : file.path.split('/').pop()} />
            return cite || <a href={href} target="_blank" rel="noreferrer">{text}</a>
          },
          table: ({ children }) => (
            <div className="overflow-x-auto">
              <table>{children}</table>
            </div>
          ),
          pre: ({ node, children }) => {
            const code = node?.children[0]
            const classes = code?.type === 'element' && code.properties.className
            if (review && Array.isArray(classes) && classes.includes('language-finding-meta')) {
              return <details><summary>발견 메타데이터 원문</summary><pre>{children}</pre></details>
            }
            return <pre>{children}</pre>
          },
          code: function Code({ className, children }) {
            const raw = String(children ?? '').replace(/\n$/, '')
            // Inside a link's text a citation is the link's words: a control of its own would sit in the anchor
            // and one click would trigger both.
            const inLink = useContext(InLink)
            if (inLink && !className) return <code>{children}</code>

            // A ```retro-candidates fence: the retro's candidates, which get
            // buttons. `korean` goes in because the translator protects a
            // fence byte for byte, so the overlay on the answer never reaches
            // inside this one — and these are the lines a person decides on.
            if (className === 'language-retro-candidates') {
              return onDecide ? (
                <Candidates raw={raw} korean={korean} onDecide={onDecide} />
              ) : (
                <code className={className}>{raw}</code>
              )
            }
            // Every other fence stands as it is.
            if (className || String(children).endsWith('\n')) return <code className={className}>{children}</code>

            // Review locations are literal Git filenames, so percent strings must survive.
            const location = review && raw.match(/^([^\s]+):(\d+)$/)
            if (location) return <button type="button" className="cite"
              onClick={() => open(location[1], Number(location[2]))}>{raw}</button>
            const linked = fileLink(raw)
            const file = raw.match(FILE)
            if (linked && !file) return <button type="button" className="cite"
              onClick={() => open(linked.path, linked.line)}>{raw}</button>
            if (file) {
              const line = file[2] ? Number(file[2]) : 1
              return (
                <button
                  type="button"
                  onClick={() => open(file[1], line)}
                  className="cite"
                  title="이 자리를 본다"
                >
                  {raw}
                </button>
              )
            }
            if (remote && SHA.test(raw)) {
              return (
                <a href={`${remote}/commit/${raw}`} target="_blank" rel="noreferrer" className="cite">
                  {raw}
                </a>
              )
            }
            return <code>{children}</code>
          },
        }}
      >
        {text}
      </Markdown>
    </div>
  )
})
