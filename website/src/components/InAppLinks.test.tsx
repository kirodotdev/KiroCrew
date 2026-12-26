import { describe, it, expect } from 'vitest'
import { render, screen } from '@testing-library/react'

import {
  CONFIG_UNREADABLE_URL,
  configUnreadableMessage,
  FILE_PENDING_REVIEW_URL,
  filePendingReviewMessage,
} from '../api/apiError'
import { InAppLinksProvider } from './InAppLinks'
import { withOriginLink } from './withOriginLink'

describe('in-app recovery links', () => {
  it('inside the app, a config.json refusal keeps its new-tab link to the note', () => {
    render(<InAppLinksProvider><p>{withOriginLink(configUnreadableMessage())}</p></InAppLinksProvider>)
    const link = screen.getByRole('link', { name: 'Open the note in Notifications' })
    expect(link).toHaveAttribute('href', CONFIG_UNREADABLE_URL)
    expect(link).toHaveAttribute('target', '_blank')
  })

  it('inside the app, a pending change keeps its link to the review', () => {
    render(<InAppLinksProvider><p>{withOriginLink(filePendingReviewMessage())}</p></InAppLinksProvider>)
    expect(screen.getByRole('link', { name: 'Review the change' })).toHaveAttribute('href', FILE_PENDING_REVIEW_URL)
  })

  it('by default (a screen drawn before the app) there is no link, only the sentence', () => {
    const { container } = render(<p>{withOriginLink(configUnreadableMessage())}</p>)
    expect(container.querySelector('a')).toBeNull()
    expect(container).toHaveTextContent("Failed to save. config.json can't be read.")
  })
})
