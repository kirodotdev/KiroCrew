/**
 * A code block read as a record (`ReadOnlyCodeCtx`, which a read-only
 * ChatPane transcript provides) keeps Copy and offers no Run in terminal, even
 * where the terminal is on. Without the context the same shell fence runs.
 */
import { describe, it, expect } from 'vitest'
import { render, screen } from '@testing-library/react'
import MarkdownRenderer from './MarkdownRenderer'
import { ReadOnlyCodeCtx } from './markdown/contexts'
import { setTerminalEnabledFlag } from '../utils/terminalRegistry'
import { i18nT } from '../i18n/t'

const FENCE = '```bash\nls -la\n```'

describe('a read-only code block', () => {
  it('shows Copy and no Run in terminal', async () => {
    setTerminalEnabledFlag(true)
    render(<ReadOnlyCodeCtx.Provider value><MarkdownRenderer content={FENCE} /></ReadOnlyCodeCtx.Provider>)
    expect(await screen.findByRole('button', { name: i18nT('components.codeBlock.copy') })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: i18nT('components.runInTerminalBtn.run_in_terminal') })).toBeNull()
  })

  it('without the context, the same fence offers Run in terminal', async () => {
    setTerminalEnabledFlag(true)
    render(<MarkdownRenderer content={FENCE} />)
    expect(await screen.findByRole('button', { name: i18nT('components.runInTerminalBtn.run_in_terminal') })).toBeInTheDocument()
  })
})
