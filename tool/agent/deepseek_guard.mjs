// ACP waits for this listener before accepting session/new or session/resume.
import { writeFileSync } from 'node:fs'
import { join } from 'node:path'

export const name = 'wiki-dsh-guard'

export function apply(ctx) {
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
