/**
 * Isolated capture entry for canvas change playback: the real CanvasEditor with
 * the real player, starting from an empty board (or `?from=board` for the full
 * one) and playing the change to a small kanban board when `window.__play()` is
 * called. `window.__state()` reports whether it is still playing. `?think=1`
 * shows the thinking cursor until `__play()`.
 *
 * WHY ISOLATED: the canvas page needs a gateway, an artifact and an agent turn to
 * produce a change from elsewhere; here the change is a fixture and everything
 * else is the shipped code. `theme` comes from the query string: ?theme=dark
 */
import { createRoot } from 'react-dom/client'
import { useRef, useState } from 'react'
import CanvasEditor from '../src/components/canvas/CanvasEditor'
import { emptyCanvas, type Canvas, type Shape } from '../src/components/canvas/canvasModel'
import { useCanvasPlayback, type CanvasCamera } from '../src/components/canvas/playback/useCanvasPlayback'
import { initI18n } from '../src/i18n/all'
import '../src/index.css'

const params = new URLSearchParams(location.search)
document.documentElement.setAttribute('data-theme', params.get('theme') === 'dark' ? 'dark' : 'light')

const COLS = ['Backlog', 'To do', 'Doing', 'Review', 'Done']
const sec = (i: number): Shape => ({ id: `col${i}`, kind: 'section', x: i * 320, y: 0, w: 300, h: 640, text: COLS[i], color: 'lavender' })
const card = (id: string, col: number, row: number, color: Shape['color'], text: string): Shape =>
  ({ id, kind: 'sticky', x: col * 320 + 30, y: 50 + row * 210, w: 240, h: 180, text, color })

const board: Canvas = {
  ...emptyCanvas(),
  shapes: [
    ...COLS.map((_, i) => sec(i)),
    card('c1', 0, 0, 'yellow', 'Research competitors\nOwner: Ana'),
    card('c2', 0, 1, 'orange', 'Write onboarding copy\nOwner: Lee'),
    card('c3', 2, 1, 'red', 'Design sign-up page\nOwner: Sam'),
    card('c5', 2, 0, 'red', 'Build login flow\nOwner: Sam'),
    card('c6', 3, 0, 'red', 'Payment page\nWaits on login'),
    card('c7', 4, 0, 'yellow', 'Make app logo\nOwner: Ana'),
    { id: 'key', kind: 'section', x: 1720, y: 0, w: 280, h: 420, text: 'Priority', color: 'sky' },
    card('k1', 5.35, 0, 'red', 'High'),
  ],
  connectors: [{ id: 'l1', from: 'c6', to: 'c5' }],
}
// The two-move change, from the board with two cards elsewhere.
const shuffled: Canvas = {
  ...board,
  shapes: board.shapes.map(s => (s.id === 'c3' ? { ...s, x: 1 * 320 + 30, y: 50 } : s.id === 'c2' ? { ...s, x: 1 * 320 + 30, y: 260 } : s)),
}

function Harness() {
  const from = params.get('from') === 'board' ? shuffled : emptyCanvas()
  const [canvas, setCanvas] = useState<Canvas>(from)
  const camera = useRef<CanvasCamera | null>(null)
  const [thinking, setThinking] = useState(params.get('think') === '1')
  const playback = useCanvasPlayback({ camera, thinking })
  const w = window as unknown as { __play: () => boolean; __state: () => { playing: boolean } }
  w.__play = () => {
    setThinking(false)
    const ok = playback.start(canvas, board)
    setCanvas(board)
    return ok
  }
  w.__state = () => ({ playing: playback.playing })
  // The board in three calls, landing as a conductor's did (0 s, 5 s, 11 s).
  ;(w as unknown as { __playBatches: () => void }).__playBatches = () => {
    const cols = board.shapes.filter(s => s.kind === 'section')
    const batches: Canvas[] = [
      { ...board, shapes: cols, connectors: [] },
      { ...board, shapes: board.shapes.filter(s => s.kind === 'section' || s.x < 640), connectors: [] },
      board,
    ]
    let prev = emptyCanvas()
    batches.forEach((b, i) => {
      const from = prev
      prev = b
      setTimeout(() => { playback.start(from, b); setCanvas(b) }, [0, 5000, 11000][i])
    })
  }
  return (
    <div style={{ position: 'fixed', inset: 0 }}>
      <CanvasEditor canvas={playback.display ?? canvas} onChange={setCanvas} camera={camera} />
      {playback.layer}
    </div>
  )
}

initI18n('en')
createRoot(document.getElementById('root')!).render(<Harness />)
