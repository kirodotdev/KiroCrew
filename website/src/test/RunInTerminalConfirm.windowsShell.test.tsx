// A block written for bash is typed as it is into a Windows gateway's terminal,
// which is PowerShell or cmd, so the dialog says so before the person runs it.

import { describe, it, expect } from 'vitest'
import { render, screen } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

import RunInTerminalConfirm from '../components/RunInTerminalConfirm'
import { i18nT } from '../i18n/t'

function open(platform: string, lang?: string) {
  const qc = new QueryClient()
  qc.setQueryData(['kiro-prerequisite'], { platform })
  render(
    <QueryClientProvider client={qc}>
      <RunInTerminalConfirm open command="export A=1" lang={lang} onConfirm={() => {}} onCancel={() => {}} />
    </QueryClientProvider>,
  )
}

const note = () => screen.queryByTestId('run-in-terminal-shell-note')

describe('Run in terminal on a Windows gateway', () => {
  it('names the shell the block is written for', () => {
    open('Windows', 'bash')
    expect(note()).toHaveTextContent(i18nT('components.runInTerminalConfirm.written_for_shell', { shell: 'bash' }))
  })

  it.each([['Windows', 'shell'], ['Windows', undefined], ['macOS', 'bash'], ['Linux', 'bash']])(
    'says nothing on %s for a %s block', (platform, lang) => {
      open(platform, lang)
      expect(note()).toBeNull()
    },
  )
})
