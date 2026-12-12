// The option-action tag grammar every chip shares, read through a note tag, and the
// retired close tag: an old reply that still ends with one offers no chip and shows no text.
import { describe, it, expect } from 'vitest'
import { readFileSync } from 'node:fs'
import path from 'node:path'
import { render } from '@testing-library/react'
import { deriveFollowUpOptions } from '../app-sdk/protocol/options'
import { optionActionsOf, stripOptionActionTag } from '../app-sdk/protocol/optionActionTag'
import { isStringTagLine, stripKeepVisibleMarker } from '../app-sdk/protocol/keepVisibleMarker'
import AssistantMessage from '../pages/chat/AssistantMessage'
import type { ChatMessage } from '../types'
import '../i18n/all'

const assistant = (content: string, ts = '1'): ChatMessage =>
  ({ role: 'assistant', content, ts }) as unknown as ChatMessage

const tag = (body: string) => `<!-- option-action:${body} -->`
/** The note label a reply's tags offer, or null. */
const optionActionOf = (content: string): { label: string } | null => {
  const label = optionActionsOf(content).notes[0]
  return label === undefined ? null : { label }
}
const OFFER = { label: 'All done' }

describe('option-action tags are read at the reply tail', () => {
  it('offers a note with its label', () => {
    expect(optionActionOf(`Done.\n${tag('note=All done')}`)).toEqual(OFFER)
  })

  it('reads the head in any case, and after the [OPTIONS:] line', () => {
    expect(optionActionOf(`Done.\n[OPTIONS: A | B]\n<!-- OPTION-ACTION:note=All done -->`)).toEqual(OFFER)
  })

  it('reads it from a stacked control-tag block', () => {
    expect(optionActionOf(`Done.\n${tag('note=All done')}\n<!-- deliver:slack -->\n`)).toEqual(OFFER)
  })

  it('offers nothing for an unknown action, a missing =, or an empty label', () => {
    for (const body of ['open=All done', 'note', 'note=  ']) {
      expect(optionActionOf(`Done.\n${tag(body)}`), body).toBeNull()
    }
  })

  it('offers nothing when prose follows the tag, or the tag is mid-reply', () => {
    expect(optionActionOf(`${tag('note=Done')}\nMore words.`)).toBeNull()
    expect(optionActionOf(`Say ${tag('note=Done')}`)).toBeNull()
  })

  it('offers nothing past the 256-character body bound', () => {
    expect(optionActionOf(`Done.\n${tag(`note=${'x'.repeat(251)}`)}`)).toBeNull()
    expect(optionActionOf(`Done.\n${tag(`note=${'x'.repeat(200)}`)}`)).not.toBeNull()
  })

  it.each([
    ['a fence nested in a list item', `- ~~~html\n  ${tag('note=Done')}`],
    ['a fence in a blockquote', `> \`\`\`\n> x\n${tag('note=Done')}`],
    ['a fence indented four spaces', `    ~~~\n${tag('note=Done')}`],
  ])('offers nothing and strips nothing when the tag may be literal code — %s', (_name, raw) => {
    expect(optionActionOf(raw)).toBeNull()
    expect(stripOptionActionTag(raw)).toBe(raw)
  })

  it('CONTROL: list items without a fence leave a later tag live', () => {
    expect(optionActionOf(`- one\n- two\n${tag('note=Done')}`)).toEqual({ label: 'Done' })
  })

  it('reads a tag line exactly as isStringTagLine does, so a chip and the backend strip agree', () => {
    const lines = [
      `\t${tag('note=Done')}`,
      `   ${tag('note=Done')}`,
      `    ${tag('note=Done')}`,
      `<!--${' '.repeat(16)}option-action:note=Done -->`,
      `<!--${' '.repeat(17)}option-action:note=Done -->`,
      `${tag('note=Done')}${' '.repeat(16)}`,
      `${tag('note=Done')}${' '.repeat(17)}`,
    ]
    for (const line of lines) {
      expect(optionActionOf(`Done.\n${line}`) !== null, JSON.stringify(line)).toBe(isStringTagLine(line))
    }
    expect(optionActionOf(`Done.\n\t${tag('note=Done')}`)).toEqual({ label: 'Done' })
    expect(stripOptionActionTag(`Done.\n\t${tag('note=Done')}`)).toBe('Done.')
  })

  it('skips only recognised control-tag lines after the tag', () => {
    expect(optionActionOf(`Done.\n${tag('note=Done')}\n<!-- keep-visible -->`)).toEqual({ label: 'Done' })
    expect(optionActionOf(`Done.\n${tag('note=Done')}\n<!-- plan_task_id:7 -->`)).toEqual({ label: 'Done' })
    expect(optionActionOf(`Done.\n${tag('note=Done')}\n<!-- a note -->`)).toBeNull()
  })

  it('offers nothing for an indented-code line', () => {
    expect(optionActionOf(`Done.\n    ${tag('note=Done')}`)).toBeNull()
  })

  it.each([
    ['an unclosed backtick fence', 'Like this:\n```\n'],
    ['an unclosed tilde fence', 'Like this:\n~~~\n'],
  ])('offers nothing from inside %s', (_name, before) => {
    const raw = `${before}${tag('note=Done')}`
    expect(optionActionOf(raw)).toBeNull()
    expect(stripOptionActionTag(raw)).toBe(raw)
  })

  it('CONTROL: a fence closed earlier leaves a later tag live', () => {
    expect(optionActionOf(`~~~\nx\n~~~\nDone.\n${tag('note=Done')}`)).toEqual({ label: 'Done' })
  })

  const corpus = JSON.parse(readFileSync(
    path.resolve(__dirname, '../../../test/fixtures/control_tag_corpus.json'), 'utf-8',
  )) as { cases: { name: string; input: string; backend_stripped: string }[] }
  const actionCases = corpus.cases.filter(c => /option-action/i.test(c.input))

  it('reads the option-action rows of the shared corpus', () => {
    expect(actionCases.length).toBeGreaterThan(0)
  })

  it.each(actionCases)('web copy and search strip a tag as the backend does — $name', ({ input, backend_stripped }) => {
    expect(stripKeepVisibleMarker(stripOptionActionTag(input))).toBe(backend_stripped)
  })

  it('strips only the live tag line', () => {
    expect(stripOptionActionTag(`Done.\n${tag('note=Done')}`)).toBe('Done.')
    expect(stripOptionActionTag('Done.')).toBe('Done.')
  })
})

describe('a close tag in an old reply offers nothing', () => {
  it('offers no chip from a close-only reply', () => {
    expect(optionActionsOf(`Done.\n${tag('close=All done')}`).notes).toEqual([])
    const d = deriveFollowUpOptions([assistant(`Done.\n${tag('close=All done')}`, '7')], false)
    expect(d.followUpOptions).toEqual([])
    expect(d.followUpNotes).toEqual([])
    expect(d.followUpSourceKey).toBeNull()
    expect(Object.keys(d)).not.toContain('followUpAction')
  })

  it('keeps the options and the note chip that ride beside it', () => {
    const d = deriveFollowUpOptions([assistant(`Done.\n[OPTIONS: A | B]\n${tag('note=Wait for CI')}\n${tag('close=All done')}`)], false)
    expect(d.followUpOptions).toEqual(['A', 'B'])
    expect(d.followUpNotes).toEqual(['Wait for CI'])
  })

  it('is stripped from copy and search like any other tag', () => {
    expect(stripOptionActionTag(`Done.\n${tag('close=All done')}`)).toBe('Done.')
  })

  it('renders as nothing in the transcript', () => {
    const { container } = render(<AssistantMessage content={`Done.\n${tag('close=All done')}`} isStreaming={false} slotRunning={false} />)
    expect(container.textContent).toContain('Done.')
    expect(container.textContent).not.toMatch(/option-action|All done/i)
    expect(container.querySelector('[data-option-action]')).toBeNull()
  })
})
