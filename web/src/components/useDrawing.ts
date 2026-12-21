import { useEffect, useId, useRef, useState } from 'react'

export function useDrawing(diagram: string, theme: 'dark' | 'light') {
  const [picture, setPicture] = useState({ key: '', svg: '', error: '' })
  const renderGeneration = useRef(0)
  const id = useId().replace(/[^a-zA-Z0-9]/g, '')
  const pictureKey = `${theme}:${diagram}`
  const svg = picture.key === pictureKey ? picture.svg : ''
  const renderError = picture.key === pictureKey ? picture.error : ''
  useEffect(() => {
    const ticket = ++renderGeneration.current
    if (!diagram) return
    const draw = async () => {
      try {
        const { default: mermaid } = await import('mermaid')
        if (ticket !== renderGeneration.current) return
        const dark = theme === 'dark'
        mermaid.initialize({ startOnLoad: false, securityLevel: 'strict', theme: 'base', htmlLabels: false,
          flowchart: { htmlLabels: false, useMaxWidth: false, padding: 28, wrappingWidth: 260 },
          themeVariables: { fontFamily: getComputedStyle(document.documentElement).getPropertyValue('--ui-font-sans'), fontSize: '16px',
            primaryColor: dark ? '#232830' : '#ecebe6', primaryTextColor: dark ? '#eceae5' : '#16181d',
            primaryBorderColor: dark ? '#a8aeb6' : '#4a5058', lineColor: dark ? '#a8aeb6' : '#4a5058',
            edgeLabelBackground: dark ? '#1c1f25' : '#ffffff' } })
        const result = await mermaid.render(`architecture${id}g${ticket}`, diagram)
        if (ticket === renderGeneration.current) setPicture({ key: pictureKey, svg: result.svg, error: '' })
      } catch (err) {
        if (ticket === renderGeneration.current) setPicture({ key: pictureKey, svg: '', error: err instanceof Error ? err.message : String(err) })
      }
    }
    void draw()
    return () => { renderGeneration.current = ticket + 1 }
  }, [diagram, theme, id, pictureKey])
  return { svg, renderError, pictureKey }
}
