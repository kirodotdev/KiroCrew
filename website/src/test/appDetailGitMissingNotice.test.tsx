/**
 * The git-missing install notice's guards; the page test covers the link and Retry.
 */
import { describe, it, expect } from 'vitest'
import { render, screen } from '@testing-library/react'
import GitMissingNotice from '../components/appstore/GitMissingNotice'

const renderNotice = (downloadUrl: string, busy: boolean) => render(
  <GitMissingNotice name="Crew Manager" downloadUrl={downloadUrl} report={undefined}
    busy={busy} onRetry={() => {}} onDismiss={() => {}} />,
)

describe('the git-missing install notice', () => {
  it('disables Retry while an action runs', () => {
    renderNotice('https://git-scm.com/downloads/win', true)
    expect(screen.getByRole('button', { name: 'Retry' })).toBeDisabled()
  })

  it('drops a link that is not http(s), and keeps Retry', () => {
    renderNotice('javascript:alert(1)', false)
    expect(screen.queryByRole('link', { name: 'Download git' })).toBeNull()
    expect(screen.getByRole('button', { name: 'Retry' })).toBeEnabled()
  })
})
