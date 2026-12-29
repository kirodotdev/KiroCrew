import { describe, it, expect, afterEach } from 'vitest'
import { render, screen, cleanup, fireEvent } from '@testing-library/react'
import { MemoryRouter, useLocation } from 'react-router-dom'

import type { ChatMessage } from '../types'
import BackendGuardNotice from '../pages/chat/BackendGuardNotice'
import { backendGuardNoticeCopy } from '../pages/chat/backendGuardNoticeMatch'
import { defaultMessageRenderers, mergeRenderers, resolveRenderer } from '../app-sdk/messageRenderers'
import { createTranscriptRenderers } from '../pages/chat/transcriptRenderers'
import { settingsPath } from '../components/settingsPath'
import { AGENT_HARNESS_SETTINGS_TAB } from '../pages/developer/kiroSignInLink'
import '../i18n/all'

/**
 * The notice that an agent's own guards do not run on its harness
 * (`subagent_backend_guards.say_once`): matched on its tags, drawn from the
 * meta's copy with a link to Settings > Agent Harness, and from the row's own
 * text where there is no link.
 */

const row = (over: Partial<ChatMessage> = {}): ChatMessage =>
  ({
    role: 'notice',
    content: 'row text',
    cls: 'msg msg-info',
    meta: { kind: 'backend_guards', place: 'agent_harness', copy: 'linked copy' },
    ...over,
  }) as ChatMessage

const plain = (meta?: unknown) => row({ meta } as Partial<ChatMessage>)

function Where() {
  const loc = useLocation()
  return <span data-testid="where">{loc.pathname + loc.search}</span>
}

afterEach(cleanup)

describe('backend guard notice', () => {
  it('is matched on its tags only', () => {
    expect(backendGuardNoticeCopy(row())).toBe('linked copy')
    expect(backendGuardNoticeCopy(plain(undefined))).toBeNull()
    expect(backendGuardNoticeCopy(plain({ kind: 'backend_guards' }))).toBeNull()
    expect(backendGuardNoticeCopy(plain({ kind: 'backend_guards', place: 'elsewhere', copy: 'x' }))).toBeNull()
    expect(backendGuardNoticeCopy(plain({ kind: 'backend_guards', place: 'agent_harness', copy: 3 }))).toBeNull()
    expect(backendGuardNoticeCopy(row({ role: 'error' }))).toBeNull()
  })

  it.each([
    ['main transcript registry', mergeRenderers(createTranscriptRenderers({ slot: 's1' }))],
    ['app-sdk default registry', defaultMessageRenderers],
  ])('%s draws it with its own renderer, and a row without the tags as a plain notice', (_name, registry) => {
    expect(resolveRenderer(row(), registry)?.id).toBe('backend_guards')
    expect(resolveRenderer(plain(undefined), registry)?.id).toBe('notice')
  })

  it('draws the copy and a link that opens Settings on the Agent Harness tab', () => {
    render(
      <MemoryRouter initialEntries={['/chat/one']}>
        <BackendGuardNotice message={row()} />
        <Where />
      </MemoryRouter>,
    )
    expect(screen.getByTestId('notice-card-text').textContent).toContain('linked copy')
    expect(screen.getByTestId('notice-card-text').textContent).not.toContain('row text')
    fireEvent.click(screen.getByTestId('backend-guard-open-harness'))
    expect(screen.getByTestId('where').textContent).toBe(settingsPath({ tab: AGENT_HARNESS_SETTINGS_TAB }))
  })

  it('draws the row text and no link when the row carries no place', () => {
    render(
      <MemoryRouter>
        <BackendGuardNotice message={plain({ kind: 'backend_guards' })} />
      </MemoryRouter>,
    )
    expect(screen.getByTestId('notice-card-text').textContent).toContain('row text')
    expect(screen.queryByTestId('backend-guard-open-harness')).toBeNull()
  })

  it('draws the row text and no link where there is no router', () => {
    render(<BackendGuardNotice message={row()} />)
    expect(screen.getByTestId('notice-card-text').textContent).toContain('row text')
    expect(screen.queryByTestId('backend-guard-open-harness')).toBeNull()
  })
})
