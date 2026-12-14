/**
 * Isolated capture entry for "Zoom Level on a touch browser scales the page and the
 * shell still fits the screen" (`utils/viewportScale.ts`).
 *
 * WHY A CAPTURE: the claim is about layout in a real engine. happy-dom has no
 * layout and no visual viewport, so the unit tests can only pin the meta string;
 * whether `100dvh`, an `innerHeight`-sized panel and the composer still end at the
 * bottom of the screen at 150% is what this page exists to measure.
 *
 * The viewport meta is read out of the shipped `index.html` at build time, as in
 * `no-page-zoom.tsx`, so a run scales the app's own string.
 *
 * `?mode=css-zoom` scales with CSS `zoom` on #root instead: the CONTROL that shows
 * why the page scale goes through the viewport meta. Under CSS zoom a `100dvh`
 * shell and an `innerHeight` panel grow past the screen.
 *
 * window.__scale(pct) applies a scale and returns the measurements.
 */
import { createRoot } from 'react-dom/client'
import indexHtml from '../index.html?raw'
import '../src/index.css'
import { applyViewportScale } from '../src/utils/viewportScale'

const params = new URLSearchParams(location.search)
const cssZoom = params.get('mode') === 'css-zoom'
document.documentElement.setAttribute('data-theme', params.get('theme') === 'dark' ? 'kiro-dark' : 'kiro-light')

function shippedViewport(): string {
  const m = indexHtml.match(/<meta name="viewport" content="([^"]*)"/)
  if (!m) throw new Error('no viewport meta found in index.html')
  return m[1]
}

const meta = document.createElement('meta')
meta.name = 'viewport'
meta.content = shippedViewport()
document.head.appendChild(meta)

interface ScaleState {
  viewport: string
  scale: number
  innerHeight: number
  innerWidth: number
  shellBottom: number
  composerBottom: number
  panelBottom: number
  scrollHeight: number
  bodyFontPx: number
}

declare global {
  interface Window {
    __scale: (pct: number) => Promise<ScaleState>
  }
}

const rect = (id: string) => document.getElementById(id)!.getBoundingClientRect()

window.__scale = async (pct: number) => {
  const root = document.getElementById('root')!
  if (cssZoom) {
    if (pct === 100) root.style.removeProperty('zoom')
    else root.style.setProperty('zoom', String(pct / 100))
  } else {
    applyViewportScale(pct)
  }
  // Let the engine take the new viewport, then size the panel the way the app's
  // drawers do: from innerHeight in px.
  await new Promise(r => setTimeout(r, 300))
  document.getElementById('panel')!.style.height = `${window.innerHeight}px`
  await new Promise(r => requestAnimationFrame(() => r(null)))
  return {
    viewport: meta.content,
    scale: window.visualViewport?.scale ?? 1,
    innerHeight: window.innerHeight,
    innerWidth: window.innerWidth,
    shellBottom: Math.round(rect('shell').bottom),
    composerBottom: Math.round(rect('composer').bottom),
    panelBottom: Math.round(rect('panel').bottom),
    scrollHeight: document.documentElement.scrollHeight,
    bodyFontPx: parseFloat(getComputedStyle(document.getElementById('body-text')!).fontSize),
  }
}

/** The shell's own frame: App.tsx draws `h-screen supports-[height:100dvh]:h-dvh`
 *  with an inner scroller and the composer at the bottom. */
function Scene() {
  return (
    <>
      <div id="shell" className="h-screen supports-[height:100dvh]:h-dvh w-full flex flex-col overflow-hidden bg-bg text-text">
        <div className="h-11 shrink-0 flex items-center px-3 border-b border-border text-[13px] font-semibold">Top bar</div>
        <div className="flex-1 min-h-0 overflow-y-auto p-3 space-y-2">
          {Array.from({ length: 30 }, (_, i) => (
            <div key={i} id={i === 0 ? 'body-text' : undefined} className="text-[13px]">Message line {i + 1}: default 13px dashboard text.</div>
          ))}
        </div>
        <div id="composer" className="h-14 shrink-0 flex items-center px-3 border-t border-border bg-bg-elevated text-[14px]">Message box</div>
      </div>
      <div id="panel" className="fixed right-0 top-0 w-10 bg-accent opacity-60" aria-hidden="true" />
    </>
  )
}

createRoot(document.getElementById('root')!).render(<Scene />)
