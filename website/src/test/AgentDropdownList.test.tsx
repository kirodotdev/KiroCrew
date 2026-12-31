import { describe, it, expect, vi, beforeAll } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'
import { readdirSync, readFileSync } from 'node:fs'
import { join } from 'node:path'
import AgentDropdownList, { DefaultAgentRow, ManageAgentsFooter , defaultWriteFailureOf } from '../components/AgentDropdownList'
import type { AgentItem } from '../components/AgentDropdownList'

// jsdom doesn't implement scrollIntoView
beforeAll(() => {
  window.HTMLElement.prototype.scrollIntoView = vi.fn()
})

const agents: AgentItem[] = [
  { name: 'kirocrew', source: 'kirocrew', description: 'Main agent' },
  { name: 'builtin', source: 'builtin' },
]

describe('AgentDropdownList', () => {
  it('renders all agents', () => {
    render(<AgentDropdownList agents={agents} activeAgent="kirocrew" defaultAgent="kirocrew" onSelect={() => {}} />)
    expect(screen.getAllByText('kirocrew').length).toBeGreaterThan(0)
    expect(screen.getAllByText('builtin').length).toBeGreaterThan(0)
  })

  // #62953: the filter ignores a space around the words, so the mark does too.
  it.each(['build ', ' build', '\tbuild '])('marks the matched part of a name for %j', (filter) => {
    const { container } = render(<AgentDropdownList agents={[{ name: 'builder', source: 'global', selection_kind: 'template' }]} activeAgent="" defaultAgent="" onSelect={() => {}} filter={filter} />)
    expect([...container.querySelectorAll('mark')].map(m => m.textContent)).toContain('build')
  })

  it('shows "No matches" when agents list is empty', () => {
    render(<AgentDropdownList agents={[]} activeAgent="" defaultAgent="" onSelect={() => {}} />)
    expect(screen.getByText('No matches')).toBeInTheDocument()
  })

  it('calls onSelect with the agent name when clicked', () => {
    const onSelect = vi.fn()
    render(<AgentDropdownList agents={agents} activeAgent="" defaultAgent="" onSelect={onSelect} />)
    const btn = Array.from(document.querySelectorAll('button')).find(
      b => b.querySelector('.font-mono')?.textContent === 'kirocrew'
    )
    fireEvent.click(btn!)
    expect(onSelect).toHaveBeenCalledWith('kirocrew')
  })

  it('shows description when present', () => {
    render(<AgentDropdownList agents={agents} activeAgent="" defaultAgent="" onSelect={() => {}} />)
    expect(screen.getByText('Main agent')).toBeInTheDocument()
  })

  it('declares no scroll container of its own, leaving the host as the single scroll owner', () => {
    // Both hosts (ChatPage and ChatPane) wrap this list in their own
    // `overflow-y-auto max-h-[280px]` listbox. When the component also carried
    // `overflow-y-auto max-h-[300px]`, the panel showed two nested scrollbars
    // (#6375). Every option row's ancestor inside the component must stay
    // overflow-free so exactly one scrollbar — the host's — appears. Checked
    // via class AND inline style, so neither a Tailwind overflow utility nor
    // a `style={{ overflowY: 'auto' }}` can reintroduce the nested scroller.
    const { container } = render(
      <AgentDropdownList agents={agents} activeAgent="" defaultAgent="" onSelect={() => {}} />
    )
    const option = screen.getAllByRole('option')[0]
    let checked = 0
    for (let el: HTMLElement | null = option.parentElement; el && container.contains(el); el = el.parentElement) {
      checked++
      expect(el.className).not.toMatch(/overflow-(y-)?(auto|scroll)/)
      expect(el.style.overflowY).toMatch(/^(|visible)$/)
      expect(el.style.overflow).toMatch(/^(|visible)$/)
    }
    // Guard against the loop passing vacuously (e.g. rows moved into a portal).
    expect(checked).toBeGreaterThan(0)
  })

  it('shows the whole name in a narrow picker: the name wraps and the Default badge moves below', () => {
    render(<AgentDropdownList agents={agents} activeAgent="kirocrew" defaultAgent="kirocrew" onSelect={() => {}} />)
    const name = screen.getAllByText('kirocrew').find(el => el.className.includes('font-mono'))!
    expect(name.className).not.toContain('truncate')
    expect(name.className).toContain('[overflow-wrap:anywhere]')
    const row = name.parentElement!.parentElement!
    expect(row.className).toContain('flex-wrap')
    expect(row.textContent).toContain('Default')
  })

  it('draws the keyboard focus ring inside each row, so the host scroller cannot clip it', () => {
    // Rows sit flush with the host's `overflow-y-auto` edge. The global
    // `:focus-visible` outline is offset 2px OUTSIDE the box, so on the first
    // row the scroller cut its top edge off. The inset utility opts out of it.
    render(<AgentDropdownList agents={agents} activeAgent="kirocrew" defaultAgent="" onSelect={() => {}} />)
    for (const option of screen.getAllByRole('option')) {
      expect(option).toHaveClass('focus-ring-accent-inset')
    }
  })
})

describe('AgentDropdownList namespaces (member vs template)', () => {
  it('names a mate by its label alone; a template by its name', () => {
    const rows: AgentItem[] = [
      { name: 'mate', source: 'builtin', selection_kind: 'member', display_name: 'Pebble' },
      { name: 'mate', source: 'kirocrew', selection_kind: 'template', display_name: 'Ignored' },
    ]
    render(<AgentDropdownList agents={rows} activeAgent="" defaultAgent="" onSelect={() => {}} />)
    expect(screen.getByText('Pebble')).toBeInTheDocument()
    expect(screen.queryByText('Ignored')).toBeNull()
    // Only the template row reads `mate`: the crewmate's ID is not shown.
    expect(screen.getAllByText('mate')).toHaveLength(1)
  })

  const both: AgentItem[] = [
    { name: 'reviewer', source: 'kirocrew', selection_kind: 'member', description: 'My reviewer' },
    { name: 'reviewer', source: 'builtin', selection_kind: 'template', description: 'Shared template' },
    { name: 'test-writer', source: 'package', selection_kind: 'template' },
  ]

  it('groups by kind and keeps a same-name member and template as two rows', () => {
    render(<AgentDropdownList agents={both} activeAgent="" defaultAgent="" onSelect={() => {}} />)
    const groups = screen.getAllByRole('group')
    expect(groups.map(g => g.getAttribute('aria-label'))).toEqual(['Custom agents', 'Bots'])
    expect(screen.getAllByRole('option')).toHaveLength(3)
    expect(screen.getAllByText('reviewer')).toHaveLength(2)
  })

  it('drops the origin badge inside the grouped view and explains what a template pick is', () => {
    // The header already says what each row IS; a grey "package" / "kirocrew"
    // tag beside it only asks the reader to decode a second vocabulary. The
    // templates group instead carries the one fact a first-time picker needs:
    // a custom agent is a reusable agent setup.
    render(<AgentDropdownList agents={both} activeAgent="" defaultAgent="" onSelect={() => {}} />)
    expect(screen.queryByText('package')).toBeNull()
    expect(screen.queryByText('kirocrew')).toBeNull()
    expect(screen.getByText(/a reusable agent setup/i)).toBeInTheDocument()
  })

  it('drops the header and the templates hint when the list holds one kind only', () => {
    // With crewmates withheld (the default picker) the list is templates
    // only. A header then separates nothing and the hint contrasts a template
    // against a crewmate the list never shows, so both go; the accessible
    // group label stays, and the rows keep their grouped rendering (no origin
    // badge) so the flag flips nothing but the chrome.
    const templatesOnly = both.filter(a => a.selection_kind === 'template')
    render(<AgentDropdownList agents={templatesOnly} activeAgent="" defaultAgent="" onSelect={() => {}} />)
    expect(screen.getByRole('group', { name: 'Custom agents' })).toBeInTheDocument()
    expect(screen.queryByText('Custom agents')).toBeNull()
    expect(screen.queryByText(/a reusable agent setup/i)).toBeNull()
    expect(screen.queryByText('package')).toBeNull()
    expect(screen.getAllByRole('option')).toHaveLength(2)
  })

  it('keeps the origin badge on the flat, name-only list', () => {
    render(<AgentDropdownList agents={[{ name: 'x', source: 'package' }]} activeAgent="" defaultAgent="" onSelect={() => {}} />)
    expect(screen.getByText('package')).toBeInTheDocument()
  })

  it('reports the kind with the name, so the caller can send the namespace', () => {
    const onSelect = vi.fn()
    render(<AgentDropdownList agents={both} activeAgent="" defaultAgent="" onSelect={onSelect} />)
    // Templates lead the grouped list: [reviewer/template, test-writer, reviewer/member].
    const options = screen.getAllByRole('option')
    fireEvent.click(options[0])
    fireEvent.click(options[2])
    expect(onSelect).toHaveBeenNthCalledWith(1, 'reviewer', 'template')
    expect(onSelect).toHaveBeenNthCalledWith(2, 'reviewer', 'member')
  })

  it('draws the roster avatar on a mate row and none on a template row', () => {
    // A member is a crewmate with a face; a template is a definition. The same
    // CrewAvatar the roster renders (a decorative img) sits before the name on
    // member rows only, so a same-name pair is told apart at a glance.
    render(<AgentDropdownList agents={both} activeAgent="" defaultAgent="" onSelect={() => {}} />)
    const options = screen.getAllByRole('option')
    expect(options[0].querySelector('img')).toBeNull()
    expect(options[2].querySelector('img')).not.toBeNull()
  })

  it('lights up only the row in the slot\'s recorded namespace', () => {
    render(<AgentDropdownList agents={both} activeAgent="reviewer" activeKind="template" defaultAgent="" onSelect={() => {}} />)
    const selected = screen.getAllByRole('option').map(o => o.getAttribute('aria-selected'))
    expect(selected).toEqual(['true', 'false', 'false'])
  })

  it('lights the member row when the slot recorded no namespace and a member holds the name', () => {
    // A slot restored from history (or from an older gateway) carries no kind.
    // The backend resolves a bare name member-first, so the member row is
    // what actually runs; the same-name template must not read as current.
    render(<AgentDropdownList agents={both} activeAgent="reviewer" defaultAgent="" onSelect={() => {}} />)
    const selected = screen.getAllByRole('option').map(o => o.getAttribute('aria-selected'))
    expect(selected).toEqual(['false', 'false', 'true'])
  })

  it('lights the template row when the slot recorded no namespace and no member holds the name', () => {
    const templateOnly: AgentItem[] = [
      { name: 'reviewer', source: 'kirocrew', selection_kind: 'member' },
      { name: 'planner', source: 'builtin', selection_kind: 'template' },
    ]
    render(<AgentDropdownList agents={templateOnly} activeAgent="planner" defaultAgent="" onSelect={() => {}} />)
    const selected = screen.getAllByRole('option').map(o => o.getAttribute('aria-selected'))
    expect(selected).toEqual(['true', 'false'])
  })

  it('renders a flat list, with no group headers, for a name-only roster', () => {
    render(<AgentDropdownList agents={agents} activeAgent="" defaultAgent="" onSelect={() => {}} />)
    expect(screen.queryByRole('group')).not.toBeInTheDocument()
  })
})

describe('AgentDropdownList hosts own the scroll (#6375)', () => {
  // The component deliberately declares no scroll container (see the test
  // above), which moves the "exactly one scroll owner" invariant into the two
  // hosts. Pin it structurally: each render site must wrap the list in a
  // listbox that carries the overflow + max-height, or the pop-up grows
  // unbounded with no failing test.
  // vitest's cwd is website/ (the vitest config root), and import.meta.url is
  // not file-scheme under its transform, so resolve from cwd instead.
  // ChatPane's picker menus live in its owner modules, so its host text is the
  // facade joined with them.
  const chatPaneSource = () => ['ChatPane.tsx',
    'ChatPanePickerMenus.tsx',
    'ChatPaneProps.ts',
    'ChatPaneTranscript.tsx',
    'useChatPaneDraft.ts',
    'useChatPanePickers.ts',
    'useChatPaneSend.ts',
    'useChatPaneTurnControl.ts',
    'useChatPaneUploads.ts',
  ].map(f => readFileSync(join(process.cwd(), 'src', 'components', f), 'utf8')).join('\n')
  const pages = join(process.cwd(), 'src', 'pages')
  const ownerDir = join(pages, 'chat', 'page')
  // ChatPage composes owners under pages/chat/page/ (and its useChatPage* siblings), so the ChatPage row reads the page and those owners.
  const chatPageSource = () => [
    readFileSync(join(pages, 'ChatPage.tsx'), 'utf8'),
    ...readdirSync(ownerDir).filter(f => /\.tsx?$/.test(f) && !/\.test\./.test(f)).sort().map(f => readFileSync(join(ownerDir, f), 'utf8')),
    ...readdirSync(pages).filter(f => /^useChatPage\w*\.ts$/.test(f)).sort().map(f => readFileSync(join(pages, f), 'utf8')),
  ].join('\n')
  const hosts = [
    ['ChatPage', chatPageSource],
    ['ChatPane', chatPaneSource],
  ] as const

  it.each(hosts)('%s wraps the list in a scroll-owning listbox', (_name, read) => {
    const src = read()
    const sites = [...src.matchAll(/<AgentDropdownList[\s>]/g)]
    expect(sites.length).toBeGreaterThan(0)
    for (const site of sites) {
      // The wrapper opens within the few hundred chars above the render site.
      const windowBefore = src.slice(Math.max(0, site.index! - 600), site.index!)
      expect(windowBefore).toMatch(/role="listbox"[^>]*className="[^"]*overflow-y-auto[^"]*max-h-\[/)
    }
  })
})

describe('AgentDropdownList default-agent affordance', () => {
  it('labels the default agent with a Default pill instead of its source badge', () => {
    render(<AgentDropdownList agents={agents} activeAgent="" defaultAgent="kirocrew" onSelect={() => {}} />)
    expect(screen.getByText('Default')).toBeInTheDocument()
  })

  it('puts no second control inside the option rows', () => {
    // A row's one job is picking the agent for this session. A nested control had to
    // stopPropagation to keep the two apart, and its scope ("for new sessions") could
    // only live in a tooltip — the footer row states it on screen instead.
    render(<AgentDropdownList agents={agents} activeAgent="" defaultAgent="kirocrew" onSelect={() => {}} />)
    for (const option of screen.getAllByRole('option')) {
      expect(option.querySelector('[role="button"]')).toBeNull()
    }
  })

  it('explains the two same-row markers rather than relying on colour alone', () => {
    render(<AgentDropdownList agents={agents} activeAgent="kirocrew" defaultAgent="kirocrew" onSelect={() => {}} />)
    expect(screen.getByTitle('New sessions start with this custom agent')).toBeInTheDocument()
    expect(screen.getByTitle('Active in this session')).toBeInTheDocument()
  })
})

describe('DefaultAgentRow', () => {
  it('names both the agent it writes and the scope it writes it to', () => {
    // An unqualified "Set as default" reads as session-scoped in a pop-up whose other
    // job is switching the agent for this session, and a bare icon can only put the
    // scope in a tooltip.
    render(<DefaultAgentRow agentName="reviewer" isDefault={false} onSetDefault={() => {}} />)
    expect(screen.getByRole('button', { name: 'Set reviewer as the default for new sessions' })).toBeInTheDocument()
  })

  it('writes the default when activated', () => {
    const onSetDefault = vi.fn()
    render(<DefaultAgentRow agentName="reviewer" isDefault={false} onSetDefault={onSetDefault} />)
    fireEvent.click(screen.getByRole('button'))
    expect(onSetDefault).toHaveBeenCalledTimes(1)
  })

  it('reports the state as a status line, not a control, once the agent holds it', () => {
    // Clearing the default is destructive (the product ends up with none) and must not
    // hide behind the same gesture that sets one. Only the Templates page clears it, so
    // the set state is not a button at all: a disabled one still read as a switch.
    const onSetDefault = vi.fn()
    render(<DefaultAgentRow agentName="reviewer" isDefault onSetDefault={onSetDefault} />)
    // The row NAMES the agent it refers to, so the tick is never a guess about which row is meant.
    const row = screen.getByRole('status')
    expect(row).toHaveTextContent('reviewer is the default for new sessions')
    expect(screen.queryByRole('button')).toBeNull()
    fireEvent.click(row)
    expect(onSetDefault).not.toHaveBeenCalled()
  })

  it('joins the listbox roving-focus ring, the only keyboard path to it', () => {
    // `useListboxKeyboard` consumes Tab to close the pop-up, so a plain button in
    // the footer is pointer-only however correct its markup is. The hook moves real
    // focus across `[data-option],[role="option"]`, and its own wiring notes say an
    // action row must carry `data-option` + tabIndex={-1} to be reachable.
    render(<DefaultAgentRow agentName="reviewer" isDefault={false} onSetDefault={() => {}} />)
    const row = screen.getByRole('button')
    expect(row).toHaveAttribute('data-option')
    expect(row).toHaveAttribute('tabindex', '-1')
  })

  it('leaves the ring once set, so focus never stops on a dead row', () => {
    render(<DefaultAgentRow agentName="reviewer" isDefault onSetDefault={() => {}} />)
    expect(screen.getByRole('status')).not.toHaveAttribute('data-option')
    expect(document.querySelector('[data-option]')).toBeNull()
  })
})

describe('ManageAgentsFooter', () => {
  it('calls onManage when the link is activated', () => {
    const onManage = vi.fn()
    render(<ManageAgentsFooter onManage={onManage} />)
    fireEvent.click(screen.getByText('Manage bots…'))
    expect(onManage).toHaveBeenCalledTimes(1)
  })

  it('stays silent when the default-agent write succeeded', () => {
    render(<ManageAgentsFooter onManage={() => {}} />)
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  })

  it('surfaces a failed default-agent write instead of swallowing it', () => {
    // The write is fire-and-forget, so without this a rejected request looks exactly
    // like a successful one.
    render(<ManageAgentsFooter onManage={() => {}} error />)
    expect(screen.getByRole('alert')).toHaveTextContent('Could not change the default custom agent')
  })

  it('says what to do when the server gives a reason', () => {
    // Each reason code the route answers becomes one line naming the next step;
    // an unknown code keeps the plain failure.
    const { rerender } = render(<ManageAgentsFooter onManage={() => {}} error={{ code: 'default_template_not_installed', name: 'atlas' }} />)
    expect(screen.getByRole('alert')).toHaveTextContent('atlas is not an installed custom agent. Install it, then try again.')
    rerender(<ManageAgentsFooter onManage={() => {}} error={{ code: 'default_template_overlaid', name: 'atlas' }} />)
    expect(screen.getByRole('alert')).toHaveTextContent('your local settings file (config.local.json) sets it. Change it there.')
    rerender(<ManageAgentsFooter onManage={() => {}} error={{ code: 'stale_binding', name: 'atlas' }} />)
    expect(screen.getByRole('alert')).toHaveTextContent('atlas changed just now. Reload, then try again.')
    rerender(<ManageAgentsFooter onManage={() => {}} error={{ code: 'something_else', name: 'atlas' }} />)
    expect(screen.getByRole('alert')).toHaveTextContent(/^Could not change the default custom agent/)
  })

  it('reads the reason code out of a rejected write', () => {
    expect(defaultWriteFailureOf({ body: JSON.stringify({ code: 'stale_binding' }) }, 'atlas')).toEqual({ code: 'stale_binding', name: 'atlas' })
    expect(defaultWriteFailureOf({ body: 'not json' }, 'atlas')).toEqual({ name: 'atlas' })
    expect(defaultWriteFailureOf(new Error('boom'), 'atlas')).toEqual({ name: 'atlas' })
  })
})
