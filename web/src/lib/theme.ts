import { useEffect, useState } from 'react'

// The entry page resolves the saved preference before the first paint.
export function useTheme() {
  const [theme, applyTheme] = useState<'light' | 'dark'>(() =>
    document.documentElement.classList.contains('light') ? 'light' : 'dark')
  useEffect(() => {
    const sync = (event?: StorageEvent) => {
      if (event && event.key !== 'theme') return
      try { applyTheme(localStorage.getItem('theme') === 'light' ? 'light' : 'dark') }
      catch { /* Keep the current window theme when storage is blocked. */ }
    }
    const local = () => sync()
    window.addEventListener('storage', sync)
    window.addEventListener('theme-changed', local)
    return () => {
      window.removeEventListener('storage', sync)
      window.removeEventListener('theme-changed', local)
    }
  }, [])
  useEffect(() => {
    document.documentElement.classList.toggle('dark', theme === 'dark')
    document.documentElement.classList.toggle('light', theme === 'light')
    document.querySelector('meta[name="theme-color"]')?.setAttribute('content', theme === 'dark' ? '#1c1f25' : '#ffffff')
  }, [theme])
  const setTheme = (value: 'dark' | 'light') => {
    applyTheme(value)
    try {
      localStorage.setItem('theme', value)
      window.dispatchEvent(new Event('theme-changed'))
    } catch { /* Keep the in-memory choice. */ }
  }
  return [theme, setTheme] as const
}
