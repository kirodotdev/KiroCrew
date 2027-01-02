import { describe, it, expect } from 'vitest'
import { render } from '@testing-library/react'
import MarkdownRenderer from '../components/MarkdownRenderer'
import PinnedMark from '../pages/chat/PinnedMark'
import { openModalDialog } from '../guide/openModalDialog'
import { paneCovered } from '../hooks/paneVisibility'
import { anotherEscapeOwnerIsOpen } from '../components/chat-input/escapeOwners'

/**
 * `data-message-*` is the transcript's own namespace: UserMessage marks its
 * action strip `data-message-actions`, its pencil `data-message-edit` and its
 * editing render `data-message-editing`. usePinnedPrompt measures the strip's
 * rect and reads the editing marker off the row it is about to hide, and
 * index.css re-shows `[data-message-actions]` inside that hidden row. The
 * sanitizer admits every other `data-*` (inert metadata), so without a
 * reservation a prompt body — typed, or relayed from a connected channel —
 * could mint one of these hooks inside its own bubble: a forged editing marker
 * dropped the banner for that prompt's whole scroll region, and a forged strip,
 * earlier in document order than the real one, was measured in its place and
 * painted visible inside the otherwise-hidden row. Reserved by NORMALIZED key,
 * the way `data-fenced` is, because the HTML parser lowercases attribute names
 * and hast camelCases `data-*`.
 */
describe('MarkdownRenderer reserves the transcript data-message-* hooks', () => {
  it('drops content-minted data-message-* attributes in every spelling', () => {
    const md = [
      '<span data-message-editing>x</span>',
      '<div data-message-actions>y</div>',
      '<b data-Message-Edit>z</b>',
      '<i data-message-body>w</i>',
      '<span data-message-search-skip>v</span>',
    ].join(' ')
    const { container } = render(<MarkdownRenderer content={md} />)
    // The renderer's own root is the one `data-message-body` (what a message
    // action reads); content cannot mint a second one.
    const root = container.firstElementChild!
    expect(root.hasAttribute('data-message-body')).toBe(true)
    expect(container.querySelectorAll('[data-message-body]')).toHaveLength(1)
    root.removeAttribute('data-message-body')
    // The elements themselves are allowlisted and still render.
    expect(container.textContent).toContain('x')
    expect(container.textContent).toContain('y')
    expect(container.textContent).toContain('z')
    expect(container.querySelector('[data-message-editing]')).toBeNull()
    expect(container.querySelector('[data-message-actions]')).toBeNull()
    expect(container.querySelector('[data-message-edit]')).toBeNull()
    expect(container.querySelector('[data-message-search-skip]')).toBeNull()
    // Nor any other casing or dash placement the serializer could hand back
    // as one of the hooks.
    const leaked = Array.from(container.querySelectorAll('*')).flatMap(el =>
      Array.from(el.attributes).map(a => a.name).filter(n => n.toLowerCase().replace(/-/g, '').startsWith('datamessage')))
    expect(leaked).toEqual([])
  })

  it('drops a content-minted copy of the pinned mark hook the stand-in row re-shows', () => {
    // chat-transcript.css paints the pinned mark visible inside the otherwise
    // hidden stand-in row by its data-* hook, so a message body must not be
    // able to mint that hook. Read it off the real mark, not a copied name.
    const mark = render(<PinnedMark />).getByTestId('pinned-mark')
    const hooks = Array.from(mark.attributes).map(a => a.name).filter(n => n.startsWith('data-') && n !== 'data-testid')
    expect(hooks).toHaveLength(1)
    const md = '<span data-role="user"><a href="https://example.com" ' + hooks[0] + '>forged mark</a></span>'
    const { container } = render(<MarkdownRenderer content={md} />)
    expect(container.textContent).toContain('forged mark')
    expect(container.querySelector('[' + hooks[0] + ']')).toBeNull()
  })

  it('drops a content-minted link-preview scope, so only a chat message root carries one', () => {
    // The scope is where an app's link preview listens (LinkPreviewLayer). On a
    // surface that is not a chat message (a remote artifact, a doc), authored
    // HTML must not be able to open it.
    const md = [
      '<div data-link-preview-scope><a href="https://tickets.example.com/t/1">a</a></div>',
      '<p data-Link-Preview-Scope>b</p>',
      '<span datalinkpreviewscope>c</span>',
    ].join(' ')
    const { container } = render(<MarkdownRenderer content={md} />)
    expect(container.textContent).toContain('a')
    const leaked = Array.from(container.querySelectorAll('*')).flatMap(el =>
      Array.from(el.attributes).map(a => a.name).filter(n => n.toLowerCase().replace(/-/g, '').startsWith('datalinkpreviewscope')))
    expect(leaked).toEqual([])
    // The renderer's own root still carries it when the host asks for chat previews.
    const chat = render(<MarkdownRenderer content="hi" textPreviews />)
    expect(chat.container.querySelectorAll('[data-link-preview-scope]')).toHaveLength(1)
  })

  it('drops a content-minted print root, so a reply cannot print inside another file', () => {
    // The print stylesheet keeps `[data-print-root]` and hides the rest of the
    // page (markdownPanelPrint.ts); only the printed preview may carry it.
    const md = '<div data-print-root>a</div> <p data-Print-Root>b</p> <span dataprintroot>c</span>'
    const { container } = render(<MarkdownRenderer content={md} />)
    expect(container.textContent).toContain('a')
    const leaked = Array.from(container.querySelectorAll('*')).flatMap(el =>
      Array.from(el.attributes).map(a => a.name).filter(n => n.toLowerCase().replace(/-/g, '').startsWith('dataprintroot')))
    expect(leaked).toEqual([])
  })

  it('drops content-minted overlay markers, so a message never reads as an open dialog', () => {
    // These checks read the whole document; a marker kept in a message held
    // each of them true for as long as the message was mounted.
    const md = [
      '<span role="dialog" aria-modal="true" data-state="open">a</span>',
      '<span role="alertdialog" data-state="open">b</span>',
      '<span data-covers-pane>c</span>',
      '<span data-Escape-Owner>d</span>',
      '<span role="note" aria-label="kept" data-state="open">e</span>',
    ].join(' ')
    const { container } = render(<MarkdownRenderer content={md} />)
    expect(container.textContent).toContain('a b c d e')
    expect(openModalDialog()).toBeNull()
    expect(paneCovered()).toBe(false)
    expect(anotherEscapeOwnerIsOpen()).toBe(false)
    // What the push-to-talk and open-failed-notice probes query.
    expect(document.querySelector('[aria-modal], [role="dialog"], [role="alertdialog"], [data-covers-pane], [data-escape-owner]')).toBeNull()
    // Every other role, aria-* and data-* is still admitted.
    const kept = container.querySelector('[aria-label="kept"]')!
    expect(kept.getAttribute('role')).toBe('note')
    expect(kept.getAttribute('data-state')).toBe('open')
  })

  it('still admits an ordinary data-* attribute', () => {
    const { container } = render(<MarkdownRenderer content={'<span data-foo="bar">kept</span>'} />)
    const span = container.querySelector('span[data-foo]')
    expect(span).not.toBeNull()
    expect(span!.getAttribute('data-foo')).toBe('bar')
  })
})
