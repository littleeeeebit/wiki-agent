import { useState } from 'react'
import { Btn } from '@/components/Modal'
import type { Call, MeasureInput, Need } from '@/lib/oneshot'

const KIND: Record<Need['kind'], string> = { secret: '비밀 값', account: '계정', tool: '프로그램', file: '파일' }
const HINT: Partial<Record<Need['kind'], string>> = { secret: '값', tool: '프로그램 이름 또는 경로', file: '파일의 절대 경로' }

/** The needs whose value a build turn left in its answer, commits or files (`oneshot_needs.marked`), and apart from
 *  them those a scan that could not finish carried (`unsure`), shown at any stage, running or stopped: a refusal
 *  names each by its `[id]`, its variable or its row, and here it is found. */
/** The finished run's outside calls: how many gate runs reached each, and the tests CI left to the local gate. */
export function Calls({ calls, ci }: { calls: Call[]; ci: boolean }) {
  if (!calls.length) return null
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-left [&_td]:border-t [&_td]:border-border [&_td]:py-2.5 [&_td]:pr-6 [&_th]:pb-2 [&_th]:pr-6">
        <thead><tr className="text-[12.5px] text-faint"><th>바깥 호출</th><th>닿은 게이트 실행</th><th>{ci ? 'CI 가 건너뛰고 로컬 게이트가 돌린 테스트' : '비밀 값이 필요한 테스트 (로컬 게이트가 돌렸다)'}</th></tr></thead>
        <tbody>
          {calls.map((c) => (
            <tr key={c.id}>
              <td><span className="font-mono">{c.id}</span> {c.target}</td><td className="tabular-nums">{c.runs}번</td>
              <td className="font-mono">{c.tests.join(', ') || '없음'}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

export function Leaked({ needs }: { needs: Need[] }) {
  const rows = needs.map((n, i) => ({ n, row: i + 1 }))
  const lists = [['값이 결과에 들어 있는 항목:', rows.filter(({ n }) => n.leaked)],
    ['검사를 끝내지 못해 확인을 기다리는 항목:', rows.filter(({ n }) => n.unsure)]] as const
  if (!lists.some(([, hit]) => hit.length)) return null
  return (
    <section role="alert" aria-label="결과에 들어 있을 수 있는 비밀 값" className="flex flex-col gap-1 rounded-md bg-destructive/10 px-3 py-2">
      {lists.map(([title, hit]) => hit.length > 0 && (
        <div key={title} className="flex flex-col gap-0.5">
          <p>{title}</p>
          <ul className="flex flex-col gap-0.5">
            {hit.map(({ n, row }) => (
              <li key={n.id}>시트의 {row}번째 항목 · <span className="font-mono">{n.id}</span> {n.what}{n.env && <> <code>{n.env}</code></>}</li>
            ))}
          </ul>
        </div>
      ))}
    </section>
  )
}

/** What the owner gives the outside calls (`tool/main/oneshot_needs.py`). At R1 each need takes its value and says
 *  whether it is given; R1 approval waits for all of them. A secret goes to Windows Credential Manager and never
 *  comes back to the screen. Outside R1 the owner can replace declared secrets. Show each variable once,
 *  preferring the measurement input when the plan and design share it. */
export function Needs({ needs, kept, inputs, measureSheet, editable, busy, give, takeBack, forget }: {
  needs: Need[]; kept: string[]; editable: boolean; busy: boolean
  inputs: MeasureInput[]; measureSheet: boolean
  give: (id: string, body: { value?: string; confirmed?: boolean }) => Promise<boolean>
  takeBack: (id: string) => Promise<boolean>; forget: (env: string) => Promise<boolean>
}) {
  const named = new Set([...needs, ...inputs].map((n) => n.env).filter(Boolean))
  const loose = kept.filter((env) => !named.has(env))
  const secrets: Need[] = [
    ...inputs.filter(x => !measureSheet && !(editable && needs.some(n => n.env === x.env)))
      .map(x => ({ ...x, kind: 'secret' as const, calls: ['실측'] })),
    ...needs.filter(n => !editable && n.kind === 'secret' && !inputs.some(x => x.env === n.env)),
  ]
  secrets.sort((a, b) => Number(a.given) - Number(b.given))
  if (!(editable && needs.length) && !loose.length && !secrets.length) return null
  const missing = needs.filter((n) => !n.given).length
  const required = secrets.some(n => !n.given)
  return (
    <section aria-label="주인이 줄 것" className="flex flex-col gap-3 rounded-md border border-border px-4 py-3">
      {editable && needs.length > 0 && <>
        <h2 className="text-[15px] font-semibold">주인이 줄 것</h2>
        <p className="text-muted-foreground">
          바깥 호출이 실제로 쓰는 것이다. 모두 주어져야 R1 을 승인할 수 있다.{' '}
          {missing ? `${missing}개가 아직 없다.` : '모두 주어졌다.'} 비밀 값은 이 PC 의 Windows 자격 증명 관리자에만 들어간다.
        </p>
        <ul className="flex flex-col gap-2">
          {needs.map((n) => <Row key={`${n.id}-${n.kind}-${n.env ?? ''}-${n.what}`} n={n} busy={busy} give={give} takeBack={takeBack} />)}
        </ul>
      </>}
      {secrets.length > 0 && (
        <details open={required}>
          <summary className="cursor-pointer font-medium">API 키 · 비밀 값 입력 및 교체
            {required && <span className="ml-2 text-wait">입력 필요</span>}
          </summary>
          <p className="my-2 text-muted-foreground">채팅 대신 여기에 입력하세요. 이 프로젝트의 키는 Windows 자격 증명 관리자에 저장됩니다.
            키를 바꾸면 이 키를 쓰는 스모크 검사와 실측이 자동으로 다시 시작됩니다. 이미 멈춘 빌드는 저장 후 재개하세요.</p>
          <ul className="flex max-h-[40vh] flex-col gap-2 overflow-y-auto">
            {secrets.map(n => <Row key={n.id} n={n} busy={busy} give={give} takeBack={() => forget(n.env!)} />)}
          </ul>
        </details>
      )}
      {loose.length > 0 && (
        <div className="flex flex-col gap-1.5">
          <p className="text-muted-foreground">이 프로젝트의 자격 증명 관리자에 남아 있는 다른 비밀 값</p>
          {loose.map((env) => (
            <div key={env} className="flex items-center gap-2">
              <code>{env}</code>
              <Btn tone="danger" disabled={busy} aria-label={`${env} 지우기`} onClick={() => void forget(env)}>지우기</Btn>
            </div>
          ))}
        </div>
      )}
    </section>
  )
}

function Row({ n, busy, give, takeBack }: {
  n: Need; busy: boolean
  give: (id: string, body: { value?: string; confirmed?: boolean }) => Promise<boolean>; takeBack: (id: string) => Promise<boolean>
}) {
  const [value, setValue] = useState('')
  const [saved, setSaved] = useState(false)
  const label = `${n.id} ${n.what}`
  async function send() {
    if (await give(n.id, n.kind === 'account' ? { confirmed: true } : { value })) {
      setValue('')
      setSaved(n.kind === 'secret')
    }
  }
  return (
    <li className="flex flex-col gap-1.5 rounded-md bg-secondary/40 px-3 py-2">
      <div className="flex flex-wrap items-baseline gap-x-2">
        <span className="font-mono">{n.id}</span>
        <span className="font-medium">{n.what}</span>
        <span className="text-muted-foreground">
          {KIND[n.kind]}{n.env && <> <code>{n.env}</code></>} · {n.calls.join(', ')}
        </span>
        <span role="status" className={n.given ? 'text-st-ready' : 'text-wait'}>{!n.given ? '없음' : saved ? '저장됨' : '주어짐'}</span>
        {n.leaked && <span role="alert" className="text-destructive">값이 결과에 들어 있다</span>}
        {n.unsure && <span role="status" className="text-wait">검사를 끝내지 못해 확인을 기다린다</span>}
        {n.launch && <span role="status" className="text-muted-foreground">서버가 실행하는 검사와 실측에만 사용하며 에이전트에는 전달하지 않습니다.</span>}
        {!!n.started?.length && <span role="status" className="text-wait">
          {n.started.join(', ')} 화면 검사가 앱을 띄울 때 쓰는 이름이라 그 화면 검사의 앱에는 주지 않는다</span>}
      </div>
      <form className="flex items-center gap-2" onSubmit={(e) => { e.preventDefault(); void send() }}>
        {n.kind !== 'account' && (
          <input aria-label={`${label} ${HINT[n.kind]}`} value={value} onChange={(e) => { setSaved(false); setValue(e.target.value) }}
            type={n.kind === 'secret' ? 'password' : 'text'} autoComplete="off" spellCheck={false}
            placeholder={n.given && n.kind === 'secret' ? '바꾸려면 새 값을 넣는다' : HINT[n.kind]}
            className="min-w-0 flex-1 rounded-md border border-input bg-background px-2 py-1 text-foreground max-[560px]:text-base" />
        )}
        {n.kind === 'account'
          ? !n.given && <Btn type="submit" tone="primary" disabled={busy} aria-label={`${label} 계정이 있다`}>계정이 있다</Btn>
          : <Btn type="submit" tone="primary" disabled={busy || !value.trim()} aria-label={`${label} ${n.kind === 'tool' ? '찾기' : '넣기'}`}>
              {n.kind === 'tool' ? '찾기' : '넣기'}</Btn>}
        {n.given && <Btn tone="ghost" disabled={busy} aria-label={`${label} 지우기`} onClick={() => void takeBack(n.id)}>지우기</Btn>}
      </form>
    </li>
  )
}
