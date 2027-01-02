import { describe, it, expect } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'
import TurnBlock from '../pages/chat/TurnBlock'
import { groupDisplayItems } from '../pages/chat/groupDisplayItems'
import type { DisplayItem, TurnItem } from '../pages/chat/types'
import type { ChatMessage } from '../types'
import { isHiddenInvisibleAssistantRow } from '../utils/invisibleText'

function makeTurn(items: TurnItem[], complete = true): Extract<DisplayItem, {kind:'turn'}> {
  return { kind: 'turn', items, complete }
}

/** Whether row i of the TurnBlock under `root` is folded, read by position: a
 *  settled fold drops a tool row's content, so the row cannot be found through it. */
const isFoldedRow = (root: ParentNode, i: number) =>
  root.querySelectorAll('[data-fold-row]')[i].getAttribute('data-collapsed') === 'true'

describe('TurnBlock — interim fan-out fold', () => {
  const renderItem = (it: TurnItem, i: number) => (
    <div data-testid={`item-${i}`} data-role={it.kind === 'single' ? it.msg.role : 'group'}>
      {it.kind === 'single' ? it.msg.content : 'group'}
    </div>
  )
  /** The interim region of a fan-out: a per-completion summary plus an error. */
  const interimItems = (): TurnItem[] => [
    { kind: 'single', msg: { role: 'assistant', content: 'Two of three agents are in…', ts: '1' }, idx: 0 },
    { kind: 'single', msg: { role: 'error', content: 'a spawn failed', ts: '2' }, idx: 1 },
  ]
  /** The element CollapsibleSection wraps its children in. */
  const collapsed = (c: HTMLElement) => c.querySelector('[data-collapsed="true"]')

  it('folds the region behind one toggle in DEFAULT mode, where nothing folded before', () => {
    const turn = { ...makeTurn(interimItems()), interim: true }
    const { container } = render(<TurnBlock turn={turn} renderItem={renderItem} />)
    // The interim summary is inside the collapsible; the toggle is its control.
    expect(container.querySelector('button')).toBeInTheDocument()
    expect(collapsed(container)).toContainElement(screen.getByTestId('item-0'))
  })

  it('leaves an error row outside the fold', () => {
    const turn = { ...makeTurn(interimItems()), interim: true }
    const { container } = render(<TurnBlock turn={turn} renderItem={renderItem} />)
    expect(collapsed(container)).not.toContainElement(screen.getByTestId('item-1'))
  })

  it('does not fold while the turn is still running', () => {
    const turn = { ...makeTurn(interimItems(), false), interim: true }
    const { container } = render(<TurnBlock turn={turn} renderItem={renderItem} />)
    expect(container.querySelector('button')).toBeNull()
    expect(collapsed(container)).toBeNull()
  })

  it('an identical turn without the interim flag is untouched in default mode', () => {
    const turn = makeTurn(interimItems())
    const { container } = render(<TurnBlock turn={turn} renderItem={renderItem} />)
    expect(container.querySelector('button')).toBeNull()
    expect(screen.getByTestId('item-0')).toBeInTheDocument()
  })

  it('marks the fold with data-collapsed while collapsed and clears it on expand', () => {
    // The bubble-vanish probe keys its hidden-in-place bucket off this
    // attribute: present exactly while the section hides its mounted rows.
    const turn = { ...makeTurn(interimItems()), interim: true }
    const { container } = render(<TurnBlock turn={turn} renderItem={renderItem} />)
    const fold = collapsed(container) as HTMLElement
    expect(fold.getAttribute('data-collapsed')).toBe('true')
    fireEvent.click(container.querySelector('button')!)
    expect(fold.hasAttribute('data-collapsed')).toBe(false)
  })
})

describe('TurnBlock — file role visibility', () => {
  it('file messages are not collapsed behind reasoning toggle', () => {
    const items: TurnItem[] = [
      { kind: 'single', msg: { role: 'tool', content: '🔧 Running: file_send', ts: '1' }, idx: 0 },
      { kind: 'single', msg: { role: 'file', content: '{"filename":"test.mp3","content_type":"audio/mpeg"}', ts: '2' }, idx: 1 },
      { kind: 'single', msg: { role: 'assistant', content: 'Here is your file.', ts: '3' }, idx: 2 },
    ]
    const turn = makeTurn(items)
    render(
      <TurnBlock
        turn={turn}
        renderItem={(it) => <div data-testid={`item-${it.kind === 'single' ? it.msg.role : 'group'}`}>{it.kind === 'single' ? it.msg.content : 'group'}</div>}
      />
    )
    // File message should be visible (not hidden behind collapse)
    expect(screen.getByTestId('item-file')).toBeInTheDocument()
    // Assistant message should also be visible
    expect(screen.getByTestId('item-assistant')).toBeInTheDocument()
  })

  it('file messages visible even in collapseAll mode', () => {
    const items: TurnItem[] = [
      { kind: 'single', msg: { role: 'tool', content: '🔧 Running: edge-tts', ts: '1' }, idx: 0 },
      { kind: 'single', msg: { role: 'file', content: '{"filename":"standup.mp3","content_type":"audio/mpeg"}', ts: '2' }, idx: 1 },
      { kind: 'single', msg: { role: 'assistant', content: 'Generated your standup audio.', ts: '3' }, idx: 2 },
    ]
    const turn = makeTurn(items)
    render(
      <TurnBlock
        turn={turn}
        renderItem={(it) => <div data-testid={`item-${it.kind === 'single' ? it.msg.role : 'group'}`}>{it.kind === 'single' ? it.msg.content : 'group'}</div>}
        collapseAll={true}
      />
    )
    // In collapseAll mode, file is a "conclusion" so it should be visible
    expect(screen.getByTestId('item-file')).toBeInTheDocument()
  })

  it('file message mid-turn stays visible in collapseAll mode (not folded into reasoning)', () => {
    const items: TurnItem[] = [
      { kind: 'single', msg: { role: 'tool', content: '🔧 Running: file_send', ts: '1' }, idx: 0 },
      { kind: 'single', msg: { role: 'file', content: '{"filename":"clip.wav","content_type":"audio/x-wav"}', ts: '2' }, idx: 1 },
      { kind: 'single', msg: { role: 'tool', content: '🔧 Running: shell', ts: '3' }, idx: 2 },
      { kind: 'single', msg: { role: 'assistant', content: 'Sent the audio clip. Can you see the player?', ts: '4' }, idx: 3 },
    ]
    const turn = makeTurn(items)
    const { container } = render(
      <TurnBlock
        turn={turn}
        renderItem={(it, i) => <div data-testid={`item-${i}`} data-role={it.kind === 'single' ? it.msg.role : 'group'}>{it.kind === 'single' ? it.msg.content : 'group'}</div>}
        collapseAll={true}
      />
    )
    // File message at idx 1 must be visible (not inside collapsed overflow:hidden section)
    const fileItem = container.querySelector('[data-testid="item-1"]')
    expect(fileItem).not.toBeNull()
    expect(fileItem?.closest('[data-collapsed="true"]')).toBeNull()
    // Conclusion still visible
    expect(container.querySelector('[data-testid="item-3"]')).not.toBeNull()
  })

  it('keep-visible marked report mid-turn stays visible in collapseAll mode (#7948)', () => {
    const report =
      'Fleet synthesis: 44/44 runs banked, all routing gates PASS, medians in the artifact. '.repeat(3) +
      '\n\n<!-- keep-visible -->'
    const items: TurnItem[] = [
      { kind: 'single', msg: { role: 'assistant', content: report, ts: '1' }, idx: 0 },
      { kind: 'single', msg: { role: 'tool', content: '🔧 Running: autonudge_stop', ts: '2' }, idx: 1 },
      { kind: 'single', msg: { role: 'assistant', content: 'Loop stopped. Campaign closed out; summaries and restores all verified done.', ts: '3' }, idx: 2 },
    ]
    const turn = makeTurn(items)
    const { container } = render(
      <TurnBlock
        turn={turn}
        renderItem={(it, i) => <div data-testid={`item-${i}`} data-role={it.kind === 'single' ? it.msg.role : 'group'}>{it.kind === 'single' ? it.msg.content : 'group'}</div>}
        collapseAll={true}
      />
    )
    // The marked report (idx 0) must render in place, not inside a collapsed
    // (overflow-hidden) section — same assertion shape as the file-row test.
    const reportItem = container.querySelector('[data-testid="item-0"]')
    expect(reportItem).not.toBeNull()
    expect(reportItem?.closest('[data-collapsed="true"]')).toBeNull()
    // Conclusion still visible
    expect(container.querySelector('[data-testid="item-2"]')).not.toBeNull()
  })

  it('unmarked mid-turn report folds into the collapse pane (control for #7948)', () => {
    const report =
      'Fleet synthesis: 44/44 runs banked, all routing gates PASS, medians in the artifact. '.repeat(3)
    const items: TurnItem[] = [
      { kind: 'single', msg: { role: 'assistant', content: report, ts: '1' }, idx: 0 },
      { kind: 'single', msg: { role: 'tool', content: '🔧 Running: autonudge_stop', ts: '2' }, idx: 1 },
      { kind: 'single', msg: { role: 'assistant', content: 'Loop stopped. Campaign closed out; summaries and restores all verified done.', ts: '3' }, idx: 2 },
    ]
    const turn = makeTurn(items)
    const { container } = render(
      <TurnBlock
        turn={turn}
        renderItem={(it, i) => <div data-testid={`item-${i}`} data-role={it.kind === 'single' ? it.msg.role : 'group'}>{it.kind === 'single' ? it.msg.content : 'group'}</div>}
        collapseAll={true}
      />
    )
    // Without the marker the report is intermediate reasoning: it either does
    // not render or sits inside a collapsed overflow section. This pins the
    // user-preference contract the marker deliberately opts OUT of.
    const reportItem = container.querySelector('[data-testid="item-0"]')
    expect(reportItem === null || reportItem.closest('[data-collapsed="true"]') !== null).toBe(true)
    // The conclusion is the visible survivor.
    const conclusion = container.querySelector('[data-testid="item-2"]')
    expect(conclusion).not.toBeNull()
    expect(conclusion?.closest('[data-collapsed="true"]')).toBeNull()
  })

  it('renders file in its original turn position (not hoisted to top)', () => {
    const items: TurnItem[] = [
      { kind: 'single', msg: { role: 'assistant', content: 'generating audio…', ts: '1' }, idx: 0 },
      { kind: 'single', msg: { role: 'file', content: '{"filename":"a.mp3","content_type":"audio/mpeg"}', ts: '2' }, idx: 1 },
      { kind: 'single', msg: { role: 'assistant', content: 'here it is', ts: '3' }, idx: 2 },
    ]
    const turn = makeTurn(items)
    const { container } = render(
      <TurnBlock
        turn={turn}
        renderItem={(it) => <div data-testid={`item-${it.kind === 'single' ? it.msg.role + '-' + it.idx : 'group'}`}>{it.kind === 'single' ? it.msg.content : 'group'}</div>}
      />
    )
    const rendered = Array.from(container.querySelectorAll('[data-testid^="item-"]'))
    const order = rendered.map(el => el.getAttribute('data-testid'))
    expect(order).toEqual(['item-assistant-0', 'item-file-1', 'item-assistant-2'])
  })
})

describe('TurnBlock — renderable content stays visible in collapseAll mode', () => {
  it('mcwidget emitted between tool calls is not folded into the reasoning pane', () => {
    const widgetBody = '<mcwidget title="Hello">\n<div>hi</div>\n</mcwidget>'
    const items: TurnItem[] = [
      { kind: 'single', msg: { role: 'tool', content: '🔧 Running: read', ts: '1' }, idx: 0 },
      { kind: 'single', msg: { role: 'assistant', content: widgetBody, ts: '2' }, idx: 1 },
      { kind: 'single', msg: { role: 'tool', content: '🔧 Running: artifact_save', ts: '3' }, idx: 2 },
      { kind: 'single', msg: { role: 'assistant', content: 'Saved as artifact `hello-world` (v1). Let me know if you want changes.', ts: '4' }, idx: 3 },
    ]
    const turn = makeTurn(items)
    const { container } = render(
      <TurnBlock
        turn={turn}
        renderItem={(it, i) => (
          <div data-testid={`item-${i}`} data-role={it.kind === 'single' ? it.msg.role : 'group'}>
            {it.kind === 'single' ? it.msg.content : 'group'}
          </div>
        )}
        collapseAll={true}
      />
    )
    // The widget-bearing assistant message must render outside the collapsed reasoning section.
    const widgetItem = container.querySelector('[data-testid="item-1"]')
    expect(widgetItem).not.toBeNull()
    // It should NOT be a descendant of a CollapsibleSection (motion.div with overflow:hidden).
    const collapsedAncestors = widgetItem?.closest('[data-collapsed="true"]') ?? null
    expect(collapsedAncestors).toBeNull()
    // The conclusion (last assistant message) is still visible.
    expect(container.querySelector('[data-testid="item-3"]')).not.toBeNull()
  })

  it('image embed in mid-turn assistant text stays visible in collapseAll mode', () => {
    const imgMsg = 'See the chart: ![chart](/tmp/chart.png)'
    const items: TurnItem[] = [
      { kind: 'single', msg: { role: 'tool', content: '🔧 Running: shell', ts: '1' }, idx: 0 },
      { kind: 'single', msg: { role: 'assistant', content: imgMsg, ts: '2' }, idx: 1 },
      { kind: 'single', msg: { role: 'tool', content: '🔧 Running: shell', ts: '3' }, idx: 2 },
      { kind: 'single', msg: { role: 'assistant', content: 'Done — uploaded to S3 and verified the link works.', ts: '4' }, idx: 3 },
    ]
    const turn = makeTurn(items)
    const { container } = render(
      <TurnBlock
        turn={turn}
        renderItem={(it, i) => <div data-testid={`item-${i}`}>{it.kind === 'single' ? it.msg.content : 'group'}</div>}
        collapseAll={true}
      />
    )
    const imgItem = container.querySelector('[data-testid="item-1"]')
    expect(imgItem).not.toBeNull()
    expect(imgItem?.closest('[data-collapsed="true"]')).toBeNull()
  })

  it('plain prose between tool calls still collapses (no regression)', () => {
    const items: TurnItem[] = [
      { kind: 'single', msg: { role: 'tool', content: '🔧 Running: read', ts: '1' }, idx: 0 },
      { kind: 'single', msg: { role: 'assistant', content: 'Inspecting the config file before patching.', ts: '2' }, idx: 1 },
      { kind: 'single', msg: { role: 'tool', content: '🔧 Running: write', ts: '3' }, idx: 2 },
      { kind: 'single', msg: { role: 'assistant', content: 'Patched the config and verified the build still passes.', ts: '4' }, idx: 3 },
    ]
    const turn = makeTurn(items)
    const { container } = render(
      <TurnBlock
        turn={turn}
        renderItem={(it, i) => <div data-testid={`item-${i}`}>{it.kind === 'single' ? it.msg.content : 'group'}</div>}
        collapseAll={true}
      />
    )
    // Plain prose at idx 1 should be inside a collapsed (overflow:hidden) section.
    const proseItem = container.querySelector('[data-testid="item-1"]')
    expect(proseItem).not.toBeNull()
    expect(proseItem?.closest('[data-collapsed="true"]')).not.toBeNull()
    // Conclusion still visible.
    expect(container.querySelector('[data-testid="item-3"]')).not.toBeNull()
  })
})

/**
 * A spawn_run launch renders as SubagentRunCard, so like a workflow_run launch
 * it must bypass the collapsible tool group. Folding it in is what left a
 * spawned wave with no record in scrollback beyond "Worked through N steps".
 */
describe('TurnBlock — spawn_run launch visibility', () => {
  const SPAWN_OUTPUT = [
    'Spawned 2 subagent(s). Results will arrive as completion events:',
    '  1713e7d0 (kirocrew): read the specs',
    '  5c15adde (kirocrew): read the code',
  ].join('\n')

  const spawnItem = (idx: number): TurnItem => ({
    kind: 'single',
    msg: { role: 'tool', content: '🔧 spawn_run', ts: `${idx}`, meta: { output: SPAWN_OUTPUT } },
    idx,
  })

  it('is rendered inline, not folded into the collapsed tool group', () => {
    const items: TurnItem[] = [
      { kind: 'single', msg: { role: 'tool', content: '🔧 Running: fs_read', ts: '1' }, idx: 0 },
      spawnItem(1),
      { kind: 'single', msg: { role: 'tool', content: '🔧 Running: fs_read', ts: '3' }, idx: 2 },
      { kind: 'single', msg: { role: 'assistant', content: 'Spawned 2 agents.', ts: '4' }, idx: 3 },
    ]
    render(
      <TurnBlock
        turn={makeTurn(items)}
        renderItem={(it) => (
          <div data-testid={it.kind === 'single' && it.msg.content === '🔧 spawn_run' ? 'item-spawn' : `item-${it.kind === 'single' ? it.msg.role : 'group'}`}>
            {it.kind === 'single' ? it.msg.content : 'group'}
          </div>
        )}
      />,
    )
    expect(screen.getByTestId('item-spawn')).toBeInTheDocument()
  })

})

/**
 * An MCP App (SEP-1865) render mounts an interactive iframe anchored to its
 * tool-call row. Folding that row into a collapsible pane hides the app, and
 * re-expanding REMOUNTS the iframe — reloading it and losing in-canvas state.
 * So an app-bearing row must bypass the collapse in both modes. The set is a
 * prop (not Redux) because TurnBlock also renders under app-sdk/ChatEmbed,
 * which mounts no Provider.
 */
describe('TurnBlock — MCP App-bearing tool calls stay visible', () => {
  const items: TurnItem[] = [
    { kind: 'single', msg: { role: 'tool', content: '🔧 Running: read_me', ts: '1', meta: { tool_call_id: 'tc-plain' } }, idx: 0 },
    { kind: 'single', msg: { role: 'tool', content: '🔧 Running: create_view', ts: '2', meta: { tool_call_id: 'tc-app-1' } }, idx: 1 },
    { kind: 'single', msg: { role: 'assistant', content: 'Rendered a diagram with plenty of descriptive text to be substantive.', ts: '3' }, idx: 2 },
  ]

  const renderApp = (collapseAll: boolean, appIds: ReadonlySet<string>) =>
    render(
      <TurnBlock
        turn={makeTurn(items)}
        collapseAll={collapseAll}
        appToolCallIds={appIds}
        renderItem={(it) => (
          <div data-testid={`item-${it.kind === 'single' ? `${it.msg.role}-${(it.msg.meta?.tool_call_id as string) ?? 'x'}` : 'group'}`} />
        )}
      />,
    )

  it('default mode: app-bearing row renders outside the collapsed tool group', () => {
    renderApp(false, new Set(['tc-app-1']))
    // The app-bearing row is visible without expanding anything…
    expect(screen.getByTestId('item-tool-tc-app-1')).toBeInTheDocument()
    // …while the plain tool call stays behind the collapse (unmounted).
    expect(screen.queryByTestId('item-tool-tc-plain')).not.toBeInTheDocument()
  })

  it('collapseAll mode: app-bearing row renders outside the reasoning pane', () => {
    renderApp(true, new Set(['tc-app-1']))
    expect(screen.getByTestId('item-tool-tc-app-1')).toBeInTheDocument()
    expect(screen.getByTestId('item-assistant-x')).toBeInTheDocument()
  })

  it('without the prop, tool rows collapse exactly as before (embed/no-store path)', () => {
    renderApp(false, new Set())
    expect(screen.queryByTestId('item-tool-tc-app-1')).not.toBeInTheDocument()
    expect(screen.queryByTestId('item-tool-tc-plain')).not.toBeInTheDocument()
  })
})

/**
 * An edit-tool row whose persisted meta carries a unified diff promotes an
 * inline diff presentation (ToolCallLine renders a card or summary chip), so
 * like a workflow_run launch it stays out of BOTH folds — it is the primary
 * display of the file change now that the model no longer restates tool
 * edits as ```diff blocks. Density relief is per-card (ToolCallLine's
 * fold control in the card header), not a mode of this component.
 */
describe('TurnBlock — diff-card tool rows', () => {
  const DIFF = '--- /a/b.py\n+++ /a/b.py\n@@ -1,2 +1,2 @@\n import os\n-x = 1\n+x = 2'
  const items: TurnItem[] = [
    { kind: 'single', msg: { role: 'tool', content: '🔧 Running: read_me', ts: '1', meta: { tool_call_id: 'tc-plain' } }, idx: 0 },
    { kind: 'single', msg: { role: 'tool', content: '🔧 fs_write', ts: '2', meta: { tool_call_id: 'tc-edit', kind: 'edit', input: DIFF } }, idx: 1 },
    { kind: 'single', msg: { role: 'assistant', content: 'Edited the file with plenty of descriptive text to be substantive here.', ts: '3' }, idx: 2 },
  ]

  const renderDiffTurn = (collapseAll: boolean) =>
    render(
      <TurnBlock
        turn={makeTurn(items)}
        collapseAll={collapseAll}
        renderItem={(it) => (
          <div data-testid={`item-${it.kind === 'single' ? `${it.msg.role}-${(it.msg.meta?.tool_call_id as string) ?? 'x'}` : 'group'}`} />
        )}
      />,
    )

  it('default mode: the diff-card row renders outside the collapsed tool group', () => {
    renderDiffTurn(false)
    expect(screen.getByTestId('item-tool-tc-edit')).toBeInTheDocument()
    expect(screen.queryByTestId('item-tool-tc-plain')).not.toBeInTheDocument()
  })

  it('collapseAll mode: the diff row stays visible-inline', () => {
    renderDiffTurn(true)
    // The plain read folds ("Worked through 1 step"), the edit row does not.
    expect(screen.getByText('Worked through 1 step')).toBeInTheDocument()
    expect(screen.getByTestId('item-tool-tc-edit')).toBeInTheDocument()
    expect(screen.getByTestId('item-assistant-x')).toBeInTheDocument()
  })

  it('an execute-kind row with diff-shaped input still collapses (kind gate)', () => {
    const shellItems: TurnItem[] = [
      { kind: 'single', msg: { role: 'tool', content: '🔧 shell', ts: '1', meta: { tool_call_id: 'tc-sh', kind: 'execute', input: DIFF } }, idx: 0 },
      { kind: 'single', msg: { role: 'tool', content: '🔧 shell 2', ts: '2', meta: { tool_call_id: 'tc-sh2', kind: 'execute', input: 'ls' } }, idx: 1 },
      { kind: 'single', msg: { role: 'assistant', content: 'Ran the commands with plenty of descriptive output text here.', ts: '3' }, idx: 2 },
    ]
    render(
      <TurnBlock
        turn={makeTurn(shellItems)}
        renderItem={(it) => (
          <div data-testid={`item-${it.kind === 'single' ? `${it.msg.role}-${(it.msg.meta?.tool_call_id as string) ?? 'x'}` : 'group'}`} />
        )}
      />,
    )
    expect(screen.queryByTestId('item-tool-tc-sh')).not.toBeInTheDocument()
  })
})

/**
 * A turn can hand back to the user and then RESUME in the same turn — after a
 * denied tool call, an auto-nudge / monitor cycle, a queued message, or an
 * injected subagent / workflow completion. The [OPTIONS:] follow-up marker is
 * the agent's own signal that it believed it was ending the turn, so an earlier
 * hand-back carrying it must stay visible rather than collapse behind "Worked
 * through N steps" (findConclusionIdx keeps only the LAST conclusion).
 */
describe('TurnBlock — mid-turn hand-back ([OPTIONS:]) visibility', () => {
  it('a mid-turn hand-back carrying [OPTIONS:] stays visible in collapseAll mode', () => {
    const items: TurnItem[] = [
      { kind: 'single', msg: { role: 'tool', content: '🔧 Running: shell', ts: '1' }, idx: 0 },
      { kind: 'single', msg: { role: 'assistant', content: 'Here is the full setup runbook you asked for, with every step spelled out.\n\n[OPTIONS: Run it now | Show me the diff]', ts: '2' }, idx: 1 },
      { kind: 'single', msg: { role: 'tool', content: '🔧 Running: shell', ts: '3' }, idx: 2 },
      { kind: 'single', msg: { role: 'assistant', content: 'Resumed after the hand-back and finished wiring everything up and verifying it.', ts: '4' }, idx: 3 },
    ]
    const { container } = render(
      <TurnBlock
        turn={makeTurn(items)}
        renderItem={(it, i) => <div data-testid={`item-${i}`}>{it.kind === 'single' ? it.msg.content : 'group'}</div>}
        collapseAll={true}
      />
    )
    // The earlier hand-back at idx 1 must render OUTSIDE the collapsed
    // (overflow:hidden) reasoning section — it is a real deliverable.
    const handBack = container.querySelector('[data-testid="item-1"]')
    expect(handBack).not.toBeNull()
    expect(handBack?.closest('[data-collapsed="true"]')).toBeNull()
    // The final conclusion is still visible too.
    expect(container.querySelector('[data-testid="item-3"]')).not.toBeNull()
  })

  it('a mid-turn assistant message WITHOUT an options marker still collapses (predicate is not over-broad)', () => {
    const items: TurnItem[] = [
      { kind: 'single', msg: { role: 'tool', content: '🔧 Running: read', ts: '1' }, idx: 0 },
      { kind: 'single', msg: { role: 'assistant', content: 'Reading the config file before I patch it, to be sure of its shape.', ts: '2' }, idx: 1 },
      { kind: 'single', msg: { role: 'tool', content: '🔧 Running: write', ts: '3' }, idx: 2 },
      { kind: 'single', msg: { role: 'assistant', content: 'Patched the config and confirmed the build still passes cleanly.', ts: '4' }, idx: 3 },
    ]
    const { container } = render(
      <TurnBlock
        turn={makeTurn(items)}
        renderItem={(it, i) => <div data-testid={`item-${i}`}>{it.kind === 'single' ? it.msg.content : 'group'}</div>}
        collapseAll={true}
      />
    )
    // Plain reasoning at idx 1 (no [OPTIONS:] marker) must stay INSIDE the
    // collapsed section — surfacing it would defeat "hide intermediate reasoning".
    const prose = container.querySelector('[data-testid="item-1"]')
    expect(prose).not.toBeNull()
    expect(prose?.closest('[data-collapsed="true"]')).not.toBeNull()
    // Conclusion still visible.
    expect(container.querySelector('[data-testid="item-3"]')).not.toBeNull()
  })

  it('keeps legacy crew-mode answers out of the collapse pane', () => {
    // Read-only compat for transcripts the retired Crew Mode wrote: every forwarded
    // completion is the FINAL answer for a different topic, so "last assistant
    // message is the conclusion" would bury real answers behind the toggle.
    // Marked via the persisted `crew-reply` class so it survives a reload; nothing writes it any more.
    const items: TurnItem[] = [
      { kind: 'single', msg: { role: 'assistant', content: 'Got it — working on that.', cls: 'msg msg-a', ts: '1' }, idx: 0 },
      { kind: 'single', msg: { role: 'assistant', content: "Here's what's in flight: three topics running right now.", cls: 'msg msg-a crew-reply', ts: '2' }, idx: 1 },
      { kind: 'single', msg: { role: 'assistant', content: '↩ re: "check why the stable feed returns 403"\n\nRoot cause: the origin rejects the stale signing key.', cls: 'msg msg-a crew-reply', ts: '3' }, idx: 2 },
      { kind: 'single', msg: { role: 'assistant', content: '↩ re: "explain the TTL sweep"\n\nIt runs every 6h and compacts afterwards.', cls: 'msg msg-a crew-reply', ts: '4' }, idx: 3 },
    ]
    const { container } = render(
      <TurnBlock
        turn={makeTurn(items)}
        renderItem={(it, i) => <div data-testid={`item-${i}`}>{it.kind === 'single' ? it.msg.content : 'group'}</div>}
        collapseAll={true}
      />
    )
    // All three answers render OUTSIDE the collapsible pane...
    for (const i of [1, 2, 3]) {
      const el = container.querySelector(`[data-testid="item-${i}"]`)
      expect(el).not.toBeNull()
      expect(el?.closest('[data-collapsed="true"]')).toBeNull()
    }
    // ...while the templated ack is still free to fold away.
    expect(container.querySelector('[data-testid="item-0"]')?.closest('[data-collapsed="true"]')).not.toBeNull()
  })

  it('does not treat a stray class containing "crew-reply" as a marker', () => {
    // Substring safety: the match is on a whole class token, so a class like
    // "not-crew-reply-thing" must not smuggle a message past the collapse.
    const items: TurnItem[] = [
      { kind: 'single', msg: { role: 'assistant', content: 'intermediate reasoning that should stay hidden', cls: 'msg msg-a not-crew-replyish', ts: '1' }, idx: 0 },
      { kind: 'single', msg: { role: 'assistant', content: 'the actual conclusion of this turn, long enough to count.', cls: 'msg msg-a', ts: '2' }, idx: 1 },
    ]
    const { container } = render(
      <TurnBlock
        turn={makeTurn(items)}
        renderItem={(it, i) => <div data-testid={`item-${i}`}>{it.kind === 'single' ? it.msg.content : 'group'}</div>}
        collapseAll={true}
      />
    )
    expect(container.querySelector('[data-testid="item-0"]')?.closest('[data-collapsed="true"]')).not.toBeNull()
  })

  it('the "Worked through N steps" count excludes the now-visible hand-back', () => {
    const items: TurnItem[] = [
      { kind: 'single', msg: { role: 'tool', content: '🔧 Running: shell', ts: '1' }, idx: 0 },
      { kind: 'single', msg: { role: 'assistant', content: 'First deliverable — the runbook is ready for your review below.\n\n[OPTIONS: Run it now | Wait]', ts: '2' }, idx: 1 },
      { kind: 'single', msg: { role: 'tool', content: '🔧 Running: shell', ts: '3' }, idx: 2 },
      { kind: 'single', msg: { role: 'assistant', content: 'Resumed and completed the remaining work, everything verified and green.', ts: '4' }, idx: 3 },
    ]
    render(
      <TurnBlock
        turn={makeTurn(items)}
        renderItem={(it, i) => <div data-testid={`item-${i}`}>{it.kind === 'single' ? it.msg.content : 'group'}</div>}
        collapseAll={true}
      />
    )
    // Two tool calls collapse (2 steps); the hand-back at idx 1 is surfaced
    // inline and must NOT inflate the count to 3.
    expect(screen.getByRole('button', { name: /Worked through 2 steps/ })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Worked through 3 steps/ })).not.toBeInTheDocument()
  })
})

// A reader must be able to tell a fold of tool calls from a fold that hides
// text the agent wrote for them, without opening it.
describe('TurnBlock — the collapse-all pill names the messages it folds', () => {
  const renderItem = (it: TurnItem, i: number) => <div data-testid={`item-${i}`}>{it.kind === 'single' ? it.msg.content : 'group'}</div>

  it('says how many folded steps are messages while folded, and Hide reasoning once open', () => {
    const items: TurnItem[] = [
      { kind: 'single', msg: { role: 'tool', content: '🔧 Running: read', ts: '1' }, idx: 0 },
      { kind: 'single', msg: { role: 'assistant', content: 'Inspecting the config file before patching.', ts: '2' }, idx: 1 },
      { kind: 'single', msg: { role: 'tool', content: '🔧 Running: write', ts: '3' }, idx: 2 },
      { kind: 'single', msg: { role: 'assistant', content: 'Patched it; building once more to be sure.', ts: '4' }, idx: 3 },
      { kind: 'single', msg: { role: 'tool', content: '🔧 Running: build', ts: '5' }, idx: 4 },
      { kind: 'single', msg: { role: 'assistant', content: 'Patched the config and verified the build still passes cleanly.', ts: '6' }, idx: 5 },
    ]
    render(<TurnBlock turn={makeTurn(items)} renderItem={renderItem} collapseAll={true} />)
    fireEvent.click(screen.getByRole('button', { name: 'Worked through 5 steps, including 2 messages' }))
    expect(screen.getByRole('button', { name: 'Hide reasoning' })).toBeInTheDocument()
  })

  it('does not count a reply with no text of its own, a bare zero-width space or a steering note, as a message', () => {
    // The step count counts both text-less rows.
    const items: TurnItem[] = [
      { kind: 'single', msg: { role: 'tool', content: '🔧 Running: read', ts: '1' }, idx: 0 },
      { kind: 'single', msg: { role: 'assistant', content: '\u200b', ts: '2' }, idx: 1 },
      { kind: 'single', msg: { role: 'assistant', content: 'Inspecting the config file before patching.', ts: '3' }, idx: 2 },
      { kind: 'single', msg: { role: 'assistant', content: '[STEERING steer-ab12: Skipped the blocked command.]', ts: '4' }, idx: 3 },
      { kind: 'single', msg: { role: 'tool', content: '🔧 Running: write', ts: '5' }, idx: 4 },
      { kind: 'single', msg: { role: 'assistant', content: 'Patched the config and verified the build still passes cleanly.', ts: '6' }, idx: 5 },
    ]
    render(<TurnBlock turn={makeTurn(items)} renderItem={renderItem} collapseAll={true} />)
    expect(screen.getByRole('button', { name: 'Worked through 5 steps, including 1 message' })).toBeInTheDocument()
  })

  it('keeps the plain step count when the fold holds no text the agent wrote', () => {
    // Reasoning, tool calls and a system notice are not messages for the reader.
    const items: TurnItem[] = [
      { kind: 'single', msg: { role: 'thinking', content: 'Read the config, then patch it.', ts: '1' }, idx: 0 },
      { kind: 'single', msg: { role: 'tool', content: '🔧 Running: read', ts: '2' }, idx: 1 },
      { kind: 'single', msg: { role: 'assistant', content: '✅ Compacted the conversation.', ts: '3', kind: 'compaction' }, idx: 2 },
      { kind: 'single', msg: { role: 'tool', content: '🔧 Running: write', ts: '4' }, idx: 3 },
      { kind: 'single', msg: { role: 'assistant', content: 'Patched the config and verified the build still passes cleanly.', ts: '5' }, idx: 4 },
    ]
    render(<TurnBlock turn={makeTurn(items)} renderItem={renderItem} collapseAll={true} />)
    expect(screen.getByRole('button', { name: 'Worked through 4 steps' })).toBeInTheDocument()
  })

  it('leaves a sub-agent fan-out fold at the plain step count, its replies restated below it', () => {
    const items: TurnItem[] = [
      { kind: 'single', msg: { role: 'assistant', content: 'Two of three agents are in; the third is still reading.', ts: '1' }, idx: 0 },
      { kind: 'single', msg: { role: 'assistant', content: 'All three agents are in; their profiles follow in the synthesis.', ts: '2' }, idx: 1 },
    ]
    render(<TurnBlock turn={{ ...makeTurn(items), interim: true }} renderItem={renderItem} collapseAll={true} />)
    expect(screen.getByRole('button', { name: 'Worked through 2 steps' })).toBeInTheDocument()
  })
})

describe('TurnBlock — a turn that the foot of a window of old rows cuts', () => {
  const renderItem = (it: TurnItem, i: number) => <div data-testid={`item-${i}`}>{it.kind === 'single' ? it.msg.content : 'group'}</div>
  const steps: TurnItem[] = [
    { kind: 'single', msg: { role: 'tool', content: '🔧 Running: read', ts: '1' }, idx: 0 },
    { kind: 'single', msg: { role: 'assistant', content: 'Inspecting the config file before I patch it, one key at a time.', ts: '2' }, idx: 1 },
    { kind: 'single', msg: { role: 'error', content: 'a spawn failed', ts: '3' }, idx: 2 },
  ]
  const answer: TurnItem = { kind: 'single', msg: { role: 'assistant', content: 'Patched the config and verified the build still passes cleanly.', ts: '4' }, idx: 3 }
  const cut = (items: TurnItem[]) => ({ ...makeTurn(items), cut: true })
  const folded = (root: ParentNode) => [...root.querySelectorAll('[data-fold-row]')].map((_, i) => isFoldedRow(root, i))

  it('keeps no reply out of a collapse-all fold, since the answer may come below it', () => {
    const { container } = render(<TurnBlock turn={cut(steps)} renderItem={renderItem} collapseAll={true} />)
    expect(folded(container)).toEqual([true, true, false])
  })

  it('folds nothing more when the rest of the turn arrives, and shows its answer', () => {
    const { container, rerender } = render(<TurnBlock turn={cut(steps)} renderItem={renderItem} collapseAll={true} />)
    const before = folded(container)
    rerender(<TurnBlock turn={makeTurn([...steps, answer])} renderItem={renderItem} collapseAll={true} />)
    expect(folded(container)).toEqual([...before, false])
  })

  it('opens the answer at once when the page below shows that it was the last row, and eases at a click', () => {
    const all = [...steps, answer]
    const { container, rerender } = render(<TurnBlock turn={cut(all)} renderItem={renderItem} collapseAll={true} />)
    expect(folded(container)).toEqual([true, true, false, true])
    rerender(<TurnBlock turn={makeTurn(all)} renderItem={renderItem} collapseAll={true} />)
    expect(folded(container)).toEqual([true, true, false, false])
    const eased = () => container.querySelectorAll('[data-fold-row][class*="transition-"]').length
    expect(eased()).toBe(0)
    fireEvent.click(screen.getByRole('button', { expanded: false }))
    expect(eased()).toBe(all.length)
  })

  it('is folded as any other turn when the reader keeps the steps open', () => {
    const { container } = render(<TurnBlock turn={cut(steps)} renderItem={renderItem} />)
    const before = folded(container)
    const { container: whole } = render(<TurnBlock turn={makeTurn(steps)} renderItem={renderItem} />)
    expect(before).toEqual(folded(whole))
  })
})

/**
 * A tool-refusal recovery is queued after the turn's dispatch ends, so it can land
 * after an answer the user already read, and the reply to it continues the same
 * turn. Both the answer and the card must survive collapseAll.
 */
describe('TurnBlock — answer before a tool-refusal recovery', () => {
  const renderItem = (it: TurnItem, i: number) => <div data-testid={`item-${i}`}>{it.kind === 'single' ? it.msg.content : 'group'}</div>
  const isFolded = isFoldedRow

  it('keeps the answer and the refusal card visible when a reply follows the card', () => {
    const items: TurnItem[] = [
      { kind: 'single', msg: { role: 'tool', content: '🔧 Running: shell', ts: '1' }, idx: 0 },
      { kind: 'single', msg: { role: 'assistant', content: 'Here is the full answer to your question, with every detail the user asked for.', ts: '2' }, idx: 1 },
      { kind: 'single', msg: { role: 'inject', content: '[Tool refusal — automatic recovery]\nOne or more tool calls were blocked.', ts: '3', meta: { injectKind: 'recovery' } }, idx: 2 },
      { kind: 'single', msg: { role: 'tool', content: '🔧 Running: shell', ts: '4' }, idx: 3 },
      { kind: 'single', msg: { role: 'assistant', content: 'A note on the blocked command: it was an over-block and changes nothing above.', ts: '5' }, idx: 4 },
    ]
    const { container } = render(<TurnBlock turn={makeTurn(items)} renderItem={renderItem} collapseAll={true} />)
    expect(isFolded(container, 1)).toBe(false)
    expect(isFolded(container, 2)).toBe(false)
    expect(isFolded(container, 4)).toBe(false)
    expect(isFolded(container, 0)).toBe(true)
    expect(isFolded(container, 3)).toBe(true)
    expect(screen.getByRole('button', { name: /Worked through 2 steps/ })).toBeInTheDocument()
  })

  it('still folds narration that a blocked tool call followed', () => {
    const items: TurnItem[] = [
      { kind: 'single', msg: { role: 'assistant', content: 'Let me check the deployment logs to see why the canary failed.', ts: '1' }, idx: 0 },
      { kind: 'single', msg: { role: 'tool', content: '🔧 Running: shell', ts: '2' }, idx: 1 },
      { kind: 'single', msg: { role: 'inject', content: '[Tool blocked — reason sent to the agent]\nBlocked by security policy.', ts: '3', meta: {} }, idx: 2 },
      { kind: 'single', msg: { role: 'inject', content: '[Tool refusal — automatic recovery]\nOne or more tool calls were blocked.', ts: '4', meta: { injectKind: 'recovery' } }, idx: 3 },
      { kind: 'single', msg: { role: 'assistant', content: 'Read the logs through an allowed command instead; the error is a stale signing key.', ts: '5' }, idx: 4 },
    ]
    const { container } = render(<TurnBlock turn={makeTurn(items)} renderItem={renderItem} collapseAll={true} />)
    expect(isFolded(container, 0)).toBe(true)
    expect(isFolded(container, 3)).toBe(true)
    expect(isFolded(container, 4)).toBe(false)
  })

  it('does not apply to other recovery kinds', () => {
    const items: TurnItem[] = [
      { kind: 'single', msg: { role: 'assistant', content: 'Working through the migration now, starting with the schema and then the data.', ts: '1' }, idx: 0 },
      { kind: 'single', msg: { role: 'tool', content: '🔧 Running: shell', ts: '2' }, idx: 1 },
      { kind: 'single', msg: { role: 'inject', content: '[Stalled turn — automatic recovery]\nContinue from where you stopped.', ts: '3', meta: { injectKind: 'recovery' } }, idx: 2 },
      { kind: 'single', msg: { role: 'assistant', content: 'Finished the migration: schema and data are both moved and verified.', ts: '4' }, idx: 3 },
    ]
    const { container } = render(<TurnBlock turn={makeTurn(items)} renderItem={renderItem} collapseAll={true} />)
    expect(isFolded(container, 0)).toBe(true)
    expect(isFolded(container, 2)).toBe(true)
  })
})

/**
 * An error, a capacity retry or a cancel stamps the reply it cut short, and the
 * runner's recovery inject resumes the SAME turn, so the recovered remainder is
 * the block's conclusion. The stamped first half is the answer the reader came
 * for, not a working step: it and the recovery row stay out of the fold.
 */
describe('TurnBlock — a reply cut short and resumed', () => {
  const renderItem = (it: TurnItem, i: number) => <div data-testid={`item-${i}`}>{it.kind === 'single' ? it.msg.content : 'group'}</div>
  const isFolded = isFoldedRow
  const stamped = { turn_stats: { elapsed_ms: 9100, credits: 0.14, model: 'm' } }
  const recovery = (ts: string): TurnItem['msg'] => ({ role: 'inject', content: '[Interrupted turn — automatic recovery]\nContinue from where it stopped.', ts, meta: { injectKind: 'recovery' } })

  it('keeps the cut reply and the recovery row visible above the resumed half', () => {
    const items: TurnItem[] = [
      { kind: 'single', msg: { role: 'tool', content: '🔧 Running: shell', ts: '1' }, idx: 0 },
      { kind: 'single', msg: { role: 'assistant', content: 'Both stacks build clean. The first one is faster on a cold start, but it pins an older bundler and', ts: '2', meta: stamped }, idx: 1 },
      { kind: 'single', msg: { role: 'error', content: '⟳ Connection unstable — resuming…', ts: '3', meta: { kind: 'transient_retry' } }, idx: 2 },
      { kind: 'single', msg: recovery('4'), idx: 3 },
      { kind: 'single', msg: { role: 'assistant', content: 'The second stack keeps its lint config and tests in one place. Recommendation: the second stack.', ts: '5', meta: stamped }, idx: 4 },
    ]
    const { container } = render(<TurnBlock turn={makeTurn(items)} renderItem={renderItem} collapseAll={true} />)
    expect(isFolded(container, 1)).toBe(false)
    expect(isFolded(container, 2)).toBe(false)
    expect(isFolded(container, 3)).toBe(false)
    expect(isFolded(container, 4)).toBe(false)
    expect(isFolded(container, 0)).toBe(true)
    expect(screen.getByRole('button', { name: /Worked through 1 step$/ })).toBeInTheDocument()
  })

  it('passes over a system notice and another writer\'s envelope between the two', () => {
    const items: TurnItem[] = [
      { kind: 'single', msg: { role: 'tool', content: '🔧 Running: shell', ts: '1' }, idx: 0 },
      { kind: 'single', msg: { role: 'assistant', content: 'Both stacks build clean. The first one is faster on a cold start, but it pins an older bundler and', ts: '2', meta: stamped }, idx: 1 },
      { kind: 'single', msg: { role: 'assistant', content: '[Subagent completion event]\nAgent `c9d0e1f2` (kirocrew) completed ✅\nTask: measure', ts: '3', meta: { subagentCompletion: {} } }, idx: 2 },
      { kind: 'single', msg: { role: 'assistant', content: 'Context compacted', ts: '4', kind: 'compaction' }, idx: 3 },
      { kind: 'single', msg: recovery('5'), idx: 4 },
      { kind: 'single', msg: { role: 'assistant', content: 'The second stack keeps its lint config and tests in one place. Recommendation: the second stack.', ts: '6', meta: stamped }, idx: 5 },
    ]
    const { container } = render(<TurnBlock turn={makeTurn(items)} renderItem={renderItem} collapseAll={true} />)
    expect(isFolded(container, 1)).toBe(false)
    expect(isFolded(container, 4)).toBe(false)
    expect(isFolded(container, 0)).toBe(true)
  })

  it('still folds stamped text that a tool call followed', () => {
    const items: TurnItem[] = [
      { kind: 'single', msg: { role: 'assistant', content: 'Let me check the deployment logs to see why the canary failed before I answer.', ts: '1', meta: stamped }, idx: 0 },
      { kind: 'single', msg: { role: 'tool', content: '🔧 Running: shell', ts: '2' }, idx: 1 },
      { kind: 'single', msg: { role: 'error', content: '⟳ Tool appeared stalled — recovering…', ts: '3', meta: { kind: 'transient_retry' } }, idx: 2 },
      { kind: 'single', msg: recovery('4'), idx: 3 },
      { kind: 'single', msg: { role: 'assistant', content: 'The canary failed on a stale signing key; rotating it fixes the deploy.', ts: '5', meta: stamped }, idx: 4 },
    ]
    const { container } = render(<TurnBlock turn={makeTurn(items)} renderItem={renderItem} collapseAll={true} />)
    expect(isFolded(container, 0)).toBe(true)
    expect(isFolded(container, 3)).toBe(true)
    expect(isFolded(container, 4)).toBe(false)
  })

  it('folds a cut reply that carries no stamp, as before', () => {
    const items: TurnItem[] = [
      { kind: 'single', msg: { role: 'tool', content: '🔧 Running: shell', ts: '1' }, idx: 0 },
      { kind: 'single', msg: { role: 'assistant', content: 'Both stacks build clean. The first one is faster on a cold start, but it pins an older bundler and', ts: '2' }, idx: 1 },
      { kind: 'single', msg: recovery('3'), idx: 2 },
      { kind: 'single', msg: { role: 'assistant', content: 'The second stack keeps its lint config and tests in one place. Recommendation: the second stack.', ts: '4', meta: stamped }, idx: 3 },
    ]
    const { container } = render(<TurnBlock turn={makeTurn(items)} renderItem={renderItem} collapseAll={true} />)
    expect(isFolded(container, 1)).toBe(true)
    expect(isFolded(container, 2)).toBe(true)
    expect(isFolded(container, 3)).toBe(false)
  })

  const synthesis = (ts: string): TurnItem['msg'] => ({ role: 'inject', content: '[SYSTEM] Sub-agent synthesis: both profiles are in; write the comparison.', ts, meta: { injectKind: 'synthesis' } })

  // The grouper opens a synthesis answer's turn on the synthesis row, so once
  // the two halves are pinned that row would be the one step left to fold: a
  // "Worked through 1 step" toggle hiding the wave's card, where `main` shows it.
  it('keeps the synthesis row that led the cut reply with it, leaving nothing to fold', () => {
    const items: TurnItem[] = [
      { kind: 'single', msg: synthesis('1'), idx: 0 },
      { kind: 'single', msg: { role: 'assistant', content: 'Both stacks build clean. The first one is faster on a cold start, but it pins an older bundler and', ts: '2', meta: stamped }, idx: 1 },
      { kind: 'single', msg: { role: 'error', content: '⟳ Connection unstable — resuming…', ts: '3', meta: { kind: 'transient_retry' } }, idx: 2 },
      { kind: 'single', msg: recovery('4'), idx: 3 },
      { kind: 'single', msg: { role: 'assistant', content: 'The second stack keeps its lint config and tests in one place. Recommendation: the second stack.', ts: '5', meta: stamped }, idx: 4 },
    ]
    const { container } = render(<TurnBlock turn={makeTurn(items)} renderItem={renderItem} collapseAll={true} />)
    expect(isFolded(container, 0)).toBe(false)
    expect(isFolded(container, 1)).toBe(false)
    expect(isFolded(container, 4)).toBe(false)
    expect(screen.queryByRole('button', { name: /Worked through/ })).toBeNull()
  })

  it('still folds a synthesis row that a tool call separates from the cut reply', () => {
    const items: TurnItem[] = [
      { kind: 'single', msg: synthesis('1'), idx: 0 },
      { kind: 'single', msg: { role: 'tool', content: '🔧 Running: shell', ts: '2' }, idx: 1 },
      { kind: 'single', msg: { role: 'assistant', content: 'Both stacks build clean. The first one is faster on a cold start, but it pins an older bundler and', ts: '3', meta: stamped }, idx: 2 },
      { kind: 'single', msg: recovery('4'), idx: 3 },
      { kind: 'single', msg: { role: 'assistant', content: 'The second stack keeps its lint config and tests in one place. Recommendation: the second stack.', ts: '5', meta: stamped }, idx: 4 },
    ]
    const { container } = render(<TurnBlock turn={makeTurn(items)} renderItem={renderItem} collapseAll={true} />)
    expect(isFolded(container, 0)).toBe(true)
    expect(isFolded(container, 1)).toBe(true)
    expect(isFolded(container, 2)).toBe(false)
    expect(isFolded(container, 4)).toBe(false)
    expect(screen.getByRole('button', { name: /Worked through 2 steps$/ })).toBeInTheDocument()
  })
})

/**
 * chatSlice opens one `thinking` message per reasoning burst (one above each
 * tool step it explains, #4178). A long agentic turn therefore settles into a
 * WALL of collapsed "Thought process" rows once the interleaved tool calls
 * fold away. TurnBlock now folds every content-bearing burst of a turn into a
 * SINGLE reasoning row, anchored at the first burst's position, so the turn
 * carries one block (render-only; the store keeps the per-burst messages).
 */
describe('TurnBlock — reasoning bursts fold into one thinking row', () => {
  const think = (idx: number, content: string, clientTs: string): TurnItem => ({
    kind: 'single',
    msg: { role: 'thinking', content, cls: '', meta: { clientTs }, ts: `${idx}` },
    idx,
  })

  const revealThinking = (it: TurnItem, i: number) => (
    <div
      data-testid={`item-${i}`}
      data-role={it.kind === 'single' ? it.msg.role : 'group'}
    >
      {it.kind === 'single' ? it.msg.content : 'group'}
    </div>
  )

  it('merges every burst of a turn into one row with concatenated content', () => {
    const items: TurnItem[] = [
      think(0, 'first burst', 'a'),
      { kind: 'single', msg: { role: 'tool', content: '🔧 Running: read', ts: '1' }, idx: 1 },
      think(2, 'second burst', 'b'),
      { kind: 'single', msg: { role: 'tool', content: '🔧 Running: shell', ts: '3' }, idx: 3 },
      think(4, 'third burst', 'c'),
      { kind: 'single', msg: { role: 'assistant', content: 'Final answer.', ts: '5' }, idx: 5 },
    ]
    const { container } = render(<TurnBlock turn={makeTurn(items)} renderItem={revealThinking} />)
    // Exactly ONE thinking row, not three.
    const thinkingRows = container.querySelectorAll('[data-role="thinking"]')
    expect(thinkingRows.length).toBe(1)
    // …carrying every burst's text in order.
    const text = thinkingRows[0].textContent || ''
    expect(text).toContain('first burst')
    expect(text).toContain('second burst')
    expect(text).toContain('third burst')
    // The conclusion is still visible.
    expect(screen.getByText('Final answer.')).toBeInTheDocument()
  })

  it('a single-burst turn is left untouched (no synthetic row)', () => {
    const items: TurnItem[] = [
      think(0, 'only burst', 'a'),
      { kind: 'single', msg: { role: 'tool', content: '🔧 Running: read', ts: '1' }, idx: 1 },
      { kind: 'single', msg: { role: 'assistant', content: 'Answer.', ts: '2' }, idx: 2 },
    ]
    const { container } = render(<TurnBlock turn={makeTurn(items)} renderItem={revealThinking} />)
    const thinkingRows = container.querySelectorAll('[data-role="thinking"]')
    expect(thinkingRows.length).toBe(1)
    expect(thinkingRows[0].textContent).toBe('only burst')
  })

  it('folds while the turn is still running (live per-burst wall is prevented)', () => {
    // An incomplete turn takes TurnBlock's inline early-return path; the merge
    // must apply there too so a running turn shows ONE growing reasoning line.
    const items: TurnItem[] = [
      think(0, 'burst one', 'a'),
      { kind: 'single', msg: { role: 'tool', content: '🔧 Running: read', ts: '1' }, idx: 1 },
      think(2, 'burst two', 'b'),
    ]
    const { container } = render(<TurnBlock turn={makeTurn(items, false)} renderItem={revealThinking} />)
    const thinkingRows = container.querySelectorAll('[data-role="thinking"]')
    expect(thinkingRows.length).toBe(1)
    expect(thinkingRows[0].textContent).toContain('burst one')
    expect(thinkingRows[0].textContent).toContain('burst two')
  })

  it('skips empty placeholder thinking rows when choosing the merge anchor', () => {
    // An empty "Thinking…" placeholder must not become the merged row (it would
    // render nothing); the first CONTENT-bearing burst anchors the block.
    const items: TurnItem[] = [
      { kind: 'single', msg: { role: 'thinking', content: '', cls: '', meta: { clientTs: 'p' }, ts: '0' }, idx: 0 },
      think(1, 'real burst one', 'a'),
      { kind: 'single', msg: { role: 'tool', content: '🔧 Running: read', ts: '2' }, idx: 2 },
      think(3, 'real burst two', 'b'),
    ]
    const { container } = render(<TurnBlock turn={makeTurn(items, false)} renderItem={revealThinking} />)
    const withText = Array.from(container.querySelectorAll('[data-role="thinking"]'))
      .filter(el => (el.textContent || '').trim().length > 0)
    expect(withText.length).toBe(1)
    expect(withText[0].textContent).toContain('real burst one')
    expect(withText[0].textContent).toContain('real burst two')
  })

  it('hoists the folded reasoning to the turn TOP when bursts arrive at the tail (post-chat_done refresh)', () => {
    // On the chat_done refresh, mergePreservedThinking can park bursts that lack
    // a distinct following-tool anchor at the tail, below the answer (#4218
    // residual). The fold must render the merged reasoning ABOVE the answer
    // regardless of where the refresh left the bursts.
    const items: TurnItem[] = [
      { kind: 'single', msg: { role: 'tool', content: '🔧 Running: read', ts: '1' }, idx: 0 },
      { kind: 'single', msg: { role: 'tool', content: '🔧 Running: shell', ts: '2' }, idx: 1 },
      { kind: 'single', msg: { role: 'assistant', content: 'Conclusion first, reasoning was piled below it.', ts: '3' }, idx: 2 },
      think(3, 'tail burst one', 'a'),
      think(4, 'tail burst two', 'b'),
      think(5, 'tail burst three', 'c'),
    ]
    const { container } = render(<TurnBlock turn={makeTurn(items)} renderItem={revealThinking} />)
    // One merged reasoning row carrying every burst…
    const thinkingRows = container.querySelectorAll('[data-role="thinking"]')
    expect(thinkingRows.length).toBe(1)
    const text = thinkingRows[0].textContent || ''
    expect(text).toContain('tail burst one')
    expect(text).toContain('tail burst two')
    expect(text).toContain('tail burst three')
    // …rendered ABOVE the answer, not below it.
    const roled = Array.from(container.querySelectorAll('[data-role="thinking"], [data-role="assistant"]'))
    expect(roled[0].getAttribute('data-role')).toBe('thinking')
    expect(roled[roled.length - 1].getAttribute('data-role')).toBe('assistant')
  })

  it('hoists a SINGLE tail burst to the top too (single-burst reload)', () => {
    const items: TurnItem[] = [
      { kind: 'single', msg: { role: 'tool', content: '🔧 Running: read', ts: '1' }, idx: 0 },
      { kind: 'single', msg: { role: 'assistant', content: 'The answer, with the lone reasoning burst stranded below it.', ts: '2' }, idx: 1 },
      think(2, 'stranded burst', 'a'),
    ]
    const { container } = render(<TurnBlock turn={makeTurn(items)} renderItem={revealThinking} />)
    const thinkingRows = container.querySelectorAll('[data-role="thinking"]')
    expect(thinkingRows.length).toBe(1)
    expect(thinkingRows[0].textContent).toBe('stranded burst')
    const roled = Array.from(container.querySelectorAll('[data-role="thinking"], [data-role="assistant"]'))
    expect(roled[0].getAttribute('data-role')).toBe('thinking')
  })
})

/**
 * The default-mode collapse summary counts DISTINCT tool calls, not tool ROWS.
 * A stopped or auto-approved call produces TWO tool rows sharing one
 * tool_call_id (the visible 🔧 request pill plus a hidden ✅/🚫 completion —
 * see isHiddenTool), and counting rows told the reader "2 tool calls" for one
 * call, right above a group pill reporting calls (#9556). Rows without a
 * tool_call_id (older transcripts) still count one each.
 */
describe('TurnBlock — summary counts distinct tool calls', () => {
  const renderItem = (_it: TurnItem, i: number) => <div data-testid={`d-item-${i}`} />
  const tool = (content: string, ts: string, tid?: string): TurnItem => ({
    kind: 'single',
    msg: { role: 'tool', content, ts, ...(tid ? { meta: { tool_call_id: tid } } : {}) },
    idx: Number(ts),
  })
  const conclusion: TurnItem = {
    kind: 'single',
    msg: { role: 'assistant', content: 'Finished the work with plenty of descriptive text to be substantive.', ts: '9' },
    idx: 9,
  }

  it('a 🔧/✅ pair sharing one tool_call_id counts as ONE call', () => {
    const items = [tool('🔧 Running: read_me', '1', 'tc-1'), tool('✅ read_me', '2', 'tc-1'), conclusion]
    render(<TurnBlock turn={makeTurn(items)} renderItem={renderItem} />)
    expect(screen.getByText('1 tool call')).toBeInTheDocument()
  })

  it('distinct ids count separately', () => {
    const items = [
      tool('🔧 Running: read_me', '1', 'tc-1'),
      tool('✅ read_me', '2', 'tc-1'),
      tool('🔧 Running: write_it', '3', 'tc-2'),
      conclusion,
    ]
    render(<TurnBlock turn={makeTurn(items)} renderItem={renderItem} />)
    expect(screen.getByText('2 tool calls')).toBeInTheDocument()
  })

  it('rows without a tool_call_id keep counting one each', () => {
    const items = [tool('🔧 Running: a', '1'), tool('🔧 Running: b', '2'), conclusion]
    render(<TurnBlock turn={makeTurn(items)} renderItem={renderItem} />)
    expect(screen.getByText('2 tool calls')).toBeInTheDocument()
  })

  it('a LEGACY id-less 🔧/✅ pair also counts as ONE call', () => {
    // Old transcripts carry the request/result pair with no tool_call_id at
    // all. The hidden ✅ completion is not a call of its own there either.
    const items = [tool('🔧 Running: read_me', '1'), tool('✅ read_me', '2'), conclusion]
    render(<TurnBlock turn={makeTurn(items)} renderItem={renderItem} />)
    expect(screen.getByText('1 tool call')).toBeInTheDocument()
  })

  it('an id-less row beside an id pair adds one', () => {
    const items = [tool('🔧 Running: read_me', '1', 'tc-1'), tool('✅ read_me', '2', 'tc-1'), tool('🔧 Running: legacy', '3'), conclusion]
    render(<TurnBlock turn={makeTurn(items)} renderItem={renderItem} />)
    expect(screen.getByText('2 tool calls')).toBeInTheDocument()
  })
})

// #15115: the watchdog's recycle notice is an assistant-role row tagged
// `kind: 'compaction'` and lands AFTER a finished turn's answer. It must not be
// picked as the turn's conclusion, or the real answer folds into the
// "Worked through N steps" pane and the banner is the only visible output.
describe('TurnBlock — trailing recycle notice does not become the conclusion (#15115)', () => {
  const answer = 'Here is the full answer to your question, long enough to be substantive on its own.'
  const notice = '♻️ This session was recycled by the watchdog (memory limit (1950MB)). Conversation history is preserved — your next message starts a fresh process.'
  const items = (): TurnItem[] => [
    { kind: 'single', msg: { role: 'tool', content: '🔧 Running: read_me', ts: '1' }, idx: 0 },
    { kind: 'single', msg: { role: 'tool', content: '🔧 Running: shell', ts: '2' }, idx: 1 },
    { kind: 'single', msg: { role: 'assistant', content: answer, ts: '3', meta: { turn_stats: { tool_calls: 2 } } }, idx: 2 },
    { kind: 'single', msg: { role: 'assistant', content: notice, ts: '4', meta: { kind: 'compaction', notice: 'session_recycled' } }, idx: 3 },
  ]
  const renderItem = (it: TurnItem, i: number) => (
    <div data-testid={`item-${i}`}>{it.kind === 'single' ? it.msg.content : 'group'}</div>
  )
  const inFold = (el: HTMLElement) => el.closest('[data-collapsed="true"]')

  for (const collapseAll of [false, true]) {
    it(`keeps the answer visible and the notice after it (collapseAll=${collapseAll})`, () => {
      const { container } = render(
        <TurnBlock turn={makeTurn(items())} renderItem={renderItem} collapseAll={collapseAll} />
      )
      const answerEl = screen.getByTestId('item-2')
      const noticeEl = screen.getByTestId('item-3')
      expect(inFold(answerEl)).toBeNull()
      expect(inFold(noticeEl)).toBeNull()
      expect(answerEl.compareDocumentPosition(noticeEl) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
      expect(container.textContent).toContain(answer)
    })
  }
})

// #41978: a loop cycle's final report, stamped as the turn's reply, must stay
// visible when a workflow result lands after it in the same turn.
describe('TurnBlock — a row after the stamped reply does not become the conclusion', () => {
  it('keeps the final report outside the collapse-all fold', () => {
    const report = 'Cycle report: two PRs are green and one waits on review.\n\n| PR | State |\n|---|---|\n| #1 | green |\n\n| Check | Result |\n|---|---|\n| lint | pass |'
    const tools = ['gh pr view', 'gh pr checks', 'gh run view', 'gh pr view', 'gh pr checks', 'autonudge_stop']
    const grouped = groupDisplayItems([
      { role: 'nudge', content: 'Auto-nudge cycle 3', ts: '0', meta: { nudge: { cycle: 3, loop_id: 'l1' } } },
      ...tools.map((t, i) => ({ role: 'tool', content: `🔧 Running: ${t}`, ts: `t${i}` })),
      { role: 'assistant', content: report, ts: 'r', meta: { turn_stats: { elapsed_ms: 4200 } } },
      { role: 'assistant', content: '[Workflow completion event]\nWorkflow `pr-sweep` (wf_000001) → **finished**\n\nResult: swept every open PR and filed the summary.', ts: 'w', meta: { kind: 'workflow_result' } },
    ] as ChatMessage[])
    const turn = grouped.turns.find((item): item is Extract<DisplayItem, { kind: 'turn' }> => item.kind === 'turn')
    render(<TurnBlock turn={turn!} collapseAll renderItem={(item, i) => <div data-testid={`item-${i}`}>{item.kind === 'single' ? item.msg.content : 'group'}</div>} />)
    expect(screen.getByText(/Cycle report/).closest('[data-collapsed="true"]')).toBeNull()
    expect(screen.getByRole('button', { name: 'Worked through 6 steps' })).toBeInTheDocument()
  })
})

describe('TurnBlock — hidden steering reply does not become the conclusion', () => {
  it('keeps the visible reply outside the collapse-all fold', () => {
    const answer = 'The requested change is complete, and every focused check now passes cleanly.'
    const steeringOnly = '[STEERING steer-ab12: Recorded a long internal steering acknowledgement that the Bot chat does not draw.]'
    const grouped = groupDisplayItems([
      { role: 'user', content: 'Make the change', ts: '0' },
      { role: 'tool', content: '🔧 Running: edit', ts: '1' },
      { role: 'assistant', content: answer, ts: '2' },
      { role: 'assistant', content: steeringOnly, ts: '3', meta: { turn_stats: { elapsed_ms: 1200 } } },
    ] as ChatMessage[])
    const turn = grouped.turns.find((item): item is Extract<DisplayItem, { kind: 'turn' }> => item.kind === 'turn')
    expect(turn).toBeDefined()

    render(
      <TurnBlock
        turn={turn!}
        collapseAll
        renderItem={(item, i) => {
          if (item.kind === 'single' && isHiddenInvisibleAssistantRow(item.msg, { steerChip: false })) return null
          return <div data-testid={`item-${i}`}>{item.kind === 'single' ? item.msg.content : 'group'}</div>
        }}
      />,
    )

    const answerRow = screen.getByText(answer)
    expect(answerRow.closest('[data-collapsed="true"]')).toBeNull()
    expect(screen.getByRole('button', { name: 'Worked through 1 step' })).toBeInTheDocument()
  })
})

describe('TurnBlock — collapseAll folds a turn that has no conclusion', () => {
  const renderItem = (it: TurnItem, i: number) => (
    <div data-testid={`item-${i}`} data-role={it.kind === 'single' ? it.msg.role : 'group'}>
      {it.kind === 'single' ? it.msg.content : 'group'}
    </div>
  )
  const collapsed = (c: HTMLElement) => c.querySelector('[data-collapsed="true"]')
  const isFolded = (i: number) => isFoldedRow(document, i)

  it('a quiet end (nothing_to_do, no assistant text) folds every working step', () => {
    // The conclusion is what the agent handed the user at the end of the turn.
    // A quiet end hands them nothing, so there is nothing to keep out of the
    // fold: the tool rows are all working steps and all of them fold.
    const items: TurnItem[] = [
      { kind: 'single', msg: { role: 'tool', content: '🔧 Running: git status', ts: '1' }, idx: 0 },
      { kind: 'single', msg: { role: 'tool', content: '🔧 Running: gh pr checks', ts: '2' }, idx: 1 },
      { kind: 'single', msg: { role: 'tool', content: '🔧 Running: nothing_to_do', ts: '3' }, idx: 2 },
    ]
    const { container } = render(<TurnBlock turn={makeTurn(items)} renderItem={renderItem} collapseAll={true} />)
    expect(container.querySelector('button')).toBeInTheDocument()
    expect([0, 1, 2].every(isFolded)).toBe(true)
  })

  it('an error that ended the turn stays outside the fold', () => {
    const items: TurnItem[] = [
      { kind: 'single', msg: { role: 'tool', content: '🔧 Running: git status', ts: '1' }, idx: 0 },
      { kind: 'single', msg: { role: 'tool', content: '🔧 Running: pytest', ts: '2' }, idx: 1 },
      { kind: 'single', msg: { role: 'error', content: 'turn failed', ts: '3' }, idx: 2 },
    ]
    render(<TurnBlock turn={makeTurn(items)} renderItem={renderItem} collapseAll={true} />)
    expect(isFolded(0)).toBe(true)
    expect(isFolded(2)).toBe(false)
  })

  it('the work above a mid-turn steer, grouped as a turn of its own, folds the same way', () => {
    // A steer is its own display row (the pinned-prompt band pins it), so the
    // grouping closes a turn right above it: tools, maybe a reasoning burst,
    // and no answer. Same shape as the quiet end, same fold.
    const steered = groupDisplayItems([
      { role: 'user', content: 'ship it', ts: '0' },
      { role: 'thinking', content: 'first the checks', ts: '1' },
      { role: 'tool', content: '🔧 Running: git status', ts: '2' },
      { role: 'tool', content: '🔧 Running: pytest', ts: '3' },
      { role: 'user', content: 'stop at phase 2', ts: '4', meta: { steer: true, steerState: 'consumed' } },
      { role: 'assistant', content: 'Stopped at phase 2 as requested; the two files are written and the tests pass.', ts: '5' },
    ] as ChatMessage[])
    const aboveSteer = steered.turns.find((d): d is Extract<DisplayItem, { kind: 'turn' }> => d.kind === 'turn')
    expect(aboveSteer).toBeDefined()
    expect(aboveSteer!.items.map(it => it.kind === 'single' ? it.msg.content : 'group')).toEqual(['first the checks', '🔧 Running: git status', '🔧 Running: pytest'])
    render(<TurnBlock turn={aboveSteer!} renderItem={renderItem} collapseAll={true} />)
    expect([0, 1, 2].every(isFolded)).toBe(true)
  })

  it('a system notice that closed a conclusion-less turn stays outside the fold', () => {
    // A failed auto-compact, a stuck-turn or a recycle notice is an assistant
    // row the conclusion scan skips; it is the only row that says why the turn
    // has no answer, so the whole-turn fold must leave it in view.
    const items: TurnItem[] = [
      { kind: 'single', msg: { role: 'tool', content: '🔧 Running: git status', ts: '1' }, idx: 0 },
      { kind: 'single', msg: { role: 'tool', content: '🔧 Running: pytest', ts: '2' }, idx: 1 },
      { kind: 'single', msg: { role: 'assistant', content: '❌ Auto-compact failed. Run /compact to retry.', ts: '3', kind: 'compaction' }, idx: 2 },
    ]
    render(<TurnBlock turn={makeTurn(items)} renderItem={renderItem} collapseAll={true} />)
    expect(isFolded(0)).toBe(true)
    expect(isFolded(1)).toBe(true)
    expect(isFolded(2)).toBe(false)
  })

  it('a Stop card and a notice row that ended a conclusion-less turn stay outside the fold', () => {
    // The whole-turn fold takes working steps only (tool, reasoning, agent
    // text); the rows that say how the turn ended are its outcome, not its work.
    const items: TurnItem[] = [
      { kind: 'single', msg: { role: 'tool', content: '🔧 Running: git status', ts: '1' }, idx: 0 },
      { kind: 'single', msg: { role: 'tool', content: '🔧 Running: pytest', ts: '2' }, idx: 1 },
      { kind: 'single', msg: { role: 'notice', content: 'Auto-continue cancelled', ts: '3' }, idx: 2 },
      { kind: 'single', msg: { role: 'system', content: 'Stopped', ts: '4', kind: 'stop_event' }, idx: 3 },
    ]
    render(<TurnBlock turn={makeTurn(items)} renderItem={renderItem} collapseAll={true} />)
    expect(isFolded(0)).toBe(true)
    expect(isFolded(1)).toBe(true)
    expect(isFolded(2)).toBe(false)
    expect(isFolded(3)).toBe(false)
    expect(screen.getByRole('button', { name: 'Worked through 2 steps' })).toBeInTheDocument()
  })

  it('a system notice before the conclusion of an answered turn still folds, as before', () => {
    // The notice exemption belongs to the whole-turn fold only: a turn that has
    // an answer keeps folding everything before it, notices included.
    const items: TurnItem[] = [
      { kind: 'single', msg: { role: 'tool', content: '🔧 Running: git status', ts: '1' }, idx: 0 },
      { kind: 'single', msg: { role: 'assistant', content: '✅ Compacted the conversation.', ts: '2', kind: 'compaction' }, idx: 1 },
      { kind: 'single', msg: { role: 'tool', content: '🔧 Running: pytest', ts: '3' }, idx: 2 },
      { kind: 'single', msg: { role: 'assistant', content: 'All 42 tests pass and the working tree is clean, so the branch is ready.', ts: '4' }, idx: 3 },
    ]
    render(<TurnBlock turn={makeTurn(items)} renderItem={renderItem} collapseAll={true} />)
    expect(screen.getByTestId('item-1').closest('[data-collapsed="true"]')).not.toBeNull()
    expect(screen.getByTestId('item-3').closest('[data-collapsed="true"]')).toBeNull()
  })

  it('does not fold a conclusion-less turn while it is still running', () => {
    const items: TurnItem[] = [
      { kind: 'single', msg: { role: 'tool', content: '🔧 Running: git status', ts: '1' }, idx: 0 },
      { kind: 'single', msg: { role: 'tool', content: '🔧 Running: gh pr checks', ts: '2' }, idx: 1 },
    ]
    const { container } = render(<TurnBlock turn={makeTurn(items, false)} renderItem={renderItem} collapseAll={true} />)
    expect(container.querySelector('button')).toBeNull()
    expect(collapsed(container)).toBeNull()
  })
})
