/**
 * Only the main chat page's dock draws the app composer spot (`useComposerSpots`).
 * `ChatInput` draws the region only from its `appSpots` prop, so this reads every
 * module that renders `ChatInput` and checks that the dock is the one passing it.
 */
import { readdirSync, readFileSync } from 'node:fs'
import { join, relative, resolve } from 'node:path'
import { describe, expect, it } from 'vitest'

const SRC = resolve(__dirname, '..')

function sources(dir: string): string[] {
  return readdirSync(dir, { withFileTypes: true }).flatMap(entry => {
    const path = join(dir, entry.name)
    if (entry.isDirectory()) return entry.name === 'test' || entry.name === 'stories' ? [] : sources(path)
    return /\.tsx$/.test(entry.name) && !/\.test\.tsx$/.test(entry.name) ? [path] : []
  })
}

const renderers = sources(SRC)
  .filter(path => /<(?:Stable)?ChatInput\b/.test(readFileSync(path, 'utf8')))
  .map(path => relative(SRC, path).split('\\').join('/'))
  .sort()

describe('the app composer spot outside the main chat dock', () => {
  it.each([
    'components/ChatPane.tsx',
    'pages/chat/SideChat.tsx',
    'pages/chat/crew-window/CrewChatWindow.tsx',
    'pages/members/CrewComposer.tsx',
  ])('%s renders ChatInput without the region', path => {
    const source = readFileSync(join(SRC, path), 'utf8')

    expect(renderers).toContain(path)
    expect(source).not.toMatch(/\bappSpots\b|AppComposerSpots/)
  })

  it('is passed by the dock alone', () => {
    const passing = renderers.filter(path => /\bappSpots=/.test(readFileSync(join(SRC, path), 'utf8')))

    expect(passing).toEqual(['pages/chat/page/ComposerDockView.tsx'])
  })
})
