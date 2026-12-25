// ACP waits for this listener before accepting session/new or session/resume.
import { spawn } from 'node:child_process'
import { writeFileSync } from 'node:fs'
import { join } from 'node:path'

export const name = 'wiki-dsh-guard'

// ACP reports shell calls and results, but no activity during foreground waits, job_output waits, or subagents.
function watchShellJobs(ctx) {
  const idleHalf = Number(process.env.WIKI_DSH_IDLE_MS) / 2
  if (!Number.isFinite(idleHalf) || idleHalf <= 0) return
  const interval = Math.min(idleHalf, 60_000)
  const calls = new Map()
  const parentOf = new Map()
  const jobBytes = new Map()

  const rootSessionOf = (session) => {
    let cur = session?.header?.id
    const seen = new Set()
    while (cur && !seen.has(cur)) {
      seen.add(cur)
      const parent = parentOf.get(cur)
      if (!parent) return cur
      cur = parent
    }
    return session?.header?.id
  }

  const startCallPulse = (key, sessionId, jobId, waitMs) => {
    const existing = calls.get(key)
    if (existing?.timer) return
    let lastProgress = performance.now()
    const silentCap = Number.isFinite(waitMs) ? waitMs : Math.max(idleHalf * 2, 600_000)
    let lastBytes = -1
    const stop = () => {
      clearInterval(calls.get(key)?.timer)
      calls.delete(key)
    }
    const timer = setInterval(() => {
      try {
        const job = ctx.get('jobs').get(jobId, sessionId)
        if (!job || (job.status !== 'running' && job.status !== 'stopping')) return stop()
        const total = Number(job.output?.total ?? 0)
        const grew = lastBytes >= 0 && total > lastBytes
        lastBytes = total
        const now = performance.now()
        if (grew) lastProgress = now
        if (!grew && now - lastProgress >= silentCap) return stop()
        process.stderr.write('wiki-dsh-running ' + key + '\n')
      } catch { stop() }
    }, interval).unref()
    calls.set(key, { wait: waitMs, timer })
  }

  const rootSessions = new Set()
  const bgTimer = setInterval(() => {
    const jobs = ctx.get('jobs')
    if (!jobs || typeof jobs.list !== 'function') return
    for (const sid of rootSessions) {
      try {
        let grew = false
        for (const job of jobs.list(sid) || []) {
          if (job.status !== 'running' && job.status !== 'stopping') {
            jobBytes.delete(job.id)
            continue
          }
          const total = Number(job.output?.total ?? 0)
          const prev = jobBytes.get(job.id)
          if (prev !== undefined ? total > prev : total > 0) grew = true
          jobBytes.set(job.id, total)
        }
        if (grew) process.stderr.write('wiki-dsh-activity ' + JSON.stringify([sid, 'job_output']) + '\n')
      } catch { /* Jobs service may be tearing down. */ }
    }
  }, interval).unref()
  ctx.effect?.(() => () => {
    clearInterval(bgTimer)
    for (const call of calls.values()) clearInterval(call.timer)
    calls.clear()
  })

  ctx.on('session/event', (session, { type, data }) => {
    const sid = session?.header?.id
    if (!sid) return
    if (session.header?.origin === 'subagent' && session.header?.parentSession) {
      parentOf.set(sid, session.header.parentSession)
      const root = rootSessionOf(session)
      if (root && root !== sid) {
        process.stderr.write('wiki-dsh-activity ' + JSON.stringify([root, 'subagent']) + '\n')
      }
      return
    }
    rootSessions.add(sid)
    const id = data?.toolCall?.callId ?? data?.callId ?? data?.message?.toolCallId
    if (!id) return
    const key = JSON.stringify([sid, id])
    if (type === 'tool/call' && ['pwsh', 'bash'].includes(data.name)) {
      try {
        const { command, timeoutMs, run_in_background } = JSON.parse(data.arguments)
        if (!run_in_background) {
          const spec = ctx.get('shell').resolve({ command, timeoutMs })
          const wait = Number.isFinite(spec.timeoutMs) ? spec.timeoutMs : Infinity
          if (wait > interval) calls.set(key, { wait })
        }
      } catch { /* DSH handles invalid tool arguments. */ }
    } else if (type === 'tool/call' && data.name === 'job_output') {
      try {
        const { job_id, wait, timeout_ms } = JSON.parse(data.arguments)
        if (wait === true && typeof job_id === 'string' && job_id) {
          const waitMs = Number.isFinite(timeout_ms) && timeout_ms > 0 ? timeout_ms : Math.max(idleHalf * 2, 600_000)
          startCallPulse(key, sid, job_id, waitMs)
        }
      } catch { /* DSH handles invalid tool arguments. */ }
    } else if (type === 'job/registered' && calls.has(key)) {
      const call = calls.get(key)
      startCallPulse(key, sid, data.jobId, call.wait)
    } else if (type === 'tool/result' || type === 'job/settled') {
      clearInterval(calls.get(key)?.timer)
      calls.delete(key)
    }
  })
}

export function runGpuJobCheck(toolName, command, cwd, { python = process.env.WIKI_DSH_PYTHON, script = process.env.WIKI_DSH_GPU_JOB, timeoutMs = 10_000 } = {}) {
  if (!python || !script || typeof command !== 'string' || !command.trim()) return Promise.resolve(null)
  const payload = JSON.stringify({
    tool_name: toolName === 'pwsh' ? 'PowerShell' : 'Bash',
    cwd: cwd || process.cwd(),
    session_pid: process.pid,
    tool_input: { command },
  })
  return new Promise((resolve) => {
    let stdout = ''
    let settled = false
    const finish = (value) => {
      if (settled) return
      settled = true
      clearTimeout(timer)
      resolve(value)
    }
    const child = spawn(python, [script, '--host', 'deepseek'], { stdio: ['pipe', 'pipe', 'ignore'], windowsHide: true })
    const timer = setTimeout(() => {
      try { child.kill() } catch { /* Already exited. */ }
      finish(null)
    }, timeoutMs)
    child.stdout.setEncoding('utf8')
    child.stdout.on('data', chunk => { stdout += chunk })
    child.on('error', () => finish(null))
    child.on('close', () => {
      try { finish(JSON.parse(stdout || '{}')) } catch { finish(null) }
    })
    try { child.stdin.end(payload) } catch { finish(null) }
  })
}

export function interceptShellTools(ctx, workspace, check = runGpuJobCheck) {
  ctx.on('tools/execute', async (exec, next) => {
    if (exec?.name !== 'pwsh' && exec?.name !== 'bash') return next()
    if (typeof exec.arguments?.command !== 'string') return next()
    const verdict = await check(exec.name, exec.arguments.command, workspace)
    const out = verdict?.hookSpecificOutput
    if (out?.permissionDecision === 'deny') {
      const msg = out.permissionDecisionReason || 'GPU 작업이 차단되었습니다'
      return { content: [{ type: 'text', text: 'Error: ' + msg }], isError: true, error: { message: msg } }
    }
    if (typeof out?.updatedInput?.command === 'string' && out.updatedInput.command && out.updatedInput.command !== exec.arguments.command) {
      exec.arguments = { ...exec.arguments, command: out.updatedInput.command }
    }
    const result = await next()
    if (out?.additionalContext && Array.isArray(result?.content)) {
      return { ...result, content: [...result.content, { type: 'text', text: '\n[' + out.additionalContext + ']' }] }
    }
    return result
  })
}

export function apply(ctx) {
  watchShellJobs(ctx)
  const { root, allow, relay, mode, workspace, isolated } = JSON.parse(process.env.WIKI_DSH_POLICY)
  interceptShellTools(ctx, workspace)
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
