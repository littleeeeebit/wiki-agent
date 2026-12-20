import { useEffect, useRef, useState } from 'react'
import { Btn } from '@/components/Modal'
import { get } from '@/lib/api'
import { api, type ChapterArtifact, type ChapterItem, type ChaptersView } from '@/lib/oneshot'

const labels = {
  resolved: ['해결됨', 'text-st-ready'], root_cause: ['원인 지점', 'text-destructive'],
  cascaded: ['앞단 영향 (보류)', 'text-muted-foreground'], running: ['진행 중', 'text-st-work'],
  pending: ['대기', 'text-muted-foreground'],
}
const field = 'w-full min-w-0 rounded-md border border-border bg-background px-2 py-1 text-sm'
type Props = { repo: string; head: string; runN: number | null; live?: boolean }
type Save = (request: Promise<ChaptersView>) => Promise<boolean>

function Preview({ item, url }: { item: ChapterArtifact; url: string }) {
  const [text, setText] = useState('불러오는 중…')
  useEffect(() => {
    if (item.kind !== 'text' && item.kind !== 'json') return
    let active = true
    void get(url).then((r) => {
      if (!r.ok) throw new Error()
      return r.text()
    }).then((value) => { if (active) setText(value) })
      .catch(() => { if (active) setText('산출물을 읽을 수 없습니다.') })
    return () => { active = false }
  }, [item.kind, url])
  return <figure className="min-w-0 space-y-1">
    <figcaption className="break-all text-xs">{item.name} {item.summary}</figcaption>
    {item.kind === 'audio' ? <audio className="max-w-full" controls preload="none" src={url} aria-label={item.name} />
      : item.kind === 'video' ? <video className="max-h-80 max-w-full" controls preload="metadata" src={url} aria-label={item.name} />
      : item.kind === 'image' ? <img className="max-h-80 max-w-full object-contain" src={url} alt={item.summary || item.name} />
      : <pre className="max-h-56 overflow-auto whitespace-pre-wrap break-all rounded-md bg-muted p-3 text-xs">{text}</pre>}
  </figure>
}

function FocusForm({ repo, row, n, save, close }: {
  repo: string; row: ChapterItem; n: number | null; save: Save; close: () => void
}) {
  const [error, setError] = useState('')
  return <form className="grid gap-2 rounded-md bg-muted p-3" onSubmit={async (event) => {
    event.preventDefault()
    const values = new FormData(event.currentTarget)
    const read = (key: string) => String(values.get(key) ?? '').trim()
    const start = read('start'), end = read('end')
    const title = read('title'), symptom = read('symptom')
    if (!title || !symptom) {
      setError('제목과 증상 설명을 입력하세요.')
      return
    }
    if ((start || end) && (!start || !end || !Number.isFinite(+start) || !Number.isFinite(+end) || +start < 0 || +end <= +start)) {
      setError('시작과 끝을 모두 입력하고 끝을 시작보다 크게 지정하세요.')
      return
    }
    setError('')
    const saved = await save(api.addFocusCase(repo, {
      chapter_id: row.id, episode_id: row.episode, source_run_n: n, title, symptom,
      slice: { start_s: start ? +start : null, end_s: end ? +end : null, query: read('query'), items: [] },
    }))
    if (saved) close()
  }}>
    <label>제목<input name="title" required maxLength={80} className={field} /></label>
    <label>증상 설명<textarea name="symptom" required maxLength={2000} className={field} /></label>
    <div className="grid grid-cols-2 gap-2">
      <label>시작 초 (선택)<input type="number" step="any" min="0" name="start" className={field} /></label>
      <label>끝 초 (선택)<input type="number" step="any" min="0" name="end" className={field} /></label>
    </div>
    <label>테스트 입력 (선택)<input name="query" maxLength={2000} className={field} /></label>
    {error && <p role="alert" className="text-destructive">{error}</p>}
    <div><Btn type="submit" tone="primary">집중 테스트 저장</Btn></div>
  </form>
}

function Checklist({ repo, head, runN, live }: Props) {
  const [view, setView] = useState<ChaptersView>()
  const [open, setOpen] = useState<Record<string, boolean>>({})
  const [editing, setEditing] = useState('')
  const [busy, setBusy] = useState(false)
  const [fetchError, setFetchError] = useState('')
  const [actionError, setActionError] = useState('')
  const revision = useRef(0)
  useEffect(() => {
    let active = true
    let timer: number | undefined
    async function refresh() {
      const before = revision.current
      try {
        const data = await api.chapters(repo, runN)
        if (active && before === revision.current) {
          setView(data)
          setFetchError('')
        }
      } catch (e) {
        if (active && before === revision.current) setFetchError(String(e))
      }
      if (live && active) timer = window.setTimeout(refresh, 4000)
    }
    void refresh()
    return () => { active = false; clearTimeout(timer) }
  }, [repo, runN, live])
  const save: Save = async (request) => {
    setBusy(true)
    setActionError('')
    try {
      const saved = await request
      revision.current++ // Discard reads started before this write finished.
      setView(saved)
      setFetchError('')
      return true
    } catch (e) {
      setActionError(String(e))
      return false
    } finally {
      setBusy(false)
    }
  }
  if (!view) return fetchError ? <p role="alert" className="text-destructive">{fetchError}</p> : null
  const chapter = (id?: string | null) => {
    const i = view.chapters.findIndex((c) => c.id === id)
    return i < 0 ? id : `${i + 1}장 ${view.chapters[i].title}`
  }
  const n = view.run_n
  return <section aria-label="파이프라인 챕터" className="min-w-0 space-y-3 rounded-lg border border-border bg-card p-4 text-sm">
    <header className="flex flex-wrap items-baseline justify-between gap-1">
      <h3 className="font-semibold tabular-nums">파이프라인 챕터 · 해결 {view.resolved_count} / {view.total_count}</h3>
      <span className="text-xs text-muted-foreground">{n && `${n}회차 · `}{view.head !== head && '이전 빌드 · '}
        {view.derived ? '설계/스모크에서 자동 분리됨' : '실측 계획에 명시됨'}</span>
    </header>
    {view.root_cause && <strong className="block text-destructive">현재 원인 지점 · {chapter(view.root_cause)} {view.pinned_cause && '(고정)'}</strong>}
    {fetchError && <p role="alert" className="text-destructive">{fetchError}</p>}
    {actionError && <p role="alert" className="text-destructive">{actionError}</p>}
    <fieldset disabled={busy} className="min-w-0">
      <ol className="divide-y divide-border">
        {view.chapters.map((row) => {
          const [label, color] = labels[row.state]
          const expanded = open[row.id] ?? row.state === 'root_cause'
          const pinned = view.pinned_cause === row.id
          return <li key={row.id}>
            <button type="button" className="flex w-full flex-wrap items-center gap-2 py-2 text-left hover:bg-muted"
              aria-expanded={expanded} onClick={() => setOpen({ ...open, [row.id]: !expanded })}>
              <span aria-hidden>{expanded ? '▾' : '▸'}</span>
              <span className="flex-1 break-words font-medium">{chapter(row.id)}</span>
              {row.blocked_by && <span className="text-xs text-muted-foreground">{chapter(row.blocked_by)} 해결 후 재검사</span>}
              <span className={`rounded bg-muted px-2 py-0.5 text-xs font-medium ${color}`}>{label}</span>
            </button>
            {expanded && <div className="space-y-2 break-words pb-4 pl-4">
              {row.error && <p className="text-destructive">{row.error}</p>}
              {row.summary && <p>{row.summary}</p>}
              {!!row.failed_metrics.length && <p>실패한 지표 · {row.failed_metrics.join(', ')}</p>}
              {!!row.owns.length && <p className="break-all text-xs text-muted-foreground">담당 경로 · {row.owns.join(', ')}</p>}
              {n && row.artifacts.map((a) => <Preview key={a.name} item={a} url={api.chapterArtifactUrl(repo, n, row.id, a.name)} />)}
              <div className="flex flex-wrap gap-2">
                {n && <Btn onClick={() => void save(api.pinChapterCause(repo, n, pinned ? null : row.id))}>
                  {pinned ? '원인 고정 해제' : '이 챕터를 원인으로 고정'}</Btn>}
                <Btn aria-expanded={editing === row.id} onClick={() => setEditing(editing === row.id ? '' : row.id)}>
                  {editing === row.id ? '취소' : '집중 테스트로 따기'}</Btn>
              </div>
              {editing === row.id && <FocusForm repo={repo} row={row} n={n} save={save} close={() => setEditing('')} />}
            </div>}
          </li>
        })}
      </ol>
      {view.focus_cases.filter((c) => c.status !== 'archived').map((c) => {
        const passed = c.status === 'passed'
        return <article key={c.id} className="space-y-1 break-words border-t border-border py-3">
          <div className="text-xs text-muted-foreground">집중 테스트 · {chapter(c.chapter_id)} · {passed ? '통과' : '활성'}</div>
          <strong>{c.title}</strong>
          <p>{c.symptom}</p>
          <p>{c.slice.start_s != null && `${c.slice.start_s}–${c.slice.end_s}초 `}{c.slice.query}</p>
          <div className="flex gap-2">
            <Btn onClick={() => void save(api.updateFocusCase(repo, c.id, { status: passed ? 'active' : 'passed' }, n))}>
              {passed ? '다시 활성화' : '통과 표시'}</Btn>
            <Btn onClick={() => { if (window.confirm('이 집중 테스트를 삭제할까요?')) void save(api.deleteFocusCase(repo, c.id, n)) }}>삭제</Btn>
          </div>
        </article>
      })}
    </fieldset>
  </section>
}

export function OneshotChapters(props: Props) {
  return <Checklist key={`${props.repo}-${props.head}-${props.runN}`} {...props} />
}
