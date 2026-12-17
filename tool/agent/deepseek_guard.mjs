// ACP waits for this listener before accepting session/new or session/resume.
import { writeFileSync } from 'node:fs'
import { join } from 'node:path'

export const name = 'wiki-dsh-guard'

// ACP reports shell calls and results, but no activity during a foreground wait.
function watchShellJobs(ctx) {
  const interval = Number(process.env.WIKI_DSH_IDLE_MS) / 2
  if (!Number.isFinite(interval) || interval <= 0) return
  const calls = new Map()
  ctx.on('session/event', (session, { type, data }) => {
    const id = data?.toolCall?.callId ?? data?.callId ?? data?.message?.toolCallId
    if (!id) return
    const key = JSON.stringify([session.header.id, id])
    if (type === 'tool/call' && ['pwsh', 'bash'].includes(data.name)) {
      try {
        const { command, timeoutMs, run_in_background } = JSON.parse(data.arguments)
        if (!run_in_background) {
          const spec = ctx.get('shell').resolve({ command, timeoutMs })
          if (Number.isFinite(spec.timeoutMs) && spec.timeoutMs > interval) {
            calls.set(key, { wait: spec.timeoutMs })
          }
        }
      } catch { /* DSH handles invalid tool arguments. */ }
    } else if (type === 'job/registered' && calls.has(key)) {
      const call = calls.get(key)
      if (call.timer) return
      const started = performance.now()
      const stop = () => {
        clearInterval(call.timer)
        calls.delete(key)
      }
      call.timer = setInterval(() => {
        try {
          const job = ctx.get('jobs').get(data.jobId, session.header.id)
          if (job.status !== 'running' || performance.now() - started >= call.wait) return stop()
          process.stderr.write('wiki-dsh-running ' + key + '\n')
        } catch { stop() }
      }, interval).unref()
    } else if (type === 'tool/result' || type === 'job/settled') {
      clearInterval(calls.get(key)?.timer)
      calls.delete(key)
    }
  })
}

export function apply(ctx) {
  watchShellJobs(ctx)
  const { root, allow, relay, mode, workspace, isolated } = JSON.parse(process.env.WIKI_DSH_POLICY)
  ctx.on('agent/created', async ({ agent }) => {
    const entries = ctx.configEditor.entries()
    const config = id => entries.find(e => e.options.id === id)?.fiber?.effectiveConfig
    const main = config('llm-deepseek')
    const search = config('web-search-deepseek')
    const policy = ctx.sandboxPolicy.resolve({ session: agent.session })
    const key = await ctx.credentials.resolve('DEEPSEEK_API_KEY')
    if (key?.source !== 'env' || key.value !== process.env.DEEPSEEK_API_KEY
        || main.baseURL.get() !== relay || search.baseURL.get() !== relay + '/v1'
        || main.apiKeyEnv.get() !== 'DEEPSEEK_API_KEY' || search.apiKeyEnv.get() !== 'DEEPSEEK_API_KEY'
        || config('web').searchProvider.get() !== 'deepseek-official'
        || config('web').fetchProvider.get() !== 'http'
        || search.apiKey.get() || config('credentials').path !== join(root, 'credentials')
        || policy.additionalWritableRoots?.some(path => path !== workspace)
        || policy.mode !== mode || policy.workspaceRoot !== workspace) {
      throw new Error('Conflicting DSH launch policy')
    }
    if (isolated && (config('session-persistence-jsonl').root !== join(root, 'sessions')
        || config('attachment-local').dshHome !== root || config('storage-json').root !== join(root, 'storage'))) {
      throw new Error('Conflicting DSH storage policy')
    }
    agent.ctx.tools.restrict({ allow })
    const visible = agent.ctx.tools.getAll(agent).map(tool => tool.name)
    if (visible.some(tool => !allow.includes(tool))) throw new Error('Unexpected DSH tool')
    writeFileSync(join(root, 'ready'), agent.session.id)
  })
  ctx.provide('wikiDshGuard', { ready: true })
}
