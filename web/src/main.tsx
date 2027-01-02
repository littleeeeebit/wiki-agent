import { useTheme } from '@/lib/theme'
import { desktopHost } from '@/lib/host'
import { StrictMode, useEffect, useState } from 'react'
import { createRoot } from 'react-dom/client'
import './index.css'
import App from './App.tsx'
import { MobileAccess } from '@/components/MobileAccess'
import { OneshotWindow } from '@/components/OneshotWindow'
import { useRoute } from '@/lib/mode'
import { openWebLink } from '@/lib/links'
import { reportError } from '@/lib/api'
import { OnboardingGate } from '@/components/Onboarding'
import { SettingsWindow } from '@/components/SettingsWindow'
import { UpdatesWindow } from '@/components/UpdateCard'
import { ResultWindow } from '@/components/UiImprove'
import { PictureRoot } from '@/lib/picture'
import { LegacyTrialRecovery } from '@/components/VerifyMain'
import { SystemResourceGuard } from '@/components/SystemResourceGuard'
import { leave } from '@/lib/leave'

// Bound repeated failures locally; reporting must never create another rejection.
let errorReports = 0
const logError = (error: unknown) => {
  if (errorReports++ >= 20) return
  void reportError(error instanceof Error ? error.message : String(error),
    error instanceof Error ? error.stack : '').catch(() => {})
}
window.addEventListener('error', (event) => logError(event.error || event.message))
window.addEventListener('unhandledrejection', (event) => logError(event.reason))

// In the window, the WebView's own menu — save as, print — is a web page's,
// not this program's. It stays where it does something: a text box, selected
// text, the terminal. The browser keeps its menu everywhere.
if (desktopHost) {
  const open = (e: MouseEvent) => {
    const link = e.target instanceof Element ? e.target.closest<HTMLAnchorElement>('a[href]') : null
    if (!link || !/^https?:\/\//i.test(link.getAttribute('href') ?? '') || e.button > 1) return
    e.preventDefault()
    void openWebLink(link.href).catch(() => window.alert('링크를 열지 못했다. 기본 브라우저 설정을 확인해라'))
  }
  window.addEventListener('click', open)
  window.addEventListener('auxclick', open)
  window.addEventListener('contextmenu', (e) => {
    const at = e.target instanceof Element ? e.target : null
    if (at?.closest('input, textarea, [contenteditable="true"], .xterm') || String(window.getSelection())) return
    e.preventDefault()
  })
}

// The worker keeps only a connection-help screen. Conversations and API
// responses remain on the desktop and are never put in browser caches.
if (!desktopHost && 'serviceWorker' in navigator) {
  void navigator.serviceWorker.register('/sw.js').catch(() => {})
}

/** Maintenance and the oneshot window. The oneshot window mounts when first opened, and from then on
 *  both stay mounted: a stream or a draft in one survives a look at the other. */
function Windows() {
  const [theme, setTheme] = useTheme()
  const onTheme = () => setTheme(theme === 'dark' ? 'light' : 'dark')
  const { mode } = useRoute()
  const [opened, setOpened] = useState(mode === 'oneshot')
  if (mode === 'oneshot' && !opened) setOpened(true)
  return (
    <>
      <div hidden={mode !== 'main'}><App windowActive={mode === 'main'} theme={theme} onTheme={onTheme} /></div>
      {opened && <div hidden={mode !== 'oneshot'}><OneshotWindow theme={theme} onTheme={onTheme} /></div>}
      <LegacyTrialRecovery />
      <SystemResourceGuard />
    </>
  )
}

function Screen() {
  const [preferences, setPreferences] = useState(false)
  useEffect(() => {
    const open = () => setPreferences(true)
    window.addEventListener('preferences-open', open)
    return () => window.removeEventListener('preferences-open', open)
  }, [])
  const query = new URLSearchParams(location.search)
  const page = query.get('page')
  useEffect(() => {
    if (!page || !desktopHost) return
    let generation = true
    let unlisten: (() => void) | undefined
    void import('@tauri-apps/api/window').then(async ({ getCurrentWindow }) => {
      const stop = await getCurrentWindow().onCloseRequested(async (event) => {
        event.preventDefault()
        if (generation && await leave(true) && generation) await getCurrentWindow().destroy()
      })
      if (generation) unlisten = stop
      else stop()
    })
    return () => { generation = false; unlisten?.() }
  }, [page])
  if (page === 'settings') return <SettingsWindow />
  if (page === 'updates') return <UpdatesWindow />
  const repo = query.get('repo')
  if (page === 'ui-result' && repo && !desktopHost)
    return <PictureRoot.Provider value={repo}><ResultWindow repo={repo} query={query} /></PictureRoot.Provider>
  return <><OnboardingGate><Windows /></OnboardingGate>{preferences && <div className="fixed inset-0 z-50 bg-background"><SettingsWindow onClose={() => setPreferences(false)} /></div>}</>
}

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <MobileAccess><Screen /></MobileAccess>
  </StrictMode>,
)
