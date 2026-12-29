import { useContext, useEffect, useState } from 'react'
import { Btn } from '@/components/Modal'
import { Menu, entry } from '@/components/UiCompare'
import type { Run, Screen } from '@/components/UiImprove'
import { ProblemNote, RatioSeg, Spinner, card, heading } from '@/components/UiKit'
import { Frame } from '@/components/UiLive'
import { PC, RATIOS, frameSize } from '@/components/UiRatio'
import { ScreenLayers } from '@/components/UiScreens'
import { RevisionForm, type Pin } from '@/components/UiRevise'
import { useFrameMenu, type Live } from '@/lib/uiLive'
import { PictureRoot } from '@/lib/picture'
import { desktopHost } from '@/lib/host'

export function Result({ run, head, screens, working, live, onLive, onAct, t, initialScreen = 0, initialWidth }: {
  run: Run; head: string; screens: Screen[]; working: boolean; live: Live
  onLive?: (path: string) => void; onAct: (path: string, body: unknown) => Promise<boolean>; t: (s: string) => string
  initialScreen?: number; initialWidth?: number
}) {
  const repo = useContext(PictureRoot)
  const path = `/api/ui/runs/${run.id}/result/${head}`
  useEffect(() => { onLive?.(path) }, [path, onLive])
  const [width, setWidth] = useState(() => RATIOS.find(([w]) => w === initialWidth)?.[0] ?? PC)
  const [at, setAt] = useState(initialScreen)
  const [pins, setPins] = useState<Pin[]>([])
  const [sent, setSent] = useState(false)
  const screen = screens[at]
  const result = live.rid === run.id && live.head === head ? live : undefined
  const merged = run.task === '머지됨'
  const editable = merged || run.task === '머지 가능' || run.task?.startsWith('PR #')
  return <section aria-label="구현 결과" className={`${card} min-w-0 space-y-3`}>
    <div className="flex flex-wrap items-center gap-2">
      <h3 className={heading}>구현 결과</h3>
      {!screen.size && <RatioSeg width={width} setWidth={setWidth} />}
    </div>
    {screens.length > 1 && <ScreenLayers screens={screens} screen={screen} select={s => setAt(screens.indexOf(s))} t={t} />}
    {result?.state === 'ready' && result.url ? <div className="flex min-w-0 flex-wrap justify-center gap-5">
      <ResultFrame key={`${result.url}-${at}-${width}`} screen={screen} index={at} width={screen.size ? PC : width}
        browser={desktopHost ? `${location.origin}/?${new URLSearchParams({ page: 'ui-result', repo, run: run.id, head,
          screen: String(at), width: String(width) })}` : undefined}
        url={result.url} add={(pin) => { setSent(false); setPins((prev) => [...prev, pin]) }} />
      <aside className="w-full min-w-0 space-y-3 @4xl:w-[clamp(20rem,30%,30rem)]">
        <p className="text-muted-foreground">문제가 있는 곳을 우클릭해 핀을 찍으세요.</p>
        {!editable && <p>리뷰와 수정이 끝나면 요청을 보낼 수 있습니다.</p>}
        {merged && <p>이미 머지되어 새 수정 작업을 시작합니다.</p>}
        <RevisionForm pins={pins} setPins={setPins} working={working} canSend={!!editable} t={t} many
          onScreen={(name, w) => { setAt(screens.findIndex((s) => s.name === name)); setWidth(w) }}
          onSend={async (text) => {
            const ok = await onAct(`${path}/feedback`, { text, pins, screen: screen.name })
            if (ok) { setPins([]); setSent(true) }
            return ok
          }} />
        {sent && <p role="status">구현 작업에 수정 요청을 보냈습니다.</p>}
      </aside>
    </div> : result?.state === 'starting' ? <div role="status"><Spinner /> {result.detail || '구현 화면을 띄우는 중'}</div> : <>
      {result?.state === 'refused' && <p role="alert">앱에서 화면 삽입을 차단했습니다.</p>}
      {live.state === 'failed' && live.detail && <ProblemNote problems={[live.detail]} />}
      {onLive ? <Btn onClick={() => onLive(path)}>구현 화면 다시 열기</Btn>
        : <p role="status">앱에서 이 구현 결과를 열면 여기에 표시됩니다.</p>}
    </>}
  </section>
}

function ResultFrame({ screen, index, width, url, add, browser }: {
  screen: Screen; index: number; width: number; url: string; add: (pin: Pin) => void; browser?: string
}) {
  const [fw, fh] = frameSize(width, screen.size)
  const origin = new URL(url).origin
  const { frame, menu, setMenu, failed } = useFrameMenu(true, screen.name, width, origin)
  const target = new URL(screen.path, url)
  if (target.origin !== origin) return <p role="alert">앱 내부 화면만 열 수 있습니다.</p>
  return <div className="w-full min-w-0 @4xl:flex-1" style={{ maxWidth: fw }}>
    {failed && <p role="alert" className="mb-2">{browser
      ? <>앱 안에서 미리보기를 준비하지 못했습니다. <a className="font-medium underline underline-offset-4" href={browser}>브라우저에서 같은 화면 열기</a></>
      : '화면 준비에 실패했습니다. 열린 앱에서 직접 이동해 주세요.'}</p>}
    <Frame frame={frame} name={`ui-result-${index}`} url={target.href} width={fw} height={fh} />
    {menu && <Menu at={menu.at} found={menu.found} close={() => setMenu(null)}
      items={[entry('여기에 핀 찍기', '', () => add(menu.pin))]} />}
  </div>
}
