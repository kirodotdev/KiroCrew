import { describe, it, expect, afterEach } from 'vitest'
import { render, screen } from '@testing-library/react'
import React from 'react'
import { i18next } from '../i18n/all'
import zh from '../i18n/locales/zh-CN.json'
import type { Card } from '../api/cards'
import { OwnerActionNoticeBody } from './kindBodies'

function card(facts: Record<string, unknown>, kind = 'host.attach'): Card {
  return { id: 'cc_1', kind: 'owner.action', params: { kind, facts }, changes: [] } as unknown as Card
}

describe('OwnerActionNoticeBody', () => {
  afterEach(async () => { await i18next.changeLanguage('en') })

  it('renders the attach sentence by its id in the dashboard language', async () => {
    await i18next.changeLanguage('zh-CN')
    render(<OwnerActionNoticeBody card={card({ notice_id: 'attach_key_notice', user: 'builder' })} disabled={false} />)
    const want = zh.components.changeCards.owner_action_notice.attach_key_notice.replace('{{user}}', 'builder')
    expect(screen.getByTestId('owner-action-notice').textContent).toBe(want)
  })

  it('renders the plain sentence in English by default', () => {
    render(<OwnerActionNoticeBody card={card({ notice_id: 'attach_notice', user: 'builder' })} disabled={false} />)
    expect(screen.getByTestId('owner-action-notice').textContent).toBe(
      "A pod there runs as builder and can read and change that user's files.",
    )
  })

  it('says what a pod is and whose account it uses beside the sentence', () => {
    render(<OwnerActionNoticeBody card={card({ notice_id: 'attach_notice', user: 'builder' })} disabled={false} />)
    expect(screen.getByTestId('owner-action-pod-hint').textContent).toBe(
      "A pod is a copy of Kiro Crew that does this app's work. builder is the account it uses on that machine."
        + ' To take this back later, ask the app to detach this machine.',
    )
  })

  it('says what each pod keeps when a card hands over the pods\' key', () => {
    const { container } = render(
      <>
        <OwnerActionNoticeBody card={card({ mode: 'api_key' }, 'pod_sign_in.set_mode')} disabled={false} />
        <OwnerActionNoticeBody card={card({ has_key: false }, 'pod_sign_in.set_key')} disabled={false} />
        <OwnerActionNoticeBody card={card({ mode: 'host' }, 'pod_sign_in.set_mode')} disabled={false} />
      </>,
    )
    const hint = "Each new pod keeps a copy of this key on its machine and signs in to Kiro with it. A pod is a copy of Kiro Crew that does an app's work."
      + ' To take this back later, ask the app to remove the saved pod key: it is then deleted from every attached machine, and a pod already running keeps signing in with it until it restarts.'
    expect(screen.getAllByTestId('owner-action-pod-hint').map(el => el.textContent)).toEqual([hint, hint])
    expect(container.textContent).not.toContain('{{')
  })

  it('shows only what an unanswered card does for an id it does not know or no user', () => {
    const { container } = render(
      <>
        <OwnerActionNoticeBody card={card({ notice_id: 'other', user: 'builder' })} disabled={false} />
        <OwnerActionNoticeBody card={card({ notice_id: 'attach_notice' })} disabled={false} />
      </>,
    )
    const unanswered = 'If nobody answers in time, the card expires and nothing changes.'
    expect(container.textContent).toBe(unanswered + unanswered)
    expect(screen.queryByTestId('owner-action-notice')).toBeNull()
  })
})
