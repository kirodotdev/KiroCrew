/**
 * Approval views draw a tool input's hidden characters (bidi controls,
 * zero-width and other format or control characters) as their code point,
 * `[U+202E]`, so the text on screen reads in the order the tool gets it. What
 * is approved or granted keeps the original characters, and plain text, a
 * newline, a tab or the edit card's CRLF line end draws as before.
 *
 * Every hidden character here is built with `String.fromCodePoint`, so this
 * file holds none itself.
 */
import { describe, it, expect, vi, onTestFinished } from 'vitest'

vi.mock("@radix-ui/react-dropdown-menu", async () => await import("./__mocks__/@radix-ui/react-dropdown-menu"))

import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { showInvisible } from '../utils/invisibleText'
import { ApprovalInputText } from '../components/ApprovalInputText'
import { ToolInputText } from '../components/ToolInputText'
import { ToolDetails } from '../pages/chat/ToolDetails'
import TrustDropdown from '../components/TrustDropdown'
import ApprovalCard from '../components/ApprovalCard'
import { approvalTitle } from '../pages/chat/command-center/model'
import { approvalNotificationBody } from '../lib/approvalNotificationBody'
import { SpawnApprovalCard } from '../components/chat-input/SpawnApprovalCard'
import { ApprovalSubagentTask, AskedBySubagent } from '../components/chat-input/ApprovalSubagent'
import { ToolCallPill } from '../app-sdk/messageRenderers'
import ToolCallLine from '../pages/chat/ToolCallLine'
import CollapsibleToolGroup from '../pages/chat/CollapsibleToolGroup'
import NeedsMeHoverLayer, { FINE_POINTER_QUERY } from '../pages/chat-sidebar/NeedsMeHoverCard'
import ActivityViewer from '../pages/chat/ActivityViewer'
import { MessageBubble } from '../pages/ChannelPage'
import { api } from '../api/client'
import { sseSlots } from '../store/dashboardSlice'
import { renderWithProviders, createTestStore } from './helpers'
import type { RootState } from '../store'
import type { ChatMessage, ChatSlot, SubagentActivity } from '../types'
import '../i18n/all'

if (typeof globalThis.ResizeObserver === 'undefined') {
  globalThis.ResizeObserver = class {
    observe() {}
    unobserve() {}
    disconnect() {}
  } as unknown as typeof ResizeObserver
}

const RLO = String.fromCodePoint(0x202e)
const LRI = String.fromCodePoint(0x2066)
const PDI = String.fromCodePoint(0x2069)
const ZWSP = String.fromCodePoint(0x200b)
const ZWJ = String.fromCodePoint(0x200d)
const TAG_A = String.fromCodePoint(0xe0061)
/** A JSON string escape (`\u202e`), the shape the gateway sends non-ASCII in. */
const jsonEscape = (cp: number) => '\\u' + cp.toString(16).padStart(4, '0')

/** The hidden characters a text still holds live: every control (other than
 *  newline, tab and carriage return), format and separator character. */
const live = (text: string | null | undefined) =>
  Array.from(text ?? '').filter(ch => /[\p{Cf}\p{Zl}\p{Zp}]/u.test(ch) || (/\p{Cc}/u.test(ch) && !'\n\t\r'.includes(ch)))

const detailsProps = {
  purpose: '', pillLabel: 'Edit app.py', toolName: '', output: '', auto: false, ts: 0, hasEntry: true,
  fmtTime: () => '', barColor: 'transparent', layoutId: 'hidden-chars',
}

describe('showInvisible', () => {
  it('draws bidi, zero-width, astral format, control and separator characters as their code', () => {
    expect(showInvisible(`a${RLO}b${LRI}c${PDI}d${ZWSP}e`)).toBe('a[U+202E]b[U+2066]c[U+2069]d[U+200B]e')
    expect(showInvisible(`flag${TAG_A}`)).toBe('flag[U+E0061]')
    expect(showInvisible(`bell${String.fromCodePoint(7)} nel${String.fromCodePoint(0x85)} ls${String.fromCodePoint(0x2028)}`))
      .toBe('bell[U+0007] nel[U+0085] ls[U+2028]')
  })

  it('keeps newline, tab and every visible character as they are', () => {
    const plain = 'line one\n\tline two\nשלום مرحبا ক্ষ 😀 [U+202E]'
    expect(showInvisible(plain)).toBe(plain)
  })

  it('draws every carriage return as its code, and for a diff keeps one that ends a line or the text', () => {
    expect(showInvisible('a\r\nb\r')).toBe('a[U+000D]\nb[U+000D]')
    expect(showInvisible('true\r# x')).toBe('true[U+000D]# x')
    expect(showInvisible('a\r\nb\r', true)).toBe('a\r\nb\r')
    expect(showInvisible('true\r# x', true)).toBe('true[U+000D]# x')
  })

  it('also draws a joiner inside an emoji sequence as its code', () => {
    // The declared cost: an approval view shows the joiner instead of joining.
    expect(showInvisible(`👩${ZWJ}💻`)).toBe('👩[U+200D]💻')
  })
})

describe('approval views', () => {
  it('ApprovalInputText draws the plain input and each diff line with no live hidden character', () => {
    const { container: plain } = render(<pre><ApprovalInputText text={`if role == "admin${RLO}":`} /></pre>)
    expect(plain.textContent).toBe('if role == "admin[U+202E]":')

    const diff = `--- a/app.py\n+++ b/app.py\n@@ -1 +1 @@\n-ok = False\n+ok = user == ${LRI}"admin"${PDI}`
    const { container } = render(<pre><ApprovalInputText text={diff} /></pre>)
    expect(live(container.textContent)).toEqual([])
    expect(container.textContent).toContain('+ok = user == [U+2066]"admin"[U+2069]')
    expect(Array.from(container.querySelectorAll('[data-diff-line]')).map(el => el.getAttribute('data-diff-line')))
      .toEqual(['old-header', 'new-header', 'hunk', 'del', 'add'])

    // Only the text says it is a diff, so its line-end carriage returns are drawn too.
    const crlfDiff = ['--- a/app.py', '+++ b/app.py', '@@ -1 +1 @@', '-ok = False', '+ok = True'].join('\r\n')
    const { container: crlf } = render(<pre><ApprovalInputText text={crlfDiff} /></pre>)
    expect(crlf.textContent).toBe('--- a/app.py[U+000D]\n+++ b/app.py[U+000D]\n@@ -1 +1 @@[U+000D]\n-ok = False[U+000D]\n+ok = True')
  })

  it('a pending call\'s Formatted view draws a JSON-escaped hidden character as its code', () => {
    // The gateway writes non-ASCII as JSON escapes; the Formatted table decodes them.
    const input = `{"path":"app.py","new${jsonEscape(0x200b)}Text":"ok = user == ${jsonEscape(0x2066)}admin${jsonEscape(0x2069)}"}`
    const { container } = render(<ToolDetails {...detailsProps} input={input} pending />)
    expect(live(container.textContent)).toEqual([])
    expect(container.textContent).toContain('ok = user == [U+2066]admin[U+2069]')
    expect(container.textContent).toContain('new[U+200B]Text')
  })

  it('a pending call\'s Raw view, title and purpose draw hidden characters as their code', () => {
    const input = `{"command":"echo hi #${RLO} x"}`
    const { container } = render(
      <ToolDetails {...detailsProps} input={input} pending purpose={`Say hi${ZWSP}`} toolName={`Running: echo hi #${RLO} x`} />,
    )
    fireEvent.click(screen.getByRole('radio', { name: /Raw/ }))
    expect(live(container.textContent)).toEqual([])
    expect(container.textContent).toContain('echo hi #[U+202E] x')
    expect(container.textContent).toContain('Say hi[U+200B]')
    expect(container.querySelector('span[title^="Running"]')?.getAttribute('title')).toBe('Running: echo hi #[U+202E] x')
  })

  it('a settled call\'s input is drawn as stored', () => {
    const { container } = render(<ToolDetails {...detailsProps} input={`{"newText":"a${RLO}b"}`} pending={false} />)
    expect(container.textContent).toContain(`a${RLO}b`)
  })

  it('the Trust menu shows the command with its code, and grants the original bytes', () => {
    const command = `echo hi #${RLO} x`
    const onAction = vi.fn()
    render(<TrustDropdown fullCommand={command} baseCommand="echo" isShell onAction={onAction} />)
    fireEvent.click(screen.getByText('Trust'))
    const row = screen.getAllByRole('menuitem').find(item => item.textContent?.includes('echo hi #[U+202E] x'))!
    expect(row).toBeTruthy()
    expect(live(row.textContent)).toEqual([])
    expect(row.querySelector('[title]')?.getAttribute('title')).toBe('echo hi #[U+202E] x')
    fireEvent.click(row)
    expect(onAction).toHaveBeenCalledWith('trust_command', command)
  })

  it('the card\'s timed Trust menu draws the call, command, family and tool with codes, and grants the original bytes', () => {
    const command = `echo hi #${RLO} x`
    const onAction = vi.fn()
    render(
      <TrustDropdown timedGrants fullCommand={command} baseCommand={`ec${ZWSP}ho`} isShell alwaysAllowTool={`mcp__s__t${RLO}`}
        pendingCall={{ command, input: `{"cwd":"a${RLO}"}`, tool: { kind: '', name: '' } }} onAction={onAction} />,
    )
    fireEvent.click(screen.getByText('Trust'))
    expect(live(screen.getByTestId('trust-menu').textContent)).toEqual([])
    for (const id of ['trust-pending-call', 'trust-command-full', 'trust-base-scope', 'trust-always-ref']) {
      expect(screen.getByTestId(id).textContent).toMatch(/\[U\+(202E|200B)\]/)
    }
    fireEvent.click(screen.getAllByRole('menuitem').find(item => item.contains(screen.getByTestId('trust-command-full')))!)
    expect(onAction).toHaveBeenCalledWith('trust_command', command)
  })

  it('a carriage return JSON wrote as an escape is drawn as its code in the channel preview and a nested value', () => {
    // A backslash and an `r` in the JSON text: the Formatted view decodes it to a carriage return.
    const cmd = 'rm -rf /tmp/x\\r# ~'
    const { container: preview } = render(<ApprovalCard title="Running: rm" toolInput={`{"command":"${cmd}"}`} showButtons onApprove={() => {}} />)
    expect(preview.textContent).not.toContain('\r')
    expect(preview.textContent).toContain('x[U+000D]# ~')
    const { container: nested } = render(<ToolDetails {...detailsProps} input={`{"commands":["${cmd}"]}`} pending />)
    expect(nested.textContent).not.toContain('\r')
    expect(nested.textContent).toContain('x[U+000D]# ~')
  })

  it('a carriage return before a newline in a waiting shell command is drawn as its code', () => {
    // bash runs `cd $'build\r'`, which fails, then `rm -rf *` in the directory it started in.
    const cmd = 'cd build\\r\\nrm -rf *'
    const { container } = render(<ApprovalCard title="Running: cd" toolInput={`{"command":"${cmd}"}`} showButtons onApprove={() => {}} />)
    expect(container.textContent).not.toContain('\r')
    expect(container.textContent).toContain('cd build[U+000D]\nrm -rf *')
  })

  it('a waiting shell command that only looks like a diff draws its line-end carriage return as its code', () => {
    // The `@@ x` line makes the text diff-shaped; bash still runs `cd $'build\r'`, then `rm -rf *`.
    const cmd = 'cd build\r\nrm -rf *\n@@ x'
    const { container: inline } = render(<pre><ToolInputText text={cmd} escapeHidden /></pre>)
    expect(inline.textContent).not.toContain('\r')
    expect(inline.textContent).toContain('cd build[U+000D]\nrm -rf *')
    const { container: card } = render(<pre><ApprovalInputText text={cmd} /></pre>)
    expect(card.textContent).not.toContain('\r')
    expect(card.textContent).toBe('cd build[U+000D]\nrm -rf *\n@@ x')
  })

  it('the channel approval card draws its title and input preview with codes', () => {
    const { container, unmount } = render(<ApprovalCard title={`Running: echo hi #${RLO} x`} toolInput="" showButtons onApprove={() => {}} />)
    expect(live(container.textContent)).toEqual([])
    expect(container.textContent).toContain('echo hi #[U+202E] x')
    unmount()
    const { container: withInput } = render(<ApprovalCard title="Running: echo" toolInput={`echo hi #${RLO} x`} showButtons onApprove={() => {}} />)
    expect(live(withInput.textContent)).toEqual([])
    expect(withInput.textContent).toContain('echo hi #[U+202E] x')
  })

  it('the approval heading and the approval notification draw hidden characters with codes', () => {
    const title = approvalTitle({ id: 'req-1', tool: 'shell', tool_input: `{"command":"echo hi #${RLO} x"}` } as Parameters<typeof approvalTitle>[0])
    expect(live(title)).toEqual([])
    expect(title).toContain('[U+202E]')
    const body = approvalNotificationBody('agent', `rm ${RLO}a`, `Clean up${ZWSP}`)
    expect(live(body)).toEqual([])
    expect(body).toContain('rm [U+202E]a')
    expect(body).toContain('Clean up[U+200B]')
  })

  it('a sub-agent\'s task draws hidden characters with codes on the spawn rows and the approval bar', () => {
    const spawn = (id: string, task: string) => ({ id, task, agent: '', status: 'pending' }) as unknown as SubagentActivity
    const { container, unmount } = render(
      <SpawnApprovalCard pendingSpawnApprovals={[spawn('a', `fix ${RLO}tset`), spawn('b', 'plain')]} hasApproval={false}
        spawnApprovalsResolving={false} resolveOneSpawn={() => {}} resolveSpawnApprovals={() => {}} reviewSpawnApprovals={() => {}} />,
    )
    const row = screen.getByText(`fix [U+202E]tset`)
    expect(row.getAttribute('title')).toBe('fix [U+202E]tset')
    expect(live(container.textContent)).toEqual([])
    unmount()
    const { container: bar } = render(<><ApprovalSubagentTask task={`fix ${ZWSP}${RLO}tset`} /><AskedBySubagent name={`w${RLO}1`} /></>)
    expect(live(bar.textContent)).toEqual([])
    expect(bar.textContent).toContain('fix [U+200B][U+202E]tset')
    expect(bar.textContent).toContain('w[U+202E]1')
  })

  it('the embedded transcript\'s waiting tool pill draws hidden characters with codes', () => {
    const row = { role: 'permission', content: `🔧 shell: echo hi #${RLO} x`, meta: { purpose: `Say hi${ZWSP}` } } as unknown as ChatMessage
    const { container } = render(<ToolCallPill message={row} running />)
    expect(live(container.textContent)).toEqual([])
    expect(container.textContent).toContain('Say hi[U+200B]')
  })

  it('the embedded transcript\'s waiting tool pill draws its file button with codes', () => {
    const row = { role: 'permission', content: '🔧 fs_write: notes', meta: { input_preview: JSON.stringify({ path: `notes${RLO}dm.txt` }) } } as unknown as ChatMessage
    const { container } = render(<ToolCallPill message={row} running onFileOpen={() => {}} />)
    const opener = Array.from(container.querySelectorAll('button')).find(b => b.textContent?.includes('dm.txt'))
    expect(opener).toBeTruthy()
    expect(live(opener!.textContent)).toEqual([])
    expect(opener!.textContent).toContain('notes[U+202E]dm.txt')
    expect(live(opener!.getAttribute('title'))).toEqual([])
    expect(opener!.getAttribute('title')).toContain('[U+202E]')
  })

  it('a waiting edit row draws its diff chip and diff card with codes', () => {
    const path = `notes${RLO}dm.txt`
    // A CRLF file's lines: the edit card keeps their line-end carriage returns.
    const diffText = [`--- ${path}`, `+++ ${path}`, '@@ -1,2 +1,2 @@', ' keep\r', '-a\r', '+b\r'].join('\n')
    const row: ChatMessage = { role: 'tool', content: '🔧 fs_write', cls: '', meta: { tool_call_id: 'e1', kind: 'edit', input: diffText } }
    const perm: ChatMessage = { role: 'permission', content: 'Approve?', cls: '', meta: { tool_call_id: 'e1', approval_id: 'ap-e1' } }
    const store = createTestStore({
      chat: { messages: [row, perm], toolLog: [], slotRunning: true } as unknown as RootState['chat'],
    })
    const { container } = renderWithProviders(<ToolCallLine message={row} />, { store })
    const chip = container.querySelector<HTMLElement>('[data-testid="tool-diff-chip"]')
    expect(chip).toBeTruthy()
    expect(live(chip!.getAttribute('title'))).toEqual([])
    expect(chip!.getAttribute('title')).toContain('notes[U+202E]dm.txt')
    fireEvent.click(chip!)
    const block = container.querySelector<HTMLElement>('.diff-block')
    expect(block).toBeTruthy()
    expect(live(block!.getAttribute('title'))).toEqual([])
    expect(live(block!.textContent)).toEqual([])
    expect(block!.textContent).toContain('notes[U+202E]dm.txt')
    expect(block!.textContent).toContain(' keep\r\n-a\r\n+b\r')
    expect(block!.textContent).not.toContain('[U+000D]')
  })
})

describe('approval views beside their decision buttons', () => {
  it('the grouped tool row draws a single call\'s heading and input, and each batch input, with codes', async () => {
    const onApprove = vi.fn(() => Promise.resolve())
    const single = { is_shell: '1', tool_title: `Say${ZWSP} hi`, tool_input: { command: `echo hi #${RLO} x` } }
    const { unmount } = renderWithProviders(
      <CollapsibleToolGroup count={1} hasPermission permissionMeta={single} onApprove={onApprove}><div /></CollapsibleToolGroup>,
    )
    const row = screen.getByTestId('tool-group-approval-preview')
    expect(screen.getByTestId('approval-derived-title').textContent).toBe('Say[U+200B] hi')
    expect(row.querySelector('pre')?.textContent).toBe('echo hi #[U+202E] x')
    expect(live(row.textContent)).toEqual([])
    fireEvent.click(screen.getByRole('button', { name: 'Approve' }))
    await waitFor(() => expect(onApprove).toHaveBeenCalledWith('approved'))
    unmount()

    const onApproveBatch = vi.fn(() => Promise.resolve())
    const metas = [{ tool_input: `rm -rf a${RLO}b` }, { tool_input: `echo ${ZWSP}hi` }]
    renderWithProviders(
      <CollapsibleToolGroup count={2} hasPermission pendingPermCount={2} permissionMeta={metas[1]} permissionMetas={metas} onApproveBatch={onApproveBatch}>
        <div />
      </CollapsibleToolGroup>,
    )
    const batch = screen.getByTestId('tool-group-approval-preview')
    expect(Array.from(batch.querySelectorAll('pre'), pre => pre.textContent)).toEqual(['rm -rf a[U+202E]b', 'echo [U+200B]hi'])
    expect(live(batch.textContent)).toEqual([])
    fireEvent.click(screen.getByRole('button', { name: 'Approve all 2' }))
    await waitFor(() => expect(onApproveBatch).toHaveBeenCalledWith('approved'))
  })

  it('the sidebar needs-me card draws an approval ask\'s tool, purpose and command with codes, and decides the row shown', async () => {
    vi.spyOn(window, 'matchMedia').mockImplementation(query => ({
      matches: query === FINE_POINTER_QUERY, media: query, onchange: null,
      addListener: () => {}, removeListener: () => {}, addEventListener: () => {}, removeEventListener: () => {}, dispatchEvent: () => false,
    }) as unknown as MediaQueryList)
    vi.spyOn(api, 'sessionSummary').mockReturnValue(new Promise<never>(() => {}))
    const perm = {
      role: 'permission', content: 'Shell', cls: '',
      meta: { approval_id: 'req-1', mid: 'mid-1', tool_name: `Sh${ZWSP}ell`, tool_purpose: `Clean up${RLO}`, full_command: `rm -rf a${RLO}b` },
    } as ChatMessage
    vi.spyOn(api, 'chatSlotDetail').mockResolvedValue({ key: 'gate', running: true, total: 1, has_more: false, next_before: 0, messages: [perm] } as never)
    const decide = vi.spyOn(api, 'decideApproval').mockResolvedValue({ ok: true } as never)
    const store = createTestStore()
    store.dispatch(sseSlots([{ key: 'gate', title: 'Gate', messages: 1, running: true, pending_approval: true } as ChatSlot]))
    const root = document.createElement('div')
    const sessionRow = document.createElement('div')
    sessionRow.dataset.sessionRow = 'gate'
    sessionRow.tabIndex = 0
    sessionRow.textContent = 'Gate'
    root.append(sessionRow)
    document.body.append(root)
    onTestFinished(() => root.remove())
    renderWithProviders(<NeedsMeHoverLayer rootRef={{ current: root }} />, { store })
    fireEvent.keyDown(sessionRow, { key: 'ArrowRight' })
    const ask = (await screen.findByTestId('needs-me-command')).closest('li')!
    expect(ask.textContent).toContain('Sh[U+200B]ell')
    expect(screen.getByTestId('needs-me-purpose').textContent).toBe('Clean up[U+202E]')
    expect(screen.getByTestId('needs-me-command').textContent).toBe('rm -rf a[U+202E]b')
    expect(live(ask.textContent)).toEqual([])
    fireEvent.click(screen.getByRole('button', { name: 'Approve Sh[U+200B]ell' }))
    await screen.findByText('Approved')
    expect(decide).toHaveBeenCalledWith({ origin: 'native', id: 'req-1', slot: 'gate', mid: 'mid-1' }, 'approve', expect.any(String))
  })

  it('the activity viewer\'s pending sub-agent card draws its task with codes, and approves the request it was raised for', () => {
    vi.spyOn(api, 'workflowRuns').mockReturnValue(new Promise<never>(() => {}))
    const decide = vi.spyOn(api, 'decideApproval').mockResolvedValue({} as never)
    const target = { origin: 'coordinator' as const, id: 'ap-1', slot: 'chat-1', instance: 'inst-ap-1' }
    const pending = {
      id: 'p1', task: `fix ${RLO}tset now${ZWSP}`, agent: 'worker', status: 'pending', streaming: '', lastTool: '',
      startedAt: 1_700_000_000_000, elapsed: 0, approval_id: 'ap-1', approval_target: target,
    } as SubagentActivity
    renderWithProviders(<ActivityViewer view="subagents" subagents={{ p1: pending }} toolLog={[]} open onToggle={() => {}} slot="test-slot" />)
    const task = screen.getByText('Input').nextElementSibling
    expect(task?.textContent).toContain('fix [U+202E]tset now[U+200B]')
    expect(live(task?.textContent)).toEqual([])
    fireEvent.click(screen.getByRole('button', { name: 'Approve' }))
    expect(decide).toHaveBeenCalledWith(target, 'approve')
  })

  it('the channel page\'s approval message draws the posted tool and input with codes', () => {
    const fence = '```'
    const content = `Approval needed: **Running: echo hi #${RLO} x**\n${fence}\necho hi #${RLO} x${ZWSP}\n${fence}`
    const msg = { id: 'm1', fromId: 'a1', fromRole: 'Logs', content, msgType: 'approval' as const, timestamp: 1_800_000_000_000, replyCount: 0 }
    const { container } = renderWithProviders(<MessageBubble msg={msg} agents={[]} onApprove={vi.fn(() => Promise.resolve())} />)
    const bubble = container.querySelector('span.whitespace-pre-wrap')
    expect(bubble?.textContent).toBe(`Approval needed: **Running: echo hi #[U+202E] x**\n${fence}\necho hi #[U+202E] x[U+200B]\n${fence}`)
    expect(live(bubble?.textContent)).toEqual([])
  })
})
