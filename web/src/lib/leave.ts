import { getLoops } from '@/lib/api'
import { LOOPING } from '@/lib/tasks'

/** `promise`, or a failure after three seconds. A read that never answers — a stalled server, or a
 *  window whose first channel list failed and so never named its project — would otherwise hold
 *  the close and the restart for good (review R1-2). */
const within = <T,>(promise: Promise<T>) => Promise.race([promise,
  new Promise<never>((_, fail) => window.setTimeout(() => fail(new Error('timed out')), 3000))])

/** Asks before the shared server goes down, with what dies with it in every window: running
 *  turns, review loops and answers being generated (`/api/loops`). Closing one of several
 *  windows takes nothing down and asks nothing; closing the last one and the update card's
 *  restart ask the same question. */
export async function leave(closing = false, install?: { version: string; terminals: number }): Promise<boolean> {
  if (closing) {
    try {
      const { getAllWindows } = await import('@tauri-apps/api/window')
      if ((await within(getAllWindows())).length > 1) return true
    } catch {
      // Not knowing about other windows only means asking, as for the last one.
    }
  }
  let what = '도는 작업이 있는지 읽지 못했다. 있다면 멈춘다'
  try {
    const { loops, turns, answers } = await within(getLoops())
    const looping = loops.filter((l) => LOOPING.test(l.state)).length
    what = [turns.length && `도는 작업 ${turns.length}개`, looping && `리뷰 루프 ${looping}개`,
      answers && `만드는 답 ${answers}개`, install?.terminals && `터미널 ${install.terminals}개`].filter(Boolean).join(', ')
    if (what) what += '가 멈춘다'
    else if (!install) return true
  } catch {
    // Unread is asked about: a turn may still be running.
  }
  if (install) return window.confirm(`${what ? `${what}.\n` : ''}모든 창이 닫힙니다. 입력과 설정을 저장한 뒤 ${install.version} 버전을 설치하고 다시 시작할까요?`)
  return window.confirm(`${what}. 다시 열 때 변경이 없는 원샷 구현 작업은 자동으로 한 번 이어갑니다. 리뷰 루프는 [계속]으로 재개합니다. 닫을까요?`)
}
