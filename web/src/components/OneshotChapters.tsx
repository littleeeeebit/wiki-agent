import { useEffect, useRef, useState } from 'react'
import { ArchitectureDiagram } from './ArchitectureDiagram'
import { useTheme } from '@/lib/theme'
import { useDrawing } from './useDrawing'
import { Btn } from '@/components/Modal'
import { get } from '@/lib/api'
import { api, type ChapterArtifact, type ChapterItem, type ChaptersView } from '@/lib/oneshot'

const labels = {
  resolved: ['해결됨', 'text-st-ready'], root_cause: ['원인 지점', 'text-destructive'],
  cascaded: ['앞단 영향·보류', 'text-muted-foreground'], running: ['진행 중', 'text-st-work'],
  pending: ['대기', 'text-muted-foreground'],
}
const field = 'w-full min-w-0 rounded-md border border-border bg-background px-2 py-1 text-sm'
type Props = { repo: string; head: string; runN: number | null; stageTestTs?: number; episode?: string; live?: boolean; locked?: boolean; missingInputs?: boolean }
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

function Checklist({ repo, head, runN, live, locked, missingInputs, episode }: Props) {
  const [view, setView] = useState<ChaptersView>()
  const [parent, drill] = useState('')
  const [chosen, choose] = useState('')
  const pages = view?.pages ?? []
  const [fallback, switchEpisode] = useState('')
  const episodes = pages.filter(p => !p.parent).map(p => p.episode)
  const root = view?.chapters.find(c => c.id === view.root_cause)
  const track = [episode, fallback, root?.episode].find(id => id && episodes.includes(id)) ?? episodes[0]
  const page = pages.find(p => p.episode === track && (p.parent ?? '') === parent)
  const [theme] = useTheme()
  const { svg, renderError } = useDrawing(page?.diagram ?? '', theme)
  const [editing, setEditing] = useState('')
  const [busy, setBusy] = useState(false)
  const [fetchError, setFetchError] = useState('')
  const [actionError, setActionError] = useState('')
  const revision = useRef(0)
  useEffect(() => {
    let active = true
    let timer: number | undefined
    async function refresh() {
      let poll = live
      const before = revision.current
      try {
        const data = await api.chapters(repo, runN)
        if (!Array.isArray(data?.chapters)) throw new Error('단계 기록을 읽을 수 없습니다.')
        if (active && before === revision.current) {
          setView(data)
          setFetchError('')
        }
        poll ||= data.generation === 'generating'
      } catch (e) {
        if (active && before === revision.current) setFetchError(String(e))
      }
      if (poll && active) timer = window.setTimeout(refresh, 4000)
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
  const chapter = (id?: string | null) => view.chapters.find(c => c.id === id)?.title ?? id
  const visible = view.chapters.filter(c => !page || page.ids.includes(c.id))
  const row = visible.find(c => c.id === chosen) ?? visible.find(c => c.id === root?.id || c.id === root?.parent)
    ?? visible.find(c => c.state === 'running') ?? visible[0]
  if (!row) return <p>단계 기록을 기다리고 있습니다.</p>
  const n = view.run_n
  const pinned = view.pinned_cause === row.id
  const path = `pipeline/${track}`
  const children = pages.filter(p => p.episode === track && p.parent)
  const nodes = page?.nodes ?? {}
  const nodeId = (id: string) => Object.keys(nodes).find(k => nodes[k] === id) ?? id
  const stages = Object.fromEntries(visible.map(c => {
    const state = c.id === root?.parent ? 'root_cause' : c.state
    const progress = state === 'running' && c.percent != null ? ` ${c.percent}%` : ''
    const failures = c.failed_metrics.length ? ` · 지표 ${c.failed_metrics.length}개 실패` : ''
    return [nodeId(c.id), { state, badge: labels[state][0] + progress + failures }]
  }))
  const selected = stages[nodeId(row.id)]
  const test = async () => {
    setBusy(true)
    setActionError('')
    try {
      await api.chapterTest(repo, head, row.standalone ? row.id : undefined)
      window.dispatchEvent(new Event('spec-changed'))
    } catch (err) {
      setActionError(String(err))
    } finally {
      setBusy(false)
    }
  }
  const enter = (id: string) => { drill(id); choose(''); setEditing('') }
  return <section aria-label="파이프라인 챕터" className="pipeline min-w-0 space-y-3 border-t border-border p-4 text-sm">
    <header className="flex flex-wrap items-center justify-between gap-2">
      <h3 className="font-semibold tabular-nums">파이프라인 · 해결 {view.resolved_count} / {view.total_count}</h3>
      <span className="text-xs text-muted-foreground">{n && `${n}회차 · `}{view.head !== head && '이전 빌드 · '}
        {view.generation === 'generating' ? '한국어 지도 생성 중 · 실측 기록 표시' : view.generation === 'failed'
          ? '지도 생성 실패 · 실측 기록 표시' : view.derived ? '실측 기록 기반' : '단계별 증거 연결됨'}</span>
    </header>
    {(!episode || !episodes.includes(episode)) && episodes.length > 1 &&
      <div role="group" aria-label="실측 에피소드" className="flex flex-wrap gap-2">
        {episodes.map(id => <Btn key={id} aria-pressed={id === track} onClick={() => { switchEpisode(id); enter('') }}>
          {id}</Btn>)}
      </div>}
    {live && <p role="status" className="text-progress tabular-nums">실시간 체크포인트 · 산출물 {view.chapters.reduce((n, c) => n + c.artifacts.length, 0)}개</p>}
    {view.feedback?.map(f => <p key={f.ts} className="break-words text-wait">수정 요청 · {chapter(f.chapter_id) || '단계 미지정'} · {f.text}</p>)}
    {view.triage_required && <p className="text-wait">상류 단계부터 원인 확인 필요</p>}
    {view.last_diagnosis && <details className="break-words">
      <summary>최근 진단 · {view.last_diagnosis.ambiguous ? '주인 확인 필요' : chapter(view.last_diagnosis.root_cause)}</summary>
      <p>{view.last_diagnosis.why}</p>
      {view.last_diagnosis.checked_upstream.map(c => <p key={c.node} className={c.verdict === 'ok' ? 'text-ok' : 'text-warn'}>
        {chapter(c.node)} · {c.evidence}</p>)}
    </details>}
    {root && <strong className="block text-destructive">현재 원인 지점 · {root.title} {view.pinned_cause && '(고정)'}</strong>}
    {fetchError && <p role="alert" className="text-destructive">{fetchError}</p>}
    {actionError && <p role="alert" className="text-destructive">{actionError}</p>}
    {parent && <nav><button className="underline" type="button" onClick={() => enter('')}>전체 흐름</button> / {chapter(parent)}</nav>}
    <fieldset disabled={busy} className="min-w-0">
      <div className="pipeline-content">
        {page && !renderError ? svg ? <ArchitectureDiagram key={parent} svg={svg} path={path}
          childPaths={children.map(p => path + '/' + nodeId(p.parent!))}
          stages={stages} selected={nodeId(row.id)} select={id => choose(nodes[id] ?? id)}
          navigate={target => enter(nodes[target.slice(path.length+1)] ?? target.slice(path.length+1))} />
          : <p role="status">처리 흐름을 그리는 중…</p>
          : <div className="flex flex-col gap-2">{visible.map(c => <Btn key={c.id} onClick={() => choose(c.id)}>
            {c.title} · {labels[c.state][0]}</Btn>)}</div>}
        <aside aria-label="단계 상세" className="min-w-0 space-y-3 overflow-auto rounded-lg bg-secondary/40 p-4 [overflow-wrap:anywhere]">
          <h4 className="text-base font-semibold">{row.title}</h4>
          <p className={labels[selected.state][1]}>{selected.badge}</p>
          {children.some(p => p.parent === row.id) && <Btn onClick={() => enter(row.id)}>세부 보기</Btn>}
          {row.description && <p>{row.description}</p>}
          {row.error && <p className="whitespace-pre-wrap text-destructive">{row.error}</p>}
          {row.summary && <p>{row.summary}</p>}
          {!!row.failed_metrics.length && <p>실패한 지표 · {row.failed_metrics.join(', ')}</p>}
          {!!row.owns.length && <p className="text-xs text-muted-foreground">담당 경로 · {row.owns.join(', ')}</p>}
          {row.readings?.map(m => {
            const delta = typeof m.value === 'number' && typeof m.previous === 'number' ? +(m.value - m.previous).toFixed(4) : null
            return <p key={m.id} className={m.ok ? 'text-st-ready' : 'text-destructive'}>{m.id} · {m.ok ? '통과' : '실패'}
              {' '}{String(m.value ?? '값 없음')}{delta != null && ` (이전 대비 ${delta > 0 ? '+' : ''}${delta})`}</p>
          })}
          {row.artifacts.map(a => <Preview key={a.name} item={a} url={api.chapterArtifactUrl(repo, n ?? 0, row.id, a.name)} />)}
          <div className="flex flex-wrap gap-2">
            {n && <Btn onClick={() => void save(api.pinChapterCause(repo, n, pinned ? null : row.id))}>
              {pinned ? '원인 고정 해제' : '이 단계를 원인으로 고정'}</Btn>}
            {(row.standalone || !view.chapters.some(c => c.standalone)) &&
              <Btn disabled={locked || head !== view.head || (row.standalone && missingInputs)} onClick={() => void test()}>
                {row.standalone ? '이 단계만 테스트' : '이 앱에 단계별 단독 테스트 붙이기'}</Btn>}
            <Btn aria-expanded={editing === row.id} onClick={() => setEditing(editing === row.id ? '' : row.id)}>
              {editing === row.id ? '취소' : '집중 테스트 따기'}</Btn>
          </div>
          {editing === row.id && <FocusForm repo={repo} row={row} n={n} save={save} close={() => setEditing('')} />}
        </aside>
      </div>
      {view.focus_cases.filter((c) => c.status !== 'archived').map((c) => {
        const passed = c.status === 'passed'
        return <article key={c.id} className="space-y-1 break-words border-t border-border py-3">
          <div className="text-xs text-muted-foreground">집중 테스트 · {chapter(c.chapter_id) || '단계 미지정'} · {passed ? '통과' : '활성'}</div>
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
  return <Checklist key={`${props.repo}-${props.head}-${props.runN}-${props.episode}-${props.stageTestTs}`} {...props} />
}
