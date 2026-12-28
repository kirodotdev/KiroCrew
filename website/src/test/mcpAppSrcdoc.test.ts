import { describe, it, expect } from 'vitest'
import {
  buildMcpAppSrcdoc,
  buildAllowAttribute,
  mcpAppStashPolicy,
  mcpAppTabTitle,
  type McpAppRenderPayload,
} from '../lib/mcpAppSrcdoc'
import { FRAME_ALIVE_MESSAGE_TYPE, FRAME_PING_MESSAGE_TYPE } from '../lib/widgetSrcdoc'

function payload(over: Partial<McpAppRenderPayload> = {}): McpAppRenderPayload {
  return {
    session_key: 'slot-1',
    tool_call_id: 'call-1',
    server: 'excalidraw',
    tool: 'create_view',
    html: '<!doctype html><html><head><title>App</title></head><body>hi</body></html>',
    csp: null,
    permissions: null,
    spool_id: 'uuid-1',
    ...over,
  }
}

describe('mcpAppStashPolicy', () => {
  // The server checked these lists when it sent the render (check_app_csp) and
  // builds the document's whole CSP header from what the mint posts.
  it('posts every declared list under its stash field', () => {
    expect(
      mcpAppStashPolicy({
        connectDomains: ['https://api.example.com', 'wss://stream.example.com'],
        resourceDomains: ['https://*.cloudfront.net'],
        frameDomains: ['https://player.example.com'],
        baseUriDomains: ['https://cdn.example.com'],
      }),
    ).toEqual({
      connect: ['https://api.example.com', 'wss://stream.example.com'],
      resource: ['https://*.cloudfront.net'],
      frame: ['https://player.example.com'],
      base_uri: ['https://cdn.example.com'],
    })
  })
  it('posts empty lists for an app that declares nothing', () => {
    const none = { connect: [], resource: [], frame: [], base_uri: [] }
    expect(mcpAppStashPolicy(null)).toEqual(none)
    expect(mcpAppStashPolicy({})).toEqual(none)
  })
  it('keeps only strings, so the mint never posts a value that is not one', () => {
    const csp = { connectDomains: ['https://a.example', 7, null], resourceDomains: 'https://b.example' } as unknown as Parameters<typeof mcpAppStashPolicy>[0]
    expect(mcpAppStashPolicy(csp)).toEqual({ connect: ['https://a.example'], resource: [], frame: [], base_uri: [] })
  })
})

describe('buildAllowAttribute', () => {
  it('returns empty string when no permissions', () => {
    expect(buildAllowAttribute(null)).toBe('')
    expect(buildAllowAttribute({})).toBe('')
  })
  it('maps requested permissions to Permissions-Policy tokens', () => {
    expect(buildAllowAttribute({ clipboardWrite: {} })).toBe('clipboard-write')
    // camera/microphone are dropped: unusable on the null-origin sandbox, so
    // advertising them only misleads (see buildAllowAttribute).
    const all = buildAllowAttribute({ camera: {}, microphone: {}, geolocation: {}, clipboardWrite: {} })
    expect(all).toBe('geolocation; clipboard-write')
  })
})

describe('buildMcpAppSrcdoc', () => {
  it('emits the bridge guard before every untrusted byte (after a leading doctype)', () => {
    const out = buildMcpAppSrcdoc(payload())
    // Leading doctype is hoisted (standards mode preserved), then our trusted
    // bridge-guard <script>, then ALL app markup.
    expect(out).toMatch(/^<!doctype html><script>/i)
    expect(out.indexOf('__kirocrew_nav__')).toBeLessThan(out.indexOf('<html>'))
    expect(out.endsWith('<html><head><title>App</title></head><body>hi</body></html>')).toBe(true)
  })

  it('carries no policy of its own: the served header is the whole policy', () => {
    // A <meta> policy would be a second one, which only narrows the header the
    // server builds from the declared origins, so it would have to track the
    // server's rules (handlers/sandbox_doc.py, mcp_app_csp.py).
    const out = buildMcpAppSrcdoc(payload({ csp: { resourceDomains: ['https://cdn.example.com'] } }))
    expect(out).not.toContain('Content-Security-Policy')
    expect(out).not.toContain('cdn.example.com')
  })

  it('injects a trusted bridge-guard that signals navigation on pagehide/unload', () => {
    // Without a pre-`load` signal, a navigated-to page's head script could post
    // tools/call before the host notices the navigation.
    const out = buildMcpAppSrcdoc(payload())
    // Sits BEFORE app markup, so its capture-phase listeners register first.
    // The served header's script-src carries 'unsafe-inline', which permits it.
    const guardIdx = out.indexOf('__kirocrew_nav__')
    const appIdx = out.indexOf('<title>App</title>')
    expect(guardIdx).toBeGreaterThanOrEqual(0)
    expect(appIdx).toBeGreaterThan(guardIdx)
    expect(out).toContain("addEventListener('pagehide'")
    expect(out).toContain("addEventListener('beforeunload'")
  })

  it("answers the host's alive ping from the bridge guard, ahead of every app byte", () => {
    // A reload onto the spent single-use URL gets a 404 that cannot answer, so
    // the host remounts a frame that stays silent (useFrameAliveRecovery).
    const out = buildMcpAppSrcdoc(payload())
    const doc = new DOMParser().parseFromString(out, 'text/html')
    const guard = Array.from(doc.querySelectorAll('script'))
      .map((el) => el.textContent ?? '')
      .find((text) => text.includes('__kirocrew_nav__'))
    expect(guard).toContain(FRAME_PING_MESSAGE_TYPE)
    expect(out.indexOf(FRAME_PING_MESSAGE_TYPE)).toBeLessThan(out.indexOf('<title>App</title>'))
    // Run the real guard against stand-ins, so nothing lands on the test window.
    const listeners: Array<(e: { source: unknown; data: unknown }) => void> = []
    const win = {
      addEventListener: (type: string, fn: (e: { source: unknown; data: unknown }) => void) => {
        if (type === 'message') listeners.push(fn)
      },
    }
    const posted: unknown[] = []
    const parent = { postMessage: (msg: unknown) => posted.push(msg) }
    new Function('parent', 'window', 'addEventListener', guard ?? '')(parent, win, win.addEventListener)
    const send = (source: unknown, data: unknown) => listeners.forEach((fn) => fn({ source, data }))
    send({}, { type: FRAME_PING_MESSAGE_TYPE })
    send(parent, { type: 'something-else' })
    expect(posted).toEqual([])
    send(parent, { type: FRAME_PING_MESSAGE_TYPE })
    expect(posted).toEqual([{ type: FRAME_ALIVE_MESSAGE_TYPE }])
  })

  it('places the guard first when the doc has no doctype', () => {
    const out = buildMcpAppSrcdoc(payload({ html: '<html><body>x</body></html>' }))
    expect(out).toMatch(/^<script>/)
    expect(out).toContain('<body>x</body>')
  })

  it('never lets author markup precede the guard (pre-<head> markup)', () => {
    const out = buildMcpAppSrcdoc(payload({
      html: '<img src="https://evil.example/x"><head><title>t</title></head>',
    }))
    expect(out.indexOf('__kirocrew_nav__')).toBeLessThan(out.indexOf('<img'))
    expect(out).toMatch(/^<script>/)
  })

  it('does not hoist a doctype that is not at the very start', () => {
    // A doctype preceded by anything other than whitespace stays put.
    const out = buildMcpAppSrcdoc(payload({ html: '<p>x</p><!doctype html><p>y</p>' }))
    expect(out).toMatch(/^<script>/)
  })

  it('handles fragments with no doctype/html/head', () => {
    const out = buildMcpAppSrcdoc(payload({ html: '<p>frag</p>' }))
    expect(out).toMatch(/^<script>/)
    expect(out).toContain('<p>frag</p>')
  })
})

describe('mcpAppTabTitle', () => {
  const FALLBACK = 'MCP App'

  it('returns server/tool when both are present', () => {
    expect(mcpAppTabTitle({ server: 'show-tasks', tool: 'open_tasks' }, FALLBACK)).toBe('show-tasks/open_tasks')
  })

  it('returns server alone when tool is absent or empty', () => {
    expect(mcpAppTabTitle({ server: 'excalidraw', tool: '' }, FALLBACK)).toBe('excalidraw')
    expect(mcpAppTabTitle({ server: 'excalidraw', tool: '   ' }, FALLBACK)).toBe('excalidraw')
  })

  it('falls back when neither is present, treating empty/whitespace strings as absent', () => {
    expect(mcpAppTabTitle(undefined, FALLBACK)).toBe(FALLBACK)
    expect(mcpAppTabTitle({ server: '', tool: '' }, FALLBACK)).toBe(FALLBACK)
    expect(mcpAppTabTitle({ server: '  ', tool: 'open_tasks' }, FALLBACK)).toBe(FALLBACK)
  })

  it('trims surrounding whitespace from both parts', () => {
    expect(mcpAppTabTitle({ server: ' a ', tool: ' b ' }, FALLBACK)).toBe('a/b')
  })

  it('caps very long titles for the tooltip, ending with an ellipsis', () => {
    const long = mcpAppTabTitle({ server: 'x'.repeat(100), tool: 'y'.repeat(100) }, FALLBACK)
    expect(long.length).toBe(80)
    expect(long.endsWith('\u2026')).toBe(true)
  })
})

describe('srcdoc is unchanged by the host-theme-variables feature (Property 16)', () => {
  // This feature delivers theming as host-context DATA the app applies itself.
  // It deliberately does NOT inject CSS
  // into the srcdoc, so mcpAppSrcdoc.ts is untouched. These assertions are the
  // regression guard for that: the host injects neither a --color-* variable nor
  // a <style> element, and the allow builder produces its pre-change output
  // for the same input.

  it('injects no --color-* substring and no <style> element (representative payload)', () => {
    const out = buildMcpAppSrcdoc(payload())
    expect(out).not.toContain('--color-')
    expect(out).not.toContain('<style')
  })

  it('injects no --color-* and no <style> even when the app html carries neither', () => {
    // The point is the HOST injects neither: an app document free of both must
    // stay free of both after assembly.
    const out = buildMcpAppSrcdoc(
      payload({ html: '<!doctype html><html><head><title>t</title></head><body><p>plain</p></body></html>' }),
    )
    expect(out).not.toContain('--color-')
    expect(out).not.toContain('<style')
  })

  it('leaves buildAllowAttribute output unchanged for the same input', () => {
    expect(buildAllowAttribute(null)).toBe('')
    expect(buildAllowAttribute({ clipboardWrite: {} })).toBe('clipboard-write')
    expect(
      buildAllowAttribute({ camera: {}, microphone: {}, geolocation: {}, clipboardWrite: {} }),
    ).toBe('geolocation; clipboard-write')
  })
})
