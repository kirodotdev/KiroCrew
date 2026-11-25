/**
 * Isolated capture entry that shows one stored canvas in the real editor, fitted to
 * the window: `?src=<url of a .canvas file>`. Used to judge laid-out reference boards
 * (kiro_crew.surfaces.canvas_layout) by eye.
 */
import { createRoot } from 'react-dom/client'
import { useEffect, useRef, useState } from 'react'
import CanvasEditor from '../src/components/canvas/CanvasEditor'
import { boundsOf, parseCanvas, type Canvas } from '../src/components/canvas/canvasModel'
import type { CanvasCamera } from '../src/components/canvas/playback/useCanvasPlayback'
import { initI18n } from '../src/i18n/all'
import '../src/index.css'

const params = new URLSearchParams(location.search)
document.documentElement.setAttribute('data-theme', params.get('theme') === 'dark' ? 'dark' : 'light')

function Board() {
  const [canvas, setCanvas] = useState<Canvas | null>(null)
  const camera = useRef<CanvasCamera | null>(null)
  useEffect(() => {
    void fetch(params.get('src') ?? '').then(r => r.text()).then(text => {
      const parsed = parseCanvas(text)
      if (parsed.ok) setCanvas(parsed.canvas)
    })
  }, [])
  useEffect(() => {
    const cam = camera.current
    const b = canvas && boundsOf(canvas.shapes)
    if (!cam || !b) return
    const { w, h } = cam.size()
    const zoom = Math.min(1.2, (w - 80) / b.w, (h - 80) / (b.h + 40))
    cam.set({ zoom, x: (w - b.w * zoom) / 2 - b.x * zoom, y: (h - b.h * zoom) / 2 - b.y * zoom + 10 })
    ;(window as unknown as { __ready: boolean }).__ready = true
  }, [canvas])
  if (!canvas) return null
  return (
    <div style={{ position: 'fixed', inset: 0 }}>
      <CanvasEditor canvas={canvas} onChange={() => {}} readOnly camera={camera} />
    </div>
  )
}

initI18n('en')
createRoot(document.getElementById('root')!).render(<Board />)
