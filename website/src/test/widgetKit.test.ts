import { describe, it, expect } from 'vitest'
import { buildSrcdoc, readThemeVars, resolveWidgetTheme } from '../lib/widgetSrcdoc'
import { chartScriptTags, htmlUsesCharts, htmlUsesKit, widgetKitPlan } from '../lib/widgetKit'
import { WIDGET_KIT_ASSETS } from '../lib/widgetKitAssets'
import { D3_RUNTIME_PATH, PLOT_RUNTIME_PATH, TAILWIND_RUNTIME_PATH } from '../lib/vendorPaths'

const origin = window.location.origin
const d3Src = origin + D3_RUNTIME_PATH
const plotSrc = origin + PLOT_RUNTIME_PATH
const RUNTIME_MARK = 'window.KC = {'
const CSS_MARK = '@layer theme, base, components, utilities;'

function build(html: string, kit = true): string {
  return buildSrcdoc({ html, themeVars: { '--bg': '#000', '--text': '#fff' }, mode: 'dark', includeHeightReporter: true, ...(kit ? { widgetKit: WIDGET_KIT_ASSETS } : {}) })
}

function scriptSrc(doc: string): string[] {
  const policy = /http-equiv="Content-Security-Policy" content="([^"]*)"/.exec(doc)?.[1] ?? ''
  const directive = policy.split(';').map(part => part.trim()).find(part => part.startsWith('script-src ')) ?? ''
  return directive.split(/\s+/).slice(1)
}

describe('widget kit', () => {
  it('leaves a page without the kc root class exactly as it is today', () => {
    for (const html of ['<p>hi</p>', '<div class="kc-like card">x</div><script>KC.chart</script>']) {
      const withKit = build(html)
      expect(withKit).toBe(build(html, false))
      expect(withKit).not.toContain(RUNTIME_MARK)
      expect(withKit).not.toContain(CSS_MARK)
      expect(withKit).not.toContain(D3_RUNTIME_PATH)
      expect(withKit).not.toContain(PLOT_RUNTIME_PATH)
    }
  })

  it('leaves a kc page alone on a surface that does not turn the kit on', () => {
    const out = build('<div class="kc"><h1>x</h1></div>', false)
    expect(out).not.toContain(RUNTIME_MARK)
    expect(out).not.toContain(CSS_MARK)
  })

  it('adds the stylesheet and the runtime, ahead of the page, but no chart library to a kc page that draws no chart', () => {
    const out = build('<div class="kc"><h1 id="page-start">Title</h1></div>')
    expect(out).toContain(CSS_MARK)
    expect(out).toContain(RUNTIME_MARK)
    expect(out.indexOf(RUNTIME_MARK)).toBeLessThan(out.indexOf('id="page-start"'))
    expect(out).not.toContain(D3_RUNTIME_PATH)
    expect(out).not.toContain(PLOT_RUNTIME_PATH)
    expect(scriptSrc(out)).toEqual(scriptSrc(build('<p>plain</p>')))
  })

  it('loads d3 then Plot from the dashboard origin, in the head, for a kc page that draws a chart', () => {
    for (const script of ["KC.chart('#c', () => ({ marks: [] }))", 'Plot.plot({ marks: [] })']) {
      const out = build(`<div class="kc"><div id="c"></div><script>${script}</script></div>`)
      const tags = [...out.matchAll(/<script src="([^"]*)"/g)].map(match => match[1])
      expect(tags).toEqual([origin + TAILWIND_RUNTIME_PATH, d3Src, plotSrc])
      expect(out.indexOf(plotSrc)).toBeLessThan(out.indexOf('</head>'))
      expect(out).toContain(`<script src="${d3Src}" crossorigin="anonymous"></script>`)
    }
  })

  it('admits exactly the two chart files in script-src, and only for a page that draws a chart', () => {
    const base = scriptSrc(build('<p>plain</p>'))
    const chart = scriptSrc(build('<div class="kc"><script>KC.chart("#c", {})</script></div>'))
    expect(chart).toEqual([...base.slice(0, 2), d3Src, plotSrc, ...base.slice(2)])
    expect(base).not.toContain(d3Src)
  })

  it('keeps the runtime off any channel of its own', () => {
    const runtime = WIDGET_KIT_ASSETS.runtime
    for (const channel of ['postMessage', 'localStorage', 'sessionStorage', 'fetch(', 'XMLHttpRequest', '__KC_STATE__', 'data-ask']) {
      expect(runtime).not.toContain(channel)
    }
    expect(runtime.toLowerCase()).not.toContain('</script')
  })

  it('scopes every stylesheet rule under the kc root class', () => {
    // Every selector line in the components layer starts with `.kc`.
    const layer = WIDGET_KIT_ASSETS.css.split('@layer components {')[1].split('@keyframes')[0]
    const selectors = layer.split('\n').map(line => line.trim())
      .filter(line => line.includes('{') && !line.startsWith('@') && !line.startsWith('/*'))
      .map(line => line.split('{')[0].trim())
    expect(selectors.length).toBeGreaterThan(50)
    expect(selectors.filter(selector => !selector.startsWith('.kc'))).toEqual([])
  })

  it('outlines nested neutral cards and inactive flow nodes on the base fill', () => {
    const css = WIDGET_KIT_ASSETS.css
    const rule = (selector: string) => css.split(`${selector} {`)[1].split('}')[0]
    const card = rule('.kc :is(.card, .canvas) :where(.card:not(.framed, .ok, .warn, .danger, .accent))')
    const node = rule('.kc :is(.card, .canvas) .flow > .node:not(.active)')
    for (const edge of [card, node]) expect(edge.trim()).toBe('box-shadow: var(--ring);')
    expect(rule('.kc .card')).toContain('background: var(--surface-1);')
    expect(rule('.kc .flow > .node')).toContain('background: var(--surface-1);')
    // Controls inside keep one fill and one label colour in every container.
    expect(css).not.toMatch(/--control-|--surface-3/)
    expect(rule('.kc .btn')).toContain('background: var(--surface-2); color: var(--text);')
  })

  it('finds the root class as a whole word in any class attribute form', () => {
    expect(htmlUsesKit('<div class="kc">')).toBe(true)
    expect(htmlUsesKit('<div class="page kc wide">')).toBe(true)
    expect(htmlUsesKit("<div class='kc'>")).toBe(true)
    expect(htmlUsesKit('<div CLASS = kc>')).toBe(true)
    expect(htmlUsesKit('<div class="k&#99;">')).toBe(true)
    expect(htmlUsesKit('<div class="kc-tip">')).toBe(false)
    expect(htmlUsesKit('<div class="xkc">')).toBe(false)
    expect(htmlUsesKit('<p>kc</p>')).toBe(false)
    expect(htmlUsesCharts('<script>Plot.lineY(d)</script>')).toBe(true)
    expect(htmlUsesCharts('<p>no chart</p>')).toBe(false)
  })

  it.each([
    '<div class="KC"></div>',
    '<div data-class="kc"></div>',
    '<pre>&lt;div class="kc"&gt; KC.chart</pre>',
    '<!-- <div class="kc"> -->',
    "<script>const example = '<div class=\"kc\">'</script>",
    '<style>/* <div class="kc"> */</style>',
    '<template><div class="kc"></div></template>',
  ])('does not opt in from inert examples or different class tokens: %s', html => {
    expect(htmlUsesKit(html)).toBe(false)
    expect(widgetKitPlan(html, WIDGET_KIT_ASSETS, origin)).toBeNull()
    expect(build(html)).toBe(build(html, false))
  })

  it('serializes chart URLs and nonces as DOM attributes without loading them', () => {
    const src = origin + '/chart?a="quoted"&b=1'
    const nonce = 'nonce"<&'
    const tags = chartScriptTags({ assets: WIDGET_KIT_ASSETS, chartScripts: [src] }, nonce)
    const doc = new DOMParser().parseFromString(tags, 'text/html')
    const scripts = doc.querySelectorAll('script')
    expect(scripts).toHaveLength(1)
    expect(scripts[0].getAttribute('src')).toBe(src)
    expect(scripts[0].getAttribute('nonce')).toBe(nonce)
    expect(scripts[0].getAttribute('crossorigin')).toBe('anonymous')
    expect(chartScriptTags(null, nonce)).toBe('')
  })

  it('uses non-colliding list rows without an important display override', () => {
    const css = WIDGET_KIT_ASSETS.css
    expect(css).toMatch(/\.kc \.list-row \{ display: flex;/)
    expect(css).not.toContain('.list-item')
    expect(css).not.toMatch(/display: flex\s*!important/)
    expect(css).toContain('.kc .list-row + .list-row')
  })

  it('styles tabs on the kit root as well as descendants', () => {
    expect(WIDGET_KIT_ASSETS.css).toContain('.kc[data-tabs], .kc [data-tabs] {')
    expect(WIDGET_KIT_ASSETS.css).toContain('.kc[data-tabs] > .seg, .kc [data-tabs] > .seg {')
  })

  it('uses the accent foreground for primary buttons and active steps', () => {
    const css = WIDGET_KIT_ASSETS.css
    for (const selector of ['.kc .btn.primary', '.kc .steps > li.active::before']) {
      expect(css).toContain(selector + ' { background: var(--accent); color: var(--accent-fg); }')
    }
    const style = document.documentElement.style
    const previous = style.getPropertyValue('--accent-fg')
    try {
      style.setProperty('--accent-fg', '#000000')
      expect(readThemeVars()['--accent-fg']).toBe('#000000')
      const out = buildSrcdoc({ html: '<div class="kc"></div>', themeVars: readThemeVars(), mode: 'light', widgetKit: WIDGET_KIT_ASSETS })
      expect(out).toContain('--accent-fg:#000000')
    } finally {
      if (previous) style.setProperty('--accent-fg', previous)
      else style.removeProperty('--accent-fg')
    }
    const lightCanvas = resolveWidgetTheme('<div class="bg-white text-black">Example</div>', { '--accent-fg': '#000000' }, 'dark')
    expect(lightCanvas.mode).toBe('light')
    expect(lightCanvas.themeVars['--accent-fg']).toBe('#ffffff')
  })

  it('fills RTL slider tracks from the right without changing LTR defaults', () => {
    expect(WIDGET_KIT_ASSETS.css).toContain('linear-gradient(var(--range-direction, to right),')
    expect(WIDGET_KIT_ASSETS.css).toContain('.kc input[type="range"]:dir(rtl) { --range-direction: to left; }')
  })

  it('hides resting scrollbars in both engines without removing horizontal scrolling', () => {
    const css = WIDGET_KIT_ASSETS.css
    expect(css).toContain('.kc :is(pre, .table-wrap, .seg) { scrollbar-width: none; }')
    expect(css).toContain('.kc :is(pre, .table-wrap, .seg)::-webkit-scrollbar { display: none; }')
    for (const selector of ['.kc pre', '.kc .table-wrap', '.kc .seg']) {
      const rule = css.split(selector + ' {')[1].split('}')[0]
      expect(rule).toContain('overflow-x: auto;')
    }
  })

})
