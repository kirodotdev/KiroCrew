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
 * Two CONTROLS show why the page scale takes this shape. `?mode=css-zoom` scales
 * with CSS `zoom` on #root: a `100dvh` shell and an `innerHeight` panel grow past
 * the screen. `?mode=keep-width` sets the same scales but keeps
 * `width=device-width`: the layout stays the device size and the shell ends below
 * the visible screen.
 *
 * window.__scale(pct) applies a scale and returns the measurements.
 */
import { useEffect, useState } from 'react'
import { createRoot } from 'react-dom/client'
import indexHtml from '../index.html?raw'
import '../src/index.css'
import { applyViewportScale, VIEWPORT_SCALE_MAX, VIEWPORT_SCALE_MIN } from '../src/utils/viewportScale'
import { useZoom } from '../src/hooks/useZoom'
import { SettingsStepper } from '../src/components/settings'
import { initI18n } from '../src/i18n/all'
import { i18nT } from '../src/i18n/t'

const params = new URLSearchParams(location.search)
const cssZoom = params.get('mode') === 'css-zoom'
const keepWidth = params.get('mode') === 'keep-width'
const withSettings = params.get('settings') === '1'
await initI18n()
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
  scrollWidth: number
  visualHeight: number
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
  } else if (keepWidth) {
    // The second control: the same scales, but width=device-width kept.
    const f = String(pct / 100)
    meta.content = shippedViewport()
      .replace(/initial-scale=[^,]*/, 'initial-scale=' + f)
      .replace(/maximum-scale=[^,]*/, 'maximum-scale=' + f) + ', minimum-scale=' + f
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
    scrollWidth: document.documentElement.scrollWidth,
    visualHeight: Math.round(window.visualViewport?.height ?? window.innerHeight),
    bodyFontPx: parseFloat(getComputedStyle(document.getElementById('body-text')!).fontSize),
  }
}

/** `?settings=1`: the REAL `SettingsStepper` driven by the REAL `useZoom` hook,
 *  with the same props DisplayPanel passes (pages/settings/DisplayPanel.tsx, the
 *  Zoom Level row). On a touch device its Increase button rescales the whole page;
 *  on a desktop browser `pageZoom` is false, so DisplayPanel keeps its keyboard
 *  hint and the meta is never touched. The status line prints the live values. */
function ZoomRow() {
  const { zoom, zoomSupported, pageZoom, zoomIn, zoomOut, setZoom } = useZoom()
  // Read the meta after the hook's own layout effect has written it, not during
  // render, so the line never shows the previous step's value.
  const [metaNow, setMetaNow] = useState(meta.content)
  useEffect(() => { setMetaNow(meta.content) }, [zoom])
  return (
    <div className="border-b border-border px-3 py-2" data-zoom-row>
      {pageZoom ? (
        <SettingsStepper label={i18nT('pages.settings.displayPanel.zoom_level')} value={zoom} suffix="%" onIncrement={zoomIn} onDecrement={zoomOut} onSet={setZoom} min={VIEWPORT_SCALE_MIN} max={VIEWPORT_SCALE_MAX} decrementDisabled={zoom <= VIEWPORT_SCALE_MIN} />
      ) : null}
      <div id="zoom-status" className="text-[11px] text-muted font-mono">
        pageZoom={String(pageZoom)} zoomSupported={String(zoomSupported)} meta="{metaNow}"
      </div>
    </div>
  )
}

/** The shell's own frame: App.tsx draws `h-screen supports-[height:100dvh]:h-dvh`
 *  with an inner scroller and the composer at the bottom. */
function Scene() {
  return (
    <>
      <div id="shell" className="h-screen supports-[height:100dvh]:h-dvh w-full flex flex-col overflow-hidden bg-bg text-text">
        <div className="h-11 shrink-0 flex items-center px-3 border-b border-border text-[13px] font-semibold">Top bar</div>
        {withSettings && <ZoomRow />}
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
