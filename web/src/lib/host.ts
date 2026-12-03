/** Tauri Android is a remote companion and has no desktop commands or terminal. */
export const desktopHost = '__TAURI_INTERNALS__' in window
  && !navigator.userAgent.startsWith('wiki-agent-android/')
