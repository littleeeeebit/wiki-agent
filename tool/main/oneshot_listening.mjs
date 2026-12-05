import { spawn } from 'node:child_process'
import { createInterface } from 'node:readline'
import { fileURLToPath } from 'node:url'

// The Python server owns stage order, source selection and binding checks in both entry points.
export async function consumeListeningEpisode(request, services) {
  const script = fileURLToPath(new URL('./oneshot_listening.py', import.meta.url))
  const child = spawn(process.env.ONESHOT_LISTEN_PYTHON || 'python', ['-I', '-X', 'utf8', '-u', script], {
    stdio: ['pipe', 'pipe', 'inherit'], windowsHide: true,
  })
  const closed = new Promise((resolve, reject) => {
    child.once('error', reject)
    child.once('close', resolve)
  })
  const write = value => child.stdin.write(JSON.stringify(value) + '\n')
  const lines = createInterface({ input: child.stdout, crlfDelay: Infinity })
  let result
  try {
    write(request)
    for await (const line of lines) {
      const message = JSON.parse(line)
      if ('result' in message) { result = message.result; break }
      try {
        write({ answer: (await services[message.action](message.args)) ?? {} })
      } catch (error) {
        write({ error: String(error) })
      }
    }
  } finally {
    child.stdin.end()
    lines.close()
    if (!result) child.kill()
  }
  if ((await closed) !== 0 || !result) throw new Error('Listening consumer exited without a result')
  return result
}
