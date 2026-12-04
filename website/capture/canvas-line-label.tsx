/** Capture entry for #47466: the real CanvasEditor with two cards and a line between them. */
import { useState } from 'react'
import { createRoot } from 'react-dom/client'
import { initI18n } from '../src/i18n'
import CanvasEditor from '../src/components/canvas/CanvasEditor'
import { emptyCanvas, type Canvas, type Shape } from '../src/components/canvas/canvasModel'
import '../src/index.css'

const theme = new URLSearchParams(location.search).get('theme') === 'light' ? 'light' : 'dark'
localStorage.setItem('mc-theme', theme)
document.documentElement.setAttribute('data-theme', theme === 'light' ? 'kiro-light' : 'kiro-dark')
document.documentElement.setAttribute('data-mode', theme)

const shapes: Shape[] = [
  { id: 'a', kind: 'sticky', x: 40, y: 60, w: 200, h: 140, text: 'Valid login?', color: 'yellow' },
  { id: 'b', kind: 'sticky', x: 520, y: 60, w: 200, h: 140, text: 'Show dashboard', color: 'green' },
]

function Scene() {
  const [board, setBoard] = useState<Canvas>({ ...emptyCanvas(), shapes, connectors: [{ id: 'c1', from: 'a', to: 'b' }] })
  return <div style={{ width: 900, height: 420 }}><CanvasEditor canvas={board} onChange={setBoard} /></div>
}

initI18n('en')
createRoot(document.getElementById('root')!).render(<Scene />)
