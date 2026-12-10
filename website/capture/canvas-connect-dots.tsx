/**
 * Isolated capture entry for #46959: a canvas with two cards sitting on a big
 * background rectangle. The REAL CanvasEditor is mounted on its own, so a real
 * browser gives real layout and real pointer events with no gateway.
 * Query string: ?theme=dark|light&under=rect|section (what the two cards sit on)
 */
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

const under = new URLSearchParams(location.search).get('under') === 'section' ? 'section' : 'rect'
const shapes: Shape[] = [
  { id: 'platform', kind: under, x: 0, y: 0, w: 760, h: 300, text: 'Platform', color: 'smoke' },
  // In a section the cards sit at its top, so the Queue card's top dot is reached across the section's title tab.
  { id: 'queue', kind: 'sticky', x: 70, y: under === 'section' ? 4 : 80, w: 200, h: 140, text: 'Queue', color: 'yellow' },
  { id: 'worker', kind: 'sticky', x: 490, y: under === 'section' ? 120 : 80, w: 200, h: 140, text: 'Worker', color: 'green' },
]

function Scene() {
  const [board, setBoard] = useState<Canvas>({ ...emptyCanvas(), shapes })
  return (
    <div style={{ width: 900, height: 420 }}>
      <CanvasEditor canvas={board} onChange={setBoard} />
    </div>
  )
}

initI18n('en')
createRoot(document.getElementById('root')!).render(<Scene />)
