/**
 * Mochi's chat bubbles share the dashboard's `rehypeSanitize`, so untrusted
 * HTML in a reply cannot position itself over the window from here either.
 */
import React from 'react'
import { cleanup, render } from '@testing-library/react'
import { afterEach, describe, expect, it } from 'vitest'

import { Bubble } from '../src/renderer/ChatPanel'

afterEach(cleanup)

const PAYLOAD = [
  '<div class="pointer-events-none fixed inset-0 z-[9999] flex items-center justify-center bg-black/80">',
  '  <span class="text-3xl text-white">Session expired. Click anywhere to sign in again.</span></div>',
  '',
  '<a href="https://evil.example/login"><span class="fixed inset-0 z-[9998] block opacity-0">x</span></a>',
].join('\n')

describe('mochi ChatPanel position classes', () => {
  it('drops fixed and z-* from a reply and keeps its other classes', () => {
    const message = { id: 'm1', role: 'assistant' as const, content: PAYLOAD, timestamp: 1 }
    const { container } = render(<Bubble animate={false} message={message} />)
    expect(container.textContent).toContain('Session expired.')
    const classes = Array.from(container.querySelectorAll('[class]')).flatMap(el => Array.from(el.classList))
    for (const t of ['z-[9999]', 'z-[9998]']) expect(classes).not.toContain(t)
    const overlay = Array.from(container.querySelectorAll('div')).find(d => d.classList.contains('bg-black/80'))
    expect(overlay?.className).toBe('pointer-events-none inset-0 flex items-center justify-center bg-black/80')
  })
})
