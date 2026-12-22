/**
 * The Older Sessions read-only preview: what it draws from a transcript, how it
 * reports a failed read, and that a superseded read cannot paint over the row
 * the user moved on to. The sidebar wiring (a row click previews, Resume
 * reopens) is pinned in ChatSidebarCoverage.test.tsx.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render as rtlRender, screen, fireEvent, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { ReactElement } from 'react'

const mocks = vi.hoisted(() => ({ sessionPreview: vi.fn() }))
vi.mock('../api/client', () => ({ api: mocks }))
// The frame reports the profile it would draw under. What each profile allows is
// pinned in WidgetFrame.welcomeProfile.test.tsx.
vi.mock('../components/WidgetFrame', async () => {
  const { useContext } = await import('react')
  const { WidgetFrameProfileContext } = await import('../components/widgetFrameProfile')
  return {
    default: function ProfileProbe({ title }: { title?: string }) {
      return <div data-testid="widget-frame" data-profile={useContext(WidgetFrameProfileContext)}>{title}</div>
    },
  }
})

import HistoryPreviewModal from '../pages/chat-sidebar/HistoryPreviewModal'
import type { SessionPreview } from '../api/client/sessions'
import { consumeChatHandoff, recordError, __resetErrorJournalForTests } from '../utils/errorReport'

function preview(over: Partial<SessionPreview> = {}): SessionPreview {
  return { key: 'k', title: 'T', messages: [], has_more: false, ...over }
}

/** One QueryClient per test, kept across rerenders, with retries off so a
 *  rejected read settles at once. */
function render(ui: ReactElement) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const wrap = (node: ReactElement) => <QueryClientProvider client={qc}>{node}</QueryClientProvider>
  const view = rtlRender(wrap(ui))
  return { ...view, rerender: (next: ReactElement) => view.rerender(wrap(next)) }
}

function apiFailure(status: string, code: string) {
  return Object.assign(new Error(status), { body: JSON.stringify({ error: 'refused', code }) })
}

const target = { key: 'k', title: 'T' }

beforeEach(() => {
  mocks.sessionPreview.mockReset()
  __resetErrorJournalForTests()
})

describe('HistoryPreviewModal', () => {
  it('draws the user and agent turns and leaves tool and system rows out', async () => {
    mocks.sessionPreview.mockResolvedValue(preview({
      messages: [
        { role: 'user', content: 'what changed?' },
        { role: 'tool', content: 'TOOL-ROW' },
        { role: 'system', content: 'SYSTEM-ROW' },
        { role: 'assistant', content: 'the **parser** changed' },
      ],
    }))
    render(<HistoryPreviewModal target={target} onClose={() => {}} onResume={() => {}} />)
    expect(await screen.findByText('what changed?')).toBeTruthy()
    expect(screen.getByText('parser')).toBeTruthy()
    expect(screen.queryByText('TOOL-ROW')).toBeNull()
    expect(screen.queryByText('SYSTEM-ROW')).toBeNull()
    expect(screen.getByText('Read-only preview. This session stays closed until you resume it.')).toBeTruthy()
    expect(screen.queryByText('You')).toBeNull()
    expect(screen.getByText('Agent')).toBeTruthy()
    expect(mocks.sessionPreview).toHaveBeenCalledWith('k', expect.any(AbortSignal))
  })

  it('lets the title, a user turn and an error row take the direction of their own text', async () => {
    mocks.sessionPreview.mockResolvedValue(preview({
      title: 'שלום עולם',
      messages: [
        { role: 'user', content: 'מה השתנה?' },
        { role: 'assistant', content: 'partial reply' },
        { role: 'error', content: 'שגיאה' },
      ],
    }))
    render(<HistoryPreviewModal target={target} onClose={() => {}} onResume={() => {}} />)
    // The user turn renders as the chat draws it: its paragraph takes its own
    // direction, and the bubble around it keeps the plain-text direction style.
    const user = await screen.findByText('מה השתנה?')
    expect(user.getAttribute('dir')).toBe('auto')
    const bubble = user.closest('li')!.firstElementChild as HTMLElement
    expect(bubble.getAttribute('dir')).toBe('auto')
    expect(bubble.style.unicodeBidi).toBe('plaintext')
    expect(bubble.style.textAlign).toBe('start')
    // The error row draws the shared ErrorNotice inside a box that takes the
    // direction of the row's own text.
    const error = screen.getByText('שגיאה').closest('li')!.firstElementChild as HTMLElement
    expect(error.getAttribute('dir')).toBe('auto')
    expect(error.style.unicodeBidi).toBe('plaintext')
    const title = screen.getAllByText('שלום עולם').find(el => el.tagName === 'BDI')
    expect(title?.getAttribute('dir')).toBe('auto')
  })

  it('shows the localized close interruption after the partial assistant reply', async () => {
    mocks.sessionPreview.mockResolvedValue(preview({
      messages: [
        { role: 'user', content: 'start the work' },
        { role: 'assistant', content: 'partial assistant reply' },
        {
          role: 'error',
          content: 'raw close interruption',
          meta: { kind: 'chat_close_interruption', notice: 'turn_interrupted_close' },
        },
      ],
    }))
    render(<HistoryPreviewModal target={target} onClose={() => {}} onResume={() => {}} />)

    expect(await screen.findByText('partial assistant reply')).toBeTruthy()
    const items = within(screen.getByRole('list', { name: 'Transcript' })).getAllByRole('listitem')
    expect(items).toHaveLength(3)
    expect(items[1]).toHaveTextContent('partial assistant reply')
    expect(items[2]).toHaveTextContent('This turn was interrupted when its chat was closed. Review the partial output above, then resume to continue.')
    expect(items[2]).not.toHaveTextContent('Agent')
    expect(screen.queryByText('raw close interruption')).toBeNull()
  })

  it('draws an error row with the copy the chat ErrorCard shows and only the agent hand-off', async () => {
    mocks.sessionPreview.mockResolvedValue(preview({
      messages: [
        { role: 'user', content: 'start the work' },
        { role: 'error', content: 'STORED-WIRE-TEXT', meta: { kind: 'hidden_scratch_cwd_skipped' } },
        { role: 'user', content: 'try again' },
        {
          role: 'error',
          content: 'AMBIGUOUS-SPEC',
          meta: {
            kind: 'agent_spec_ambiguous',
            code: 'agent_spec_ambiguous',
            agent: 'dev',
            claimants: [{ file: '/a/dev.json' }, { file: '/b/dev.json' }],
          },
        },
      ],
    }))
    render(<HistoryPreviewModal target={target} onClose={() => {}} onResume={() => {}} />)

    expect(await screen.findByText('start the work')).toBeTruthy()
    const list = screen.getByRole('list', { name: 'Transcript' })
    const items = within(list).getAllByRole('listitem')
    expect(items).toHaveLength(4)
    expect(items[3]).toHaveTextContent('AMBIGUOUS-SPEC')
    // The chat's ErrorCard draws a pin button for the agent-spec row. The preview
    // draws only each row's hand-off, which writes nothing here.
    const buttons = within(list).getAllByRole('button')
    expect(buttons).toHaveLength(2)
    for (const button of buttons) expect(button).toHaveAccessibleName('Ask the agent')
    expect(items[1]).toHaveTextContent("This chat's folder was a temporary folder from an earlier run and can't be opened anymore. The chat now works in the default folder.")
    expect(screen.queryByText('STORED-WIRE-TEXT')).toBeNull()
  })

  it('hides an error row whose retry the gateway already queued', async () => {
    mocks.sessionPreview.mockResolvedValue(preview({
      messages: [
        { role: 'assistant', content: 'first reply' },
        {
          role: 'error',
          content: 'RETRY-ROW',
          meta: { kind: 'transient_retry', notice: 'connection_lost_retrying' },
        },
        { role: 'error', content: 'RAW-RETRY-ROW', meta: { kind: 'transient_retry' } },
        { role: 'assistant', content: 'second reply' },
      ],
    }))
    render(<HistoryPreviewModal target={target} onClose={() => {}} onResume={() => {}} />)

    expect(await screen.findByText('second reply')).toBeTruthy()
    const items = within(screen.getByRole('list', { name: 'Transcript' })).getAllByRole('listitem')
    expect(items).toHaveLength(2)
    expect(screen.queryByText('RETRY-ROW')).toBeNull()
    expect(screen.queryByText('RAW-RETRY-ROW')).toBeNull()
  })

  it('draws a widget under the welcome profile, which has no way into a composer', async () => {
    mocks.sessionPreview.mockResolvedValue(preview({
      messages: [
        { role: 'user', content: '<mcwidget title="User card"><button data-action="go">Go</button></mcwidget>' },
        { role: 'assistant', content: 'Pick one.\n\n<mcwidget title="Choices"><button data-action="go">Go</button></mcwidget>' },
      ],
    }))
    render(<HistoryPreviewModal target={target} onClose={() => {}} onResume={() => {}} />)
    await screen.findByText('Pick one.')
    const frames = screen.getAllByTestId('widget-frame')
    expect(frames.length).toBeGreaterThan(0)
    for (const frame of frames) expect(frame.getAttribute('data-profile')).toBe('welcome')
  })

  it('draws an image-only user turn as the image, not as attachment syntax', async () => {
    mocks.sessionPreview.mockResolvedValue(preview({
      messages: [
        { role: 'user', content: '![image](/home/user/uploads/shot.png)' },
        { role: 'assistant', content: 'nice shot' },
      ],
    }))
    render(<HistoryPreviewModal target={target} onClose={() => {}} onResume={() => {}} />)
    await screen.findByText('nice shot')
    expect(screen.queryByText(/!\[image\]/)).toBeNull()
    const img = screen.getByRole('list', { name: 'Transcript' }).querySelector('li img')
    expect(img).not.toBeNull()
    expect(img?.getAttribute('src')).toContain('shot.png')
  })

  it('draws an image-only user row whose attachment is stored in metadata', async () => {
    mocks.sessionPreview.mockResolvedValue(preview({
      messages: [{ role: 'user', content: '', meta: { files: ['/home/user/uploads/shot.png'] } }],
    }))
    render(<HistoryPreviewModal target={target} onClose={() => {}} onResume={() => {}} />)

    const list = await screen.findByRole('list', { name: 'Transcript' })
    const img = list.querySelector('img')
    expect(img).not.toBeNull()
    expect(img?.getAttribute('src')).toContain('shot.png')
  })

  it('draws a PDF-only user row whose attachment is stored in metadata', async () => {
    mocks.sessionPreview.mockResolvedValue(preview({
      messages: [{ role: 'user', content: '', meta: { files: ['/home/user/uploads/report.pdf'] } }],
    }))
    render(<HistoryPreviewModal target={target} onClose={() => {}} onResume={() => {}} />)

    const label = await screen.findByText('report.pdf')
    expect(label.closest('[data-sent-attach-card]')).not.toBeNull()
  })

  it('leaves a compaction notice out of the preview', async () => {
    mocks.sessionPreview.mockResolvedValue(preview({
      messages: [
        { role: 'assistant', content: 'Conversation compacted.', meta: { kind: 'compaction' } },
        { role: 'assistant', content: 'kept reply' },
      ],
    }))
    render(<HistoryPreviewModal target={target} onClose={() => {}} onResume={() => {}} />)

    expect(await screen.findByText('kept reply')).toBeTruthy()
    expect(screen.queryByText('Conversation compacted.')).toBeNull()
  })

  it('leaves a workflow completion row out of the preview', async () => {
    const completion = [
      '[Workflow completion event]',
      'Workflow `preview-check` (wf_000001) → **finished**',
      '',
      'Result: complete',
    ].join('\n')
    mocks.sessionPreview.mockResolvedValue(preview({
      messages: [
        { role: 'assistant', content: completion, meta: { kind: 'workflow_result' } },
        { role: 'assistant', content: 'kept reply' },
      ],
    }))
    render(<HistoryPreviewModal target={target} onClose={() => {}} onResume={() => {}} />)

    expect(await screen.findByText('kept reply')).toBeTruthy()
    expect(within(screen.getByRole('list', { name: 'Transcript' })).getAllByRole('listitem')).toHaveLength(1)
  })

  it('leaves a user-role sub-agent completion envelope out of the preview', async () => {
    const completion = [
      '[Subagent completion event]',
      'Agent `53e3e5eb` (kirocrew) completed ✅',
      'Task: inspect the preview',
      '',
      'done',
    ].join('\n')
    mocks.sessionPreview.mockResolvedValue(preview({
      messages: [
        { role: 'user', content: completion },
        { role: 'assistant', content: 'kept reply' },
      ],
    }))
    render(<HistoryPreviewModal target={target} onClose={() => {}} onResume={() => {}} />)

    expect(await screen.findByText('kept reply')).toBeTruthy()
    expect(within(screen.getByRole('list', { name: 'Transcript' })).getAllByRole('listitem')).toHaveLength(1)
  })

  it('draws an assistant reply without its options marker', async () => {
    mocks.sessionPreview.mockResolvedValue(preview({
      messages: [{ role: 'assistant', content: 'Choose one.\n\n[OPTIONS: Yes | No]' }],
    }))
    render(<HistoryPreviewModal target={target} onClose={() => {}} onResume={() => {}} />)

    const item = await screen.findByRole('listitem')
    expect(item).toHaveTextContent('Choose one.')
    expect(item).not.toHaveTextContent('[OPTIONS:')
  })

  it('draws one error for a run of identical error rows', async () => {
    mocks.sessionPreview.mockResolvedValue(preview({
      messages: [
        { role: 'error', content: 'first raw error', meta: { notice: 'tools_not_ready', notice_args: {} } },
        { role: 'error', content: 'second raw error', meta: { notice: 'tools_not_ready', notice_args: {} } },
      ],
    }))
    render(<HistoryPreviewModal target={target} onClose={() => {}} onResume={() => {}} />)

    const list = await screen.findByRole('list', { name: 'Transcript' })
    expect(within(list).getAllByRole('listitem')).toHaveLength(1)
  })

  it('draws a superseded steer and its successor once', async () => {
    mocks.sessionPreview.mockResolvedValue(preview({
      messages: [
        {
          role: 'user',
          content: 'queued correction',
          meta: { mid: 'm-old', steer: true, steerState: 'superseded', supersededBy: 'm-new' },
        },
        { role: 'user', content: 'queued correction', meta: { mid: 'm-new' } },
      ],
    }))
    render(<HistoryPreviewModal target={target} onClose={() => {}} onResume={() => {}} />)

    expect(await screen.findAllByText('queued correction')).toHaveLength(1)
  })

  it('puts the transcript list inside its labelled scroll region', async () => {
    mocks.sessionPreview.mockResolvedValue(preview({
      messages: [{ role: 'assistant', content: 'scrollable reply' }],
    }))
    render(<HistoryPreviewModal target={target} onClose={() => {}} onResume={() => {}} />)
    expect(await screen.findByText('scrollable reply')).toBeTruthy()
    const region = screen.getByRole('region', { name: 'Transcript' })
    expect(within(region).getByRole('list', { name: 'Transcript' })).toBeTruthy()
  })

  it('leaves out the zero-width placeholder an alternation echo row carries', async () => {
    // `_prepare_messages` writes '\u200b' as such a row's content; `trim()` keeps it.
    mocks.sessionPreview.mockResolvedValue(preview({
      messages: [
        { role: 'user', content: 'asked once' },
        { role: 'assistant', content: '\u200b' },
        { role: 'assistant', content: ' \u200b\n' },
        { role: 'assistant', content: 'answered' },
      ],
    }))
    render(<HistoryPreviewModal target={target} onClose={() => {}} onResume={() => {}} />)
    expect(await screen.findByText('answered')).toBeTruthy()
    const list = screen.getByRole('list', { name: 'Transcript' })
    expect(list.querySelectorAll('li')).toHaveLength(2)
    expect(list.textContent).not.toContain('\u200b')
  })

  it('draws the empty state when only placeholder rows are left', async () => {
    mocks.sessionPreview.mockResolvedValue(preview({ messages: [{ role: 'assistant', content: '\u200b' }] }))
    render(<HistoryPreviewModal target={target} onClose={() => {}} onResume={() => {}} />)
    expect(await screen.findByText('No chat messages to preview. Resume the session to see all of its activity.')).toBeTruthy()
    expect(screen.queryByRole('list', { name: 'Transcript' })).toBeNull()
  })

  it('shows a transcript skeleton and a status line while it loads', async () => {
    mocks.sessionPreview.mockImplementation(() => new Promise(() => {}))
    render(<HistoryPreviewModal target={target} onClose={() => {}} onResume={() => {}} />)
    expect(await screen.findByRole('status')).toHaveTextContent('Loading transcript…')
    expect(document.querySelector('[aria-busy="true"]')).not.toBeNull()
  })

  it('says when a long transcript is cut to its newest rows', async () => {
    mocks.sessionPreview.mockResolvedValue(preview({
      has_more: true, messages: [{ role: 'assistant', content: 'tail' }],
    }))
    render(<HistoryPreviewModal target={target} onClose={() => {}} onResume={() => {}} />)
    expect(await screen.findByText('Showing the most recent part of this conversation. Resume the session to read all of it.')).toBeTruthy()
  })

  it('draws no partial line for a whole transcript', async () => {
    mocks.sessionPreview.mockResolvedValue(preview({ messages: [{ role: 'assistant', content: 'all of it' }] }))
    render(<HistoryPreviewModal target={target} onClose={() => {}} onResume={() => {}} />)
    expect(await screen.findByText('all of it')).toBeTruthy()
    expect(screen.queryByTestId('history-preview-partial')).toBeNull()
  })

  it('says so when there is no chat row to show', async () => {
    mocks.sessionPreview.mockResolvedValue(preview({ messages: [{ role: 'tool', content: 'only a tool row' }] }))
    render(<HistoryPreviewModal target={target} onClose={() => {}} onResume={() => {}} />)
    expect(await screen.findByText('No chat messages to preview. Resume the session to see all of its activity.')).toBeTruthy()
  })

  it('reports a failed read through the shared error notice, with Try again', async () => {
    mocks.sessionPreview.mockRejectedValue(new Error('HTTP 500 boom'))
    render(<HistoryPreviewModal target={target} onClose={() => {}} onResume={() => {}} />)
    const alert = await screen.findByRole('alert')
    expect(alert).toHaveTextContent("Couldn't load this transcript.")
    expect(alert).toHaveTextContent('HTTP 500 boom')
    // Nothing was shown, so reopening is not the emphasized way out, and it
    // stays available.
    const resume = screen.getByRole('button', { name: 'Resume session' }) as HTMLButtonElement
    expect(resume.disabled).toBe(false)
    expect(resume.className).not.toContain('bg-accent')
    mocks.sessionPreview.mockResolvedValue(preview({ messages: [{ role: 'assistant', content: 'second try' }] }))
    fireEvent.click(screen.getByRole('button', { name: 'Try again' }))
    expect(await screen.findByText('second try')).toBeTruthy()
    expect(mocks.sessionPreview).toHaveBeenCalledTimes(2)
  })

  it.each([
    ['HTTP 503', 'transcript_changed', 'The session changed while it was being read.'],
    ['HTTP 404', 'session_not_found', 'This session no longer exists.'],
    ['HTTP 503', 'history_corpus_unreadable', "This conversation can't be read right now."],
    ['HTTP 400', 'no_conversation_log', "This conversation can't be read right now."],
  ])('names %s %s in plain words', async (status, code, wording) => {
    mocks.sessionPreview.mockRejectedValue(apiFailure(status, code))
    render(<HistoryPreviewModal target={target} onClose={() => {}} onResume={() => {}} />)
    const alert = await screen.findByRole('alert')
    expect(alert).toHaveTextContent(wording)
    expect(alert).not.toHaveTextContent(status)
  })

  it('disables Resume when the preview session no longer exists', async () => {
    mocks.sessionPreview.mockRejectedValue(apiFailure('HTTP 404', 'session_not_found'))
    render(<HistoryPreviewModal target={target} onClose={() => {}} onResume={() => {}} />)

    expect(await screen.findByText('This session no longer exists.')).toBeTruthy()
    expect((screen.getByRole('button', { name: 'Resume session' }) as HTMLButtonElement).disabled).toBe(true)
  })

  it('keeps Resume enabled for transcript_changed but not for a missing session', async () => {
    mocks.sessionPreview
      .mockRejectedValueOnce(apiFailure('HTTP 503', 'transcript_changed'))
      .mockRejectedValueOnce(apiFailure('HTTP 404', 'session_not_found'))
    const { rerender } = render(
      <HistoryPreviewModal target={{ key: 'changed', title: 'Changed' }} onClose={() => {}} onResume={() => {}} />,
    )

    expect(await screen.findByText('The session changed while it was being read.')).toBeTruthy()
    expect((screen.getByRole('button', { name: 'Resume session' }) as HTMLButtonElement).disabled).toBe(false)

    rerender(<HistoryPreviewModal target={{ key: 'missing', title: 'Missing' }} onClose={() => {}} onResume={() => {}} />)
    expect(await screen.findByText('This session no longer exists.')).toBeTruthy()
    expect((screen.getByRole('button', { name: 'Resume session' }) as HTMLButtonElement).disabled).toBe(true)
  })

  it('keeps the structured report when a known failure gets plain wording', async () => {
    recordError({
      source: 'api',
      message: 'HTTP 503',
      status: 503,
      code: 'transcript_changed',
      endpoint: '/api/sessions/k/preview',
    })
    mocks.sessionPreview.mockRejectedValue(apiFailure('HTTP 503', 'transcript_changed'))
    render(<HistoryPreviewModal target={target} onClose={() => {}} onResume={() => {}} />)

    const alert = await screen.findByRole('alert')
    expect(alert).toHaveTextContent('The session changed while it was being read.')
    fireEvent.click(screen.getByRole('button', { name: 'Ask the agent' }))
    const prompt = consumeChatHandoff()
    expect(prompt).toContain('/api/sessions/k/preview')
    expect(prompt).toContain('503')
    expect(prompt).toContain('transcript_changed')
  })

  it('hands the target to onResume and disables Resume while offline', async () => {
    mocks.sessionPreview.mockResolvedValue(preview())
    const onResume = vi.fn()
    const { rerender } = render(
      <HistoryPreviewModal target={target} onClose={() => {}} onResume={onResume} resumeDisabled />,
    )
    const button = await screen.findByRole('button', { name: 'Resume session' })
    expect((button as HTMLButtonElement).disabled).toBe(true)
    rerender(<HistoryPreviewModal target={target} onClose={() => {}} onResume={onResume} />)
    expect(screen.getByRole('button', { name: 'Resume session' }).className).toContain('bg-accent')
    fireEvent.click(screen.getByRole('button', { name: 'Resume session' }))
    expect(onResume).toHaveBeenCalledWith(target)
  })

  it('reads again when the same row is reopened', async () => {
    // The app's client sets `staleTime: Infinity`, so a cached entry would be
    // served forever; `gcTime: 0` drops it on close and the reopen reads again.
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })
    const wrap = (node: ReactElement | null) => <QueryClientProvider client={qc}>{node}</QueryClientProvider>
    mocks.sessionPreview
      .mockResolvedValueOnce(preview({ messages: [{ role: 'assistant', content: 'first open' }] }))
      .mockResolvedValueOnce(preview({ messages: [{ role: 'assistant', content: 'grown transcript' }] }))
    const modal = <HistoryPreviewModal target={target} onClose={() => {}} onResume={() => {}} />
    const view = rtlRender(wrap(modal))
    expect(await screen.findByText('first open')).toBeTruthy()
    view.rerender(wrap(null))
    // The close drops the entry on a macrotask, as a real close-then-reopen does.
    await waitFor(() => expect(qc.getQueryCache().find({ queryKey: ['session-preview', 'k'] })).toBeUndefined())
    view.rerender(wrap(modal))
    expect(await screen.findByText('grown transcript')).toBeTruthy()
    expect(mocks.sessionPreview).toHaveBeenCalledTimes(2)
  })

  it('names the dialog by the redacted preview title once the read lands', async () => {
    // The row title is the unredacted one the session list serves; the preview
    // route redacts for display, so the loaded title is what must show.
    mocks.sessionPreview.mockResolvedValue(preview({ title: 'token [redacted]' }))
    render(<HistoryPreviewModal target={{ key: 'k', title: 'token sk-live-123' }} onClose={() => {}} onResume={() => {}} />)
    expect(await screen.findByText('token [redacted]')).toBeTruthy()
    expect(screen.queryByText('token sk-live-123')).toBeNull()
    expect(screen.getByRole('dialog', { name: 'Preview of token [redacted]' })).toBeTruthy()
  })

  it('uses the generic transcript label while the read is in flight', async () => {
    mocks.sessionPreview.mockImplementation(() => new Promise(() => {}))
    render(<HistoryPreviewModal target={{ key: 'k', title: 'token sk-live-123' }} onClose={() => {}} onResume={() => {}} />)
    expect(await screen.findByRole('dialog', { name: 'Preview of Transcript' })).toBeTruthy()
    expect(screen.queryByText('token sk-live-123')).toBeNull()
  })

  it('ignores a superseded read that answers late', async () => {
    let resolveFirst: (p: SessionPreview) => void = () => {}
    mocks.sessionPreview
      .mockImplementationOnce(() => new Promise<SessionPreview>(r => { resolveFirst = r }))
      .mockResolvedValueOnce(preview({ key: 'b', messages: [{ role: 'assistant', content: 'second row' }] }))
    const { rerender } = render(<HistoryPreviewModal target={{ key: 'a', title: 'A' }} onClose={() => {}} onResume={() => {}} />)
    rerender(<HistoryPreviewModal target={{ key: 'b', title: 'B' }} onClose={() => {}} onResume={() => {}} />)
    expect(await screen.findByText('second row')).toBeTruthy()
    resolveFirst(preview({ key: 'a', messages: [{ role: 'assistant', content: 'first row' }] }))
    await waitFor(() => expect(mocks.sessionPreview).toHaveBeenCalledTimes(2))
    await new Promise(r => setTimeout(r, 0))
    expect(screen.queryByText('first row')).toBeNull()
    expect(screen.getByText('second row')).toBeTruthy()
  })
})
