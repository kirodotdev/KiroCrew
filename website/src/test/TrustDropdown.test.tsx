import { describe, it, expect, vi, afterEach } from 'vitest'

vi.mock("@radix-ui/react-dropdown-menu", async () => await import("./__mocks__/@radix-ui/react-dropdown-menu"))

import { render, screen, fireEvent, cleanup } from '@testing-library/react'
import TrustDropdown, { TrustUnavailable } from '../components/TrustDropdown'
import { rowLabel, passConfirmDeadTime } from './approvalCardFixtures'
import { fmtTime } from '../i18n/format'
import { COMMAND_WRAP } from '../components/chat-input/CuedScrollBox'
// `/all` for the ja/ko/de/zh-CN catalogs: `../i18n` registers English only.
import { i18next } from '../i18n/all'

const btnClass = 'px-2 py-1 rounded text-sm'

afterEach(async () => {
  await i18next.changeLanguage('en')
})

describe('TrustDropdown', () => {
  it('renders closed by default', () => {
    render(<TrustDropdown fullCommand="ls /tmp" baseCommand="ls" isShell className={btnClass} onAction={() => {}} />)
    expect(screen.getByText('Trust')).toBeInTheDocument()
    expect(screen.queryByText(/Trust all tools/)).not.toBeInTheDocument()
  })

  it('opens on button click', () => {
    render(<TrustDropdown fullCommand="ls /tmp" baseCommand="ls" isShell className={btnClass} onAction={() => {}} />)
    fireEvent.click(screen.getByText('Trust'))
    expect(screen.getByText('Trust all tools for this session')).toBeInTheDocument()
  })

  it('shows 3 options for shell command', () => {
    render(<TrustDropdown fullCommand="ls /tmp" baseCommand="ls" isShell className={btnClass} onAction={() => {}} />)
    fireEvent.click(screen.getByText('Trust'))
    const buttons = screen.getAllByRole('menuitem')
    const texts = buttons.map(b => b.textContent)
    expect(texts.some(t => t?.includes('ls /tmp'))).toBe(true)
    expect(texts.some(t => t?.includes('ls') && t?.includes('commands'))).toBe(true)
    expect(screen.getByText('Trust all tools for this session')).toBeInTheDocument()
  })

  // The exact-command option is the one the user is most likely to misread: it
  // grants an exact-string match, so a label that renders two different commands
  // identically asks for consent to something unreadable.
  it('does not render two long commands with the same label', () => {
    const shot = (cmd: string) => {
      const { unmount } = render(
        <TrustDropdown fullCommand={cmd} baseCommand="gh" isShell className={btnClass} onAction={() => {}} />,
      )
      fireEvent.click(screen.getByText('Trust'))
      const label = screen.getAllByRole('menuitem')[0].textContent ?? ''
      unmount()
      return label
    }
    const config = shot('gh api repos/owner/some-repository/contents/config.json --jq .sha')
    const secrets = shot('gh api repos/owner/some-repository/contents/secrets.json --jq .sha')
    expect(config).not.toBe(secrets)
  })

  it('carries the untruncated command as a tooltip so nothing is hidden', () => {
    const cmd = 'gh api repos/owner/some-repository/contents/a/very/long/path/to/a/file.json'
    render(<TrustDropdown fullCommand={cmd} baseCommand="gh" isShell className={btnClass} onAction={() => {}} />)
    fireEvent.click(screen.getByText('Trust'))
    expect(screen.getAllByRole('menuitem')[0].querySelector(`[title="${cmd}"]`)).not.toBeNull()
  })

  it('grants the untruncated command, never the shortened label', () => {
    const cmd = 'gh pr view 42 --repo owner/some-repository --json title,body,comments'
    const onAction = vi.fn()
    render(<TrustDropdown fullCommand={cmd} baseCommand="gh" isShell className={btnClass} onAction={onAction} />)
    fireEvent.click(screen.getByText('Trust'))
    fireEvent.click(screen.getAllByRole('menuitem')[0])
    expect(onAction).toHaveBeenCalledWith('trust_command', cmd)
  })

  // A command ending in a straight quote must appear ONCE, with no catalog
  // delimiter doubling it — the same character the catalog used to open/close
  // the operand (issue #12371).
  it('renders a command ending in a quote with no catalog-quote doubling', () => {
    const cmd = 'grep -r "two  spaces" /path --include="*.tsx"'
    render(<TrustDropdown fullCommand={cmd} baseCommand="grep" isShell className={btnClass} onAction={() => {}} />)
    fireEvent.click(screen.getByText('Trust'))
    const commandItem = screen.getAllByRole('menuitem')[0]
    // The command appears verbatim exactly once in the label text.
    const text = commandItem.textContent ?? ''
    const occurrences = text.split(cmd).length - 1
    expect(occurrences).toBe(1)
    // The text ends with the command verbatim — no catalog delimiter was
    // appended after the command's own closing quote.
    expect(text.endsWith(cmd)).toBe(true)
  })

  it('shows tag- and placeholder-shaped command text verbatim in its chips (#22834)', () => {
    const cmd = 'echo <i>x</i> <mono>y</mono> {{cmd}}'
    render(<TrustDropdown fullCommand={cmd} baseCommand="<i>echo</i>" isShell className={btnClass} onAction={() => {}} />)
    fireEvent.click(screen.getByText('Trust'))
    const [commandItem, baseItem] = screen.getAllByRole('menuitem')
    expect(commandItem.querySelector('i')).toBeNull()
    expect(commandItem.querySelector('.font-mono')!.textContent).toBe(cmd)
    expect(baseItem.querySelector('i')).toBeNull()
    expect(baseItem.querySelector('.font-mono')!.textContent).toBe('<i>echo</i>')
  })

  // Each locale orders the sentence around the operand differently — Japanese
  // puts it first, German suffixes the base with a hyphen. A fragment pair can
  // only express the English order, so what these pin is that the operand is
  // interpolated INTO the sentence and still renders monospaced.
  it.each([
    ['ja', 'ls /tmpを信頼', 'ls コマンドをすべて信頼'],
    ['ko', 'ls /tmp 신뢰', 'ls 명령 모두 신뢰'],
    ['de', 'ls /tmp vertrauen', 'Allen ls-Befehlen vertrauen'],
    ['zh-CN', '信任ls /tmp', '信任所有 ls 命令'],
  ])('places the command inside a whole translated message in %s', async (lng, cmdText, baseText) => {
    await i18next.changeLanguage(lng)
    render(<TrustDropdown fullCommand="ls /tmp" baseCommand="ls" isShell className={btnClass} onAction={() => {}} />)

    fireEvent.click(screen.getByRole('button'))
    const [commandItem, baseItem] = screen.getAllByRole('menuitem')

    expect(commandItem).toHaveTextContent(cmdText)
    expect(baseItem).toHaveTextContent(baseText)
    expect(commandItem.querySelector('.font-mono')).toHaveTextContent('ls /tmp')
    expect(baseItem.querySelector('.font-mono')).toHaveTextContent('ls')
  })

  it('shows 2 options for non-shell tool', () => {
    render(<TrustDropdown fullCommand="TaskeiGetTask" baseCommand="TaskeiGetTask" isShell={false} className={btnClass} onAction={() => {}} />)
    fireEvent.click(screen.getByText('Trust'))
    expect(screen.getByText(/TaskeiGetTask/)).toBeInTheDocument()
    expect(screen.getByText('Trust all tools for this session')).toBeInTheDocument()
    expect(screen.queryByText(/commands/)).not.toBeInTheDocument()
  })

  it('calls onAction with trust_command and pattern', () => {
    const onAction = vi.fn()
    render(<TrustDropdown fullCommand="ls /tmp" baseCommand="ls" isShell className={btnClass} onAction={onAction} />)
    fireEvent.click(screen.getByText('Trust'))
    const buttons = screen.getAllByRole('menuitem')
    const cmdBtn = buttons.find(b => b.textContent?.includes('ls /tmp'))!
    fireEvent.click(cmdBtn)
    expect(onAction).toHaveBeenCalledWith('trust_command', 'ls /tmp')
  })

  it('calls onAction with trust_base and glob pattern', () => {
    const onAction = vi.fn()
    render(<TrustDropdown fullCommand="ls /tmp" baseCommand="ls" isShell className={btnClass} onAction={onAction} />)
    fireEvent.click(screen.getByText('Trust'))
    const buttons = screen.getAllByRole('menuitem')
    const baseBtn = buttons.find(b => b.textContent?.includes('commands'))!
    fireEvent.click(baseBtn)
    expect(onAction).toHaveBeenCalledWith('trust_base', 'ls *')
  })

  it('calls onAction with trust for entire tool', () => {
    const onAction = vi.fn()
    render(<TrustDropdown fullCommand="ls /tmp" baseCommand="ls" isShell className={btnClass} onAction={onAction} />)
    fireEvent.click(screen.getByText('Trust'))
    fireEvent.click(screen.getByText('Trust all tools for this session'))
    expect(onAction).toHaveBeenCalledWith('trust')
  })

  // The channels surface's `trust` decision is channel-wide and persisted, so
  // it overrides the session-scoped default label with one naming the real
  // grant. These pin both sides: the override renders, and the default is
  // untouched when the prop is absent.
  describe('trustAllLabelKey override', () => {
    const channelKey = 'components.trustDropdown.trust_all_tools_channel'
    const channelLabel = 'Trust all tools in this channel — persists across restarts'

    it('renders the channel-scoped label instead of the default', () => {
      render(<TrustDropdown fullCommand="ls /tmp" baseCommand="ls" isShell trustAllLabelKey={channelKey} className={btnClass} onAction={() => {}} />)
      fireEvent.click(screen.getByText('Trust'))
      expect(screen.getByText(channelLabel)).toBeInTheDocument()
      // Exact-string match: the default label must not render alongside.
      expect(screen.queryByText('Trust all tools for this session')).not.toBeInTheDocument()
    })

    it('keeps the default label when the prop is absent', () => {
      render(<TrustDropdown fullCommand="ls /tmp" baseCommand="ls" isShell className={btnClass} onAction={() => {}} />)
      fireEvent.click(screen.getByText('Trust'))
      expect(screen.getByText('Trust all tools for this session')).toBeInTheDocument()
      expect(screen.queryByText(channelLabel)).not.toBeInTheDocument()
    })

    it('still emits the plain trust action under the override', () => {
      const onAction = vi.fn()
      render(<TrustDropdown fullCommand="ls /tmp" baseCommand="ls" isShell trustAllLabelKey={channelKey} className={btnClass} onAction={onAction} />)
      fireEvent.click(screen.getByText('Trust'))
      fireEvent.click(screen.getByText(channelLabel))
      expect(onAction).toHaveBeenCalledWith('trust')
    })

    it('resolves the override key through the active locale', async () => {
      await i18next.changeLanguage('zh-CN')
      render(<TrustDropdown fullCommand="ls /tmp" baseCommand="ls" isShell trustAllLabelKey={channelKey} className={btnClass} onAction={() => {}} />)
      fireEvent.click(screen.getByRole('button'))
      expect(screen.getByText('信任此频道中的所有工具 — 重启后仍然有效')).toBeInTheDocument()
    })

    // The shipped channels surface passes both props: no command tiers, and the
    // remaining tier labelled with its real scope. Pinning the combination
    // catches either prop silently disabling the other.
    it('labels the sole remaining tier when the surface has no command', () => {
      const onAction = vi.fn()
      render(<TrustDropdown fullCommand="Researcher" baseCommand="Researcher" isShell={false} hasCommand={false} trustAllLabelKey={channelKey} className={btnClass} onAction={onAction} />)
      // One tier means no menu: the trigger IS the tier, so its own label
      // carries the scope and there is nothing to open.
      expect(screen.queryByText('Trust')).not.toBeInTheDocument()
      const only = screen.getByRole('button', { name: channelLabel })
      fireEvent.click(only)
      expect(onAction).toHaveBeenCalledWith('trust')
    })
  })

  it('disables button when disabled prop is true', () => {
    render(<TrustDropdown fullCommand="ls /tmp" baseCommand="ls" isShell disabled className={btnClass} onAction={() => {}} />)
    expect(screen.getByText('Trust').closest('button')).toBeDisabled()
  })

  // #4700. The exact-command tier grants an exact-STRING match, so its label is
  // not a description of the scope -- it IS the scope. Any elision leaves a cut
  // for a difference to hide inside, and the `title` attribute that used to
  // carry the rest never fires without a pointer, so on a phone the shortened
  // label was the whole basis for the grant. These pin the row rendering the
  // command WHOLE, at any length.
  describe('the exact-command label is the whole command', () => {
    // Longer than the 256-char elision budget, and made of realistic path
    // segments rather than a blob, so what is on screen is what a user would
    // actually be asked to trust.
    const overBudget = `find ${'/very/long/path/segment'.repeat(12)} -name "*.tsx" -exec grep -l something`

    const openWith = (cmd: string) => {
      render(<TrustDropdown fullCommand={cmd} baseCommand="find" isShell className={btnClass} onAction={() => {}} />)
      fireEvent.click(screen.getByText('Trust'))
      return screen.getAllByRole('menuitem')
    }

    it('renders past the budget with no elision at all', () => {
      expect(overBudget.length).toBeGreaterThan(256)
      const [exact] = openWith(overBudget)
      expect(exact.querySelector('.font-mono')?.textContent).toBe(overBudget)
      expect(exact.textContent).not.toContain('…')
    })

    // The residual collision the middle-ellipsis left behind: two commands that
    // share a head AND a tail and differ only in the middle. With no cut there
    // is nowhere for the difference to hide.
    it('tells apart two long commands that differ only in the middle', () => {
      const head = `gh api repos/owner/some-repository/contents/${'nested/'.repeat(24)}`
      const tail = `${'deeper/'.repeat(18)}secrets.json --jq .sha`
      const prod = `${head}production/${tail}`
      const dev = `${head}developing/${tail}`
      expect(prod.length).toBeGreaterThan(256)

      const [exactProd] = openWith(prod)
      const prodLabel = exactProd.textContent
      cleanup()
      const [exactDev] = openWith(dev)
      expect(exactDev.textContent).not.toBe(prodLabel)
    })

    // The row's accessible name is its own text content, so the full command
    // reaches a screen reader with no `aria-label` duplicating the visible
    // label -- a duplicate is what drifts out of sync and breaks "label in
    // name" (WCAG 2.5.3). The chip's background boundary is visual-only;
    // the accessible boundary is the verbatim command text inside the name.
    it('carries the whole command in the row accessible name', () => {
      const [exact] = openWith(overBudget)
      // Matched with a predicate, not an exact string: the accessible-name
      // algorithm inserts a space at each element boundary, so the quoted
      // monospaced span lands inside the name whole but not byte-adjacent to
      // the words around it.
      const named = screen.getByRole('menuitem', { name: (n: string) => n.includes(overBudget) })
      expect(named).toBe(exact)
    })

    // Only this row changes shape. The other two describe a FAMILY in words, so
    // the words carry the meaning and a single clipped line costs nothing.
    it('leaves the family and session rows single-line', () => {
      const [exact, base, all] = openWith(overBudget)
      // The command span wraps at its spaces and splits only a token too long
      // for the line; the words around it wrap at spaces, and nothing breaks
      // mid-word.
      expect(exact.querySelector('span')?.className).not.toContain('wrap-anywhere')
      expect(exact.querySelector('span.font-mono')?.className).toContain(COMMAND_WRAP)
      expect(exact.querySelector('span.font-mono')?.className).not.toContain('break-all')
      expect(exact.querySelector('span')?.className).not.toContain('truncate')
      expect(base.querySelector('span')?.className).toContain('truncate')
      expect(all.querySelector('span')?.className).not.toContain('break-all')
    })

    // Whitespace is part of an exact-string grant, and HTML's default
    // `white-space: normal` collapses runs of it -- the same defect as an
    // elision, one character wide: `grep "a  b" f` would render as
    // `grep "a b" f`. jsdom computes no layout, so what a unit test can pin is
    // the class that governs it; the RENDERED proof is the `spaced` scene in
    // scripts/capture-trust-command-label.mjs, which reads the label's
    // innerText back out of a real browser and fails if a run collapsed.
    it('preserves runs of whitespace, which collapse by default', () => {
      const spaced = 'grep -r "two  spaces" /path/to/dir'
      const [exact] = openWith(spaced)
      const label = exact.querySelector('span')
      expect(label?.className).toContain('whitespace-pre-wrap')
      expect(exact.querySelector('.font-mono')?.textContent).toBe(spaced)
    })

    // The helper stays as it is for its other caller (the pet card's ~240px
    // column, whose geometry is not this menu's): nothing here re-budgets it.
    it('keeps the wrapped label bounded by the menu, not by a budget', () => {
      const [exact] = openWith(overBudget)
      const label = exact.querySelector('span')
      expect(label?.className).toContain('min-w-0')
      // The pointer user keeps the tooltip: one unwrapped line, same string.
      expect(label?.getAttribute('title')).toBe(overBudget)
    })
  })

  it('closes dropdown after selecting an option', () => {
    render(<TrustDropdown fullCommand="ls /tmp" baseCommand="ls" isShell className={btnClass} onAction={() => {}} />)
    fireEvent.click(screen.getByText('Trust'))
    expect(screen.getByText('Trust all tools for this session')).toBeInTheDocument()
    fireEvent.click(screen.getByText('Trust all tools for this session'))
    expect(screen.queryByText('Trust all tools for this session')).not.toBeInTheDocument()
  })

  it('handles multi-binary baseCommand (comma-separated)', () => {
    const onAction = vi.fn()
    render(<TrustDropdown fullCommand="cat /etc/hosts | wc -l" baseCommand="cat,wc" isShell className={btnClass} onAction={onAction} />)
    fireEvent.click(screen.getByText('Trust'))
    const buttons = screen.getAllByRole('menuitem')
    const baseBtn = buttons.find(b => b.textContent?.includes('commands'))!
    expect(baseBtn.textContent).toContain('cat, wc')
    fireEvent.click(baseBtn)
    expect(onAction).toHaveBeenCalledWith('trust_base', 'cat *,wc *')
  })

  it('does not call onAction when disabled and clicked', () => {
    const onAction = vi.fn()
    render(<TrustDropdown fullCommand="ls /tmp" baseCommand="ls" isShell disabled className={btnClass} onAction={onAction} />)
    fireEvent.click(screen.getByText('Trust'))
    // Dropdown should not open when disabled
    expect(screen.queryByText('Trust all tools for this session')).not.toBeInTheDocument()
    expect(onAction).not.toHaveBeenCalled()
  })

  it('renders Reading prefix as non-shell (2 options)', () => {
    render(<TrustDropdown fullCommand="/home/user/file.txt" baseCommand="/home/user/file.txt" isShell={false} className={btnClass} onAction={() => {}} />)
    fireEvent.click(screen.getByText('Trust'))
    const buttons = screen.getAllByRole('menuitem')
    const menuButtons = buttons.filter(b => b.textContent !== 'Trust')
    expect(menuButtons.length).toBe(2) // trust_command + trust all
  })

  it('handles empty fullCommand gracefully', () => {
    const onAction = vi.fn()
    render(<TrustDropdown fullCommand="" baseCommand="" isShell={false} className={btnClass} onAction={onAction} />)
    fireEvent.click(screen.getByText('Trust'))
    fireEvent.click(screen.getByText('Trust all tools for this session'))
    expect(onAction).toHaveBeenCalledWith('trust')
  })

  it('trust_command sends exact fullCommand including spaces and flags', () => {
    const onAction = vi.fn()
    render(<TrustDropdown fullCommand="grep -r 'search term' /path/to/dir" baseCommand="grep" isShell className={btnClass} onAction={onAction} />)
    fireEvent.click(screen.getByText('Trust'))
    const buttons = screen.getAllByRole('menuitem')
    const cmdBtn = buttons.find(b => b.textContent?.includes('grep'))!
    fireEvent.click(cmdBtn)
    expect(onAction).toHaveBeenCalledWith('trust_command', "grep -r 'search term' /path/to/dir")
  })
})

// The always-allow grant has no end of its own, so its row says where it is
// turned off. A refused row grants nothing and a lone button would read the
// line as part of its name, so neither shows it.
describe('TrustDropdown always-allow undo hint', () => {
  const undo = 'Turn it off in MCP Servers.'

  it.each([false, true])('says where to turn the grant off in the menu row (timedGrants=%s)', timedGrants => {
    render(<TrustDropdown fullCommand="ls /tmp" baseCommand="ls" isShell timedGrants={timedGrants} alwaysAllowTool="@slack/post_message" className={btnClass} onAction={() => {}} />)
    fireEvent.click(screen.getByText('Trust'))
    const row = screen.getByTestId('trust-always-ref').closest('[role="menuitem"]')!
    expect(row).toHaveTextContent(undo)
  })

  it('shows no hint on a refused row', () => {
    render(<TrustDropdown fullCommand="ls /tmp" baseCommand="ls" isShell alwaysAllowRefusal="Asks every time" className={btnClass} onAction={() => {}} />)
    fireEvent.click(screen.getByText('Trust'))
    expect(screen.getByText('Asks every time')).toBeInTheDocument()
    expect(screen.queryByText(undo)).not.toBeInTheDocument()
  })

  it.each([false, true])('keeps the hint out of a lone always-allow button (timedGrants=%s)', timedGrants => {
    render(<TrustDropdown fullCommand="x" baseCommand="x" isShell={false} hasCommand={false} showTrustAll={false} timedGrants={timedGrants} alwaysAllowTool="@slack/post_message" className={btnClass} onAction={() => {}} />)
    expect(screen.getByRole('button')).not.toHaveTextContent(undo)
  })
})

describe('TrustDropdown without a command (hasCommand=false)', () => {
  // The channels surface titles its approval with an agent ROLE, not a
  // command, and its backend accepts only approved/rejected/trust — so the
  // command-scoped tiers must disappear entirely there. With one tier left
  // there is no menu at all: a lone floating item reads as a tooltip, and a
  // bare "Trust" trigger does not say whether clicking it already grants, so
  // the tier's own label goes on the control.
  it('offers only the plain session-trust action, as the control itself', () => {
    render(<TrustDropdown fullCommand="Researcher" baseCommand="Researcher" isShell={false} hasCommand={false} className={btnClass} onAction={() => {}} />)
    expect(screen.queryByText('Trust')).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Trust all tools for this session' })).toBeInTheDocument()
    expect(screen.queryByRole('menuitem')).not.toBeInTheDocument()
  })

  it('hides trust_base even when the title happens to look like a shell command', () => {
    render(<TrustDropdown fullCommand="ls /tmp" baseCommand="ls" isShell hasCommand={false} className={btnClass} onAction={() => {}} />)
    const only = screen.getByRole('button')
    expect(only.textContent).not.toContain('commands')
    expect(only.textContent).toContain('Trust all tools for this session')
  })

  it.each([false, true])('keeps the base tier alone when only it can be granted (timedGrants=%s)', timedGrants => {
    const onAction = vi.fn()
    render(<TrustDropdown fullCommand="git status && ./b.sh" baseCommand="git" isShell hasCommand={false} hasBase timedGrants={timedGrants} className={btnClass} onAction={onAction} />)
    fireEvent.click(screen.getByText('Trust'))
    const rows = screen.getAllByRole('menuitem')
    expect(rows).toHaveLength(2)
    expect(rows[0]).toHaveTextContent('git')
    fireEvent.click(rows[0])
    expect(onAction).toHaveBeenCalledWith('trust_base', 'git *')
  })

  it('emits the plain trust decision with no pattern', () => {
    const onAction = vi.fn()
    render(<TrustDropdown fullCommand="Researcher" baseCommand="Researcher" isShell={false} hasCommand={false} className={btnClass} onAction={onAction} />)
    fireEvent.click(screen.getByText('Trust all tools for this session'))
    expect(onAction).toHaveBeenCalledTimes(1)
    expect(onAction).toHaveBeenCalledWith('trust')
  })

  it('renders nothing when every tier is withheld', () => {
    // No command tiers, no reads tier, and no server proof for the session
    // tier: there is no decision this control could offer, so it must not
    // render an empty trigger the user can open onto nothing.
    const { container } = render(<TrustDropdown fullCommand="" baseCommand="" isShell={false} hasCommand={false} showTrustAll={false} className={btnClass} onAction={() => {}} />)
    expect(container.querySelector('button')).toBeNull()
  })

  it('keeps every tier when hasCommand is not passed (command-bearing surfaces)', () => {
    // Regression guard for the chat surface, which omits the prop: the
    // default must stay true so all tiers keep rendering there.
    render(<TrustDropdown fullCommand="ls /tmp" baseCommand="ls" isShell className={btnClass} onAction={() => {}} />)
    fireEvent.click(screen.getByText('Trust'))
    expect(screen.getAllByRole('menuitem')).toHaveLength(3)
  })
})

describe('TrustUnavailable', () => {
  const reason = 'Trust is not available for this request. Allow it once or reject it.'

  it('holds the Trust slot as a disabled trigger that says why no grant is offered', () => {
    render(<TrustUnavailable className={btnClass} />)
    const trust = screen.getByRole('button', { name: 'Trust' })
    expect(trust).toBeDisabled()
    expect(trust).toHaveAccessibleDescription(reason)
    // The tooltip sits on the wrapper: a disabled button gets no pointer events.
    expect(trust.parentElement).toHaveAttribute('title', reason)
    fireEvent.click(trust)
    expect(screen.queryByRole('menuitem')).not.toBeInTheDocument()
  })
})

describe('TrustDropdown accessibility', () => {
  it('dropdown items are focusable buttons', () => {
    render(<TrustDropdown fullCommand="ls /tmp" baseCommand="ls" isShell className={btnClass} onAction={() => {}} />)
    fireEvent.click(screen.getByText('Trust'))
    const buttons = screen.getAllByRole('menuitem')
    // The 3 tier options render as Radix menuitems (the trigger is a
    // separate role=button, not counted here).
    expect(buttons.length).toBeGreaterThanOrEqual(3)
  })

  it('trigger button shows chevron indicator', () => {
    const { container } = render(<TrustDropdown fullCommand="ls" baseCommand="ls" isShell className={btnClass} onAction={() => {}} />)
    // ChevronDown SVG should be present
    expect(container.querySelector('svg')).toBeInTheDocument()
  })
})

describe('TrustDropdown positioning', () => {
  it('asks Radix to open the menu above the trigger, aligned to its end edge', () => {
    // Radix places the menu (and flips it when the room runs out); the side
    // and alignment it starts from are this component's choice.
    render(<TrustDropdown fullCommand="ls /tmp" baseCommand="ls" isShell className={btnClass} onAction={() => {}} />)
    fireEvent.click(screen.getByText('Trust'))
    const menu = screen.getByRole('menu')
    expect(menu).toHaveAttribute('side', 'top')
    expect(menu).toHaveAttribute('align', 'end')
  })
})

describe('TrustDropdown timed grants', () => {
  afterEach(() => { vi.useRealTimers() })

  const rowTexts = () => screen.getAllByRole('menuitem').map(rowLabel)
  const durations = () => screen.getAllByRole('menuitemradio')
  const choose = (label: string) => fireEvent.click(durations().find(b => b.textContent?.startsWith(label))!)
  const clickRow = (text: string) => fireEvent.click(screen.getAllByRole('menuitem').find(b => rowLabel(b) === text)!)
  const timed = (extra: Partial<React.ComponentProps<typeof TrustDropdown>> = {}) => (
    <TrustDropdown fullCommand="ls /tmp" baseCommand="ls" isShell timedGrants className={btnClass} onAction={() => {}} {...extra} />
  )

  it('says the All tools grant ignores How long only where the How long row is drawn', () => {
    // With a command row, the duration choice is there, and All tools ignores it.
    const { unmount } = render(<TrustDropdown fullCommand="ls /tmp" baseCommand="ls" isShell timedGrants trustReadsLabelKey="components.chatInput.trust_reads" className={btnClass} onAction={() => {}} />)
    fireEvent.click(screen.getByText('Trust'))
    expect(screen.getByText('How long')).toBeInTheDocument()
    expect(screen.getByTestId('trust-all-caption').textContent).toBe('Always until this chat ends · ignores How long')
    unmount()
    // No command or family row, so no How long row: nothing to ignore.
    render(<TrustDropdown fullCommand="" baseCommand="" isShell={false} hasCommand={false} timedGrants trustReadsLabelKey="components.chatInput.trust_reads" className={btnClass} onAction={() => {}} />)
    fireEvent.click(screen.getByText('Trust'))
    expect(screen.queryByText('How long')).not.toBeInTheDocument()
    expect(screen.getByTestId('trust-all-caption').textContent).toBe('Always until this chat ends')
  })

  it('offers no duration choice unless the surface opts in', () => {
    render(<TrustDropdown fullCommand="ls /tmp" baseCommand="ls" isShell className={btnClass} onAction={() => {}} />)
    fireEvent.click(screen.getByText('Trust'))
    expect(screen.queryByRole('menuitemradio')).not.toBeInTheDocument()
    // The plain menu prints the command, since no card is promised to.
    expect(rowTexts().slice(0, 2)).toEqual(['Trust ls /tmp', 'Trust all ls commands'])
  })

  it('opens with one duration choice above one row per scope', () => {
    render(timed({ trustReadsLabelKey: 'components.chatInput.trust_reads' }))
    fireEvent.click(screen.getByText('Trust'))
    expect(durations().map(b => b.textContent)).toEqual(['1 hour', 'Today', 'This chat'])
    // The session is the lifetime in effect until another is chosen.
    expect(durations().map(b => b.getAttribute('aria-checked'))).toEqual(['false', 'false', 'true'])
    expect(rowTexts()).toEqual([
      'This exact command',
      'Any ls command',
      'Read-only commands',
      'All tools',
    ])
  })

  // The mockup Kyle picked (2026-12-14): the rows name only what they trust, the
  // lifetime is read once in the caption under "How long", the one scope word is
  // "this chat", a family is or-joined, and All tools sits in its own section
  // saying it ignores the choice. What each row sends is pinned by the tests below.
  it('words the menu as the mockup: one lifetime caption, "this chat", an or-joined family', () => {
    render(timed({ baseCommand: 'find,head', trustReadsLabelKey: 'components.chatInput.trust_reads' }))
    fireEvent.click(screen.getByText('Trust'))
    expect(screen.getByText('How long')).toBeInTheDocument()
    expect(durations().map(b => b.textContent)).toEqual(['1 hour', 'Today', 'This chat'])
    const ends = screen.getByTestId('trust-duration-ends')
    expect(ends.textContent).toBe('Until you close this chat, or until Kiro Crew restarts')
    expect(rowTexts()).toEqual(['This exact command', 'Any find or head command', 'Read-only commands', 'All tools'])
    // Each name in mono, the "or" in prose.
    expect([...screen.getByTestId('trust-base-scope').querySelectorAll('.font-mono')].map(n => n.textContent)).toEqual(['find', 'head'])
    expect(screen.getByTestId('trust-all-caption').textContent).toBe('Always until this chat ends · ignores How long')
    expect(screen.getByTestId('trust-session-rows').textContent).toBe('Until this chat ends')
    // The timed rows are described by the caption, so a screen reader hears the lifetime.
    const timedRows = screen.getAllByRole('menuitem').filter(r => /^(This exact command|Any )/.test(r.textContent ?? ''))
    expect(timedRows).toHaveLength(2)
    for (const row of timedRows) expect(row).toHaveAttribute('aria-describedby', ends.id)
    // No row repeats a lifetime or the old scope word.
    for (const row of screen.getAllByRole('menuitem')) expect(row.textContent).not.toMatch(/session| — |for 1 hour|until midnight/)
  })

  it('applies the chosen lifetime to the command and family rows only', () => {
    render(timed({ trustReadsLabelKey: 'components.chatInput.trust_reads' }))
    fireEvent.click(screen.getByText('Trust'))
    choose('1 hour')
    expect(rowTexts()).toEqual([
      'This exact command',
      'Any ls command',
      // No timed form of these two grants exists, so they say so.
      'Read-only commands',
      'All tools',
    ])
    // Choosing a lifetime grants nothing, so the menu is still open.
    expect(screen.getByRole('menu')).toBeInTheDocument()
  })

  it('names the clock time the hour would end in a caption under the track, not in the segment', () => {
    vi.useFakeTimers()
    vi.setSystemTime(new Date(2026, 0, 15, 22, 30, 0))
    render(timed())
    fireEvent.click(screen.getByText('Trust'))
    // The caption names when the chosen lifetime ends, for every choice.
    expect(screen.getByTestId('trust-duration-ends').textContent).toBe('Until you close this chat, or until Kiro Crew restarts')
    choose('Today')
    expect(screen.getByTestId('trust-duration-ends').textContent).toBe('Until midnight, or until Kiro Crew restarts')
    choose('1 hour')
    const ends = screen.getByTestId('trust-duration-ends')
    expect(ends.textContent).toBe(`Until ${fmtTime(new Date(2026, 0, 15, 23, 30, 0))}, or until Kiro Crew restarts`)
    // In no segment (the track itself is checked against the real Radix
    // group in ToolApprovalCard.touchModal.test.tsx).
    for (const segment of durations()) expect(segment.contains(ends)).toBe(false)
    expect(durations()[0].textContent).toBe('1 hour')
  })

  it('puts each row icon on its label\'s first line, not the middle of the command box', () => {
    render(timed())
    fireEvent.click(screen.getByText('Trust'))
    for (const row of screen.getAllByRole('menuitem').filter(r => r.querySelector('svg'))) {
      expect(row.className).toContain('items-start')
      expect(row.className).not.toMatch(/(^|\s)items-center(\s|$)/)
      expect(row.className).toContain('[&>svg]:mt-[3px]')
    }
  })

  it('wraps every command and tool ref at spaces, never mid-word', () => {
    render(timed({ fullCommand: 'find /Users/dev -maxdepth 4 | head', alwaysAllowTool: '@slack/post_message', pendingCall: { command: 'find /Users/dev -maxdepth 4 | head', input: '{"cwd":"/tmp"}' } }))
    fireEvent.click(screen.getByText('Trust'))
    const boxes = [
      screen.getByTestId('trust-command-full'),
      screen.getByTestId('trust-always-ref'),
      screen.getByTestId('trust-pending-call-text'),
    ]
    for (const box of boxes) {
      expect(box.className).toContain(COMMAND_WRAP)
      expect(box.className).not.toContain('break-all')
    }
    // Each token is one box, so a flag never wraps away from its dash, and
    // the text is still the command exactly, spaces included.
    const command = screen.getByTestId('trust-command-full')
    expect([...command.querySelectorAll('[data-token]')].map(t => t.textContent)).toEqual(['find', '/Users/dev', '-maxdepth', '4', '|', 'head'])
    expect(command.textContent).toBe('find /Users/dev -maxdepth 4 | head')
  })

  it('keeps a command\'s own spacing when it splits it into tokens', () => {
    render(timed({ fullCommand: 'grep "a  b"\tf\n  -n' }))
    fireEvent.click(screen.getByText('Trust'))
    expect(screen.getByTestId('trust-command-full').textContent).toBe('grep "a  b"\tf\n  -n')
  })

  it('prints the whole command in the exact-command row, in its own box', () => {
    // An exact-string grant: the string is read where it is chosen.
    render(timed({ fullCommand: 'ls /tmp/a-rather-long-path' }))
    fireEvent.click(screen.getByText('Trust'))
    const row = screen.getAllByRole('menuitem')[0]
    expect(rowLabel(row)).toBe('This exact command')
    expect(row.querySelector('[data-testid="trust-command-full"]')).toHaveTextContent('ls /tmp/a-rather-long-path')
    // Only that row: the family row names the program, not the whole string.
    expect(screen.getAllByTestId('trust-command-full')).toHaveLength(1)
  })

  it('names any tool but a shell command by the scope it grants', () => {
    render(timed({ isShell: false, commandNoun: 'call' }))
    fireEvent.click(screen.getByText('Trust'))
    expect(rowTexts()[0]).toBe('ls /tmp')
    expect(rowTexts()[0]).not.toContain('exact')
    expect(screen.getByTestId('trust-call-scope')).toBeInTheDocument()
  })

  it('keeps the lone all-tools control as wide armed as idle', () => {
    render(timed({ hasCommand: false, isShell: false }))
    const button = screen.getByRole('button', { name: 'Trust all tools until this chat ends' })
    // The other label is reserved in an attribute, never in the text.
    const reserve = () => button.querySelector('[data-reserve]')!.getAttribute('data-reserve')
    expect(reserve()).toBe('Click again to confirm — every tool runs without asking')
    fireEvent.click(button)
    expect(button).toHaveTextContent(/^Click again to confirm — every tool runs without asking$/)
    expect(reserve()).toBe('Trust all tools until this chat ends')
  })

  it('sends an hour as ttlSeconds on the command row', () => {
    // The row sends the seconds left to the end chosen a moment ago: a frozen
    // clock keeps that the whole hour, however slowly the test runs.
    vi.useFakeTimers({ toFake: ['Date'] })
    vi.setSystemTime(new Date(2026, 0, 15, 10, 0, 0))
    const onAction = vi.fn()
    render(timed({ onAction }))
    fireEvent.click(screen.getByText('Trust'))
    choose('1 hour')
    clickRow('This exact command')
    expect(onAction).toHaveBeenCalledWith('trust_command', 'ls /tmp', 3600)
  })

  it('sends the time left to the end the caption stated, however long the menu stayed open', () => {
    vi.useFakeTimers()
    vi.setSystemTime(new Date(2026, 0, 15, 22, 30, 0))
    const onAction = vi.fn()
    render(timed({ onAction }))
    fireEvent.click(screen.getByText('Trust'))
    choose('1 hour')
    expect(screen.getByTestId('trust-duration-ends').textContent).toBe(`Until ${fmtTime(new Date(2026, 0, 15, 23, 30, 0))}, or until Kiro Crew restarts`)
    // Twenty minutes reading the command: the grant still ends at 23:30.
    vi.setSystemTime(new Date(2026, 0, 15, 22, 50, 0))
    clickRow('This exact command')
    expect(onAction).toHaveBeenCalledWith('trust_command', 'ls /tmp', 40 * 60)
  })

  it('names the clock time for Today when the one-day ceiling ends it before midnight', () => {
    // 00:30 on a fall-back day in New York: midnight is 24.5 hours away, the
    // grant is capped at 24, so it ends at 23:30 and the caption must say so.
    const prevTz = process.env.TZ
    process.env.TZ = 'America/New_York'
    try {
      vi.useFakeTimers()
      vi.setSystemTime(new Date(2026, 10, 1, 0, 30, 0))
      const onAction = vi.fn()
      render(timed({ onAction }))
      fireEvent.click(screen.getByText('Trust'))
      choose('Today')
      expect(screen.getByTestId('trust-duration-ends').textContent).toBe(`Until ${fmtTime(new Date(2026, 10, 1, 23, 30, 0))}, or until Kiro Crew restarts`)
      clickRow('This exact command')
      expect(onAction).toHaveBeenCalledWith('trust_command', 'ls /tmp', 24 * 60 * 60)
    } finally {
      process.env.TZ = prevTz
    }
  })

  it('grants nothing for a lifetime that ran out while the menu was open, and takes it afresh', () => {
    vi.useFakeTimers()
    vi.setSystemTime(new Date(2026, 0, 15, 23, 50, 0))
    const onAction = vi.fn()
    render(timed({ onAction }))
    fireEvent.click(screen.getByText('Trust'))
    choose('Today')
    // Midnight passes before the pick: "Today" chose the day that has ended.
    vi.setSystemTime(new Date(2026, 0, 16, 0, 10, 0))
    clickRow('Any ls command')
    expect(onAction).not.toHaveBeenCalled()
    expect(screen.getByRole('menu')).toBeInTheDocument()
    // A second pick grants until the new midnight, the one the caption now means.
    clickRow('Any ls command')
    expect(onAction).toHaveBeenCalledWith('trust_base', 'ls *', 23 * 3600 + 50 * 60)
  })

  it('sends the seconds left until local midnight on the family row', () => {
    vi.useFakeTimers()
    vi.setSystemTime(new Date(2026, 0, 15, 22, 30, 0))
    const onAction = vi.fn()
    render(timed({ onAction }))
    fireEvent.click(screen.getByText('Trust'))
    choose('Today')
    clickRow('Any ls command')
    expect(onAction).toHaveBeenCalledWith('trust_base', 'ls *', 90 * 60)
  })

  it('keeps the session rows sending no lifetime', () => {
    const onAction = vi.fn()
    render(timed({ onAction }))
    fireEvent.click(screen.getByText('Trust'))
    clickRow('This exact command')
    expect(onAction).toHaveBeenCalledWith('trust_command', 'ls /tmp')
    fireEvent.click(screen.getByText('Trust'))
    clickRow('Any ls command')
    expect(onAction).toHaveBeenLastCalledWith('trust_base', 'ls *')
  })

  it('sends no lifetime with the read-only grant, whatever is chosen', () => {
    const onAction = vi.fn()
    render(timed({ onAction, trustReadsLabelKey: 'components.chatInput.trust_reads' }))
    fireEvent.click(screen.getByText('Trust'))
    choose('1 hour')
    clickRow('Read-only commands')
    expect(onAction).toHaveBeenCalledWith('trust_reads')
  })

  it('takes a second click for all tools, and sends no lifetime', () => {
    const onAction = vi.fn()
    render(timed({ onAction }))
    fireEvent.click(screen.getByText('Trust'))
    choose('1 hour')
    clickRow('All tools')
    // Armed, not sent: the row now says what the next click does.
    expect(onAction).not.toHaveBeenCalled()
    expect(screen.getByRole('menu')).toBeInTheDocument()
    passConfirmDeadTime()
    clickRow('Click again to confirm — every tool runs without asking')
    expect(onAction).toHaveBeenCalledTimes(1)
    expect(onAction).toHaveBeenCalledWith('trust')
  })

  it('disarms all tools when the menu closes', () => {
    const onAction = vi.fn()
    render(timed({ onAction }))
    fireEvent.click(screen.getByText('Trust'))
    clickRow('All tools')
    fireEvent.click(screen.getByText('Trust'))
    fireEvent.click(screen.getByText('Trust'))
    expect(rowTexts()).toContain('All tools')
    expect(onAction).not.toHaveBeenCalled()
  })

  it('forgets a chosen lifetime when the menu closes', () => {
    render(timed())
    fireEvent.click(screen.getByText('Trust'))
    choose('1 hour')
    fireEvent.click(screen.getByText('Trust'))
    fireEvent.click(screen.getByText('Trust'))
    expect(rowTexts()[0]).toBe('This exact command')
  })

  it('offers no duration choice when no command-scoped row is there to take one', () => {
    render(<TrustDropdown fullCommand="" baseCommand="" isShell={false} hasCommand={false} timedGrants trustReadsLabelKey="components.chatInput.trust_reads" className={btnClass} onAction={() => {}} />)
    fireEvent.click(screen.getByText('Trust'))
    expect(screen.queryByRole('menuitemradio')).not.toBeInTheDocument()
    expect(rowTexts()).toEqual(['Read-only commands', 'All tools'])
  })

  it('keeps the base tier withheld on the server word, and the all-tools tier too', () => {
    render(timed({ showTrustBase: false, showTrustAll: false }))
    fireEvent.click(screen.getByText('Trust'))
    expect(rowTexts()).toEqual(['This exact command'])
    // A lone command row still has a lifetime to choose, so it stays a menu.
    expect(durations()).toHaveLength(3)
  })

  it('a lone read-only tier is the control itself, as in the plain menu', () => {
    const onAction = vi.fn()
    render(<TrustDropdown fullCommand="" baseCommand="" isShell={false} hasCommand={false} showTrustAll={false} timedGrants trustReadsLabelKey="components.chatInput.trust_reads" className={btnClass} onAction={onAction} />)
    fireEvent.click(screen.getByRole('button', { name: 'Trust read-only commands' }))
    expect(onAction).toHaveBeenCalledWith('trust_reads')
    expect(screen.queryByRole('menu')).not.toBeInTheDocument()
  })

  it('a lone all-tools control arms on the first click and disarms on blur', () => {
    const onAction = vi.fn()
    render(<TrustDropdown fullCommand="" baseCommand="" isShell={false} hasCommand={false} timedGrants className={btnClass} onAction={onAction} />)
    const lone = screen.getByRole('button', { name: 'Trust all tools until this chat ends' })
    fireEvent.click(lone)
    expect(onAction).not.toHaveBeenCalled()
    expect(lone).toHaveTextContent('Click again to confirm — every tool runs without asking')
    fireEvent.blur(lone)
    expect(lone).toHaveTextContent('Trust all tools until this chat ends')
    fireEvent.click(lone)
    passConfirmDeadTime()
    fireEvent.click(lone)
    expect(onAction).toHaveBeenCalledTimes(1)
    expect(onAction).toHaveBeenCalledWith('trust')
  })

  // A double click (or a held Enter's repeat) is one gesture, not two decisions:
  // the confirm that lands inside CONFIRM_DEAD_TIME_MS of arming does nothing.
  // The clock is pinned from arming, so a slow worker's gap between the two
  // clicks can never pass the dead time; a confirm meant to land after it
  // moves the clock with `passConfirmDeadTime`.
  const pinClock = () => {
    vi.useFakeTimers({ toFake: ['Date'] })
    vi.setSystemTime(new Date(2026, 0, 15, 12, 0, 0))
  }
  it('a double click on the lone all-tools control sends nothing', () => {
    pinClock()
    const onAction = vi.fn()
    render(<TrustDropdown fullCommand="" baseCommand="" isShell={false} hasCommand={false} timedGrants className={btnClass} onAction={onAction} />)
    const lone = screen.getByRole('button', { name: 'Trust all tools until this chat ends' })
    fireEvent.click(lone)
    fireEvent.click(lone)
    expect(onAction).not.toHaveBeenCalled()
    expect(lone).toHaveTextContent('Click again to confirm — every tool runs without asking')
  })

  it('a double click on the timed menu\'s All tools row sends nothing and keeps the menu open', () => {
    pinClock()
    const onAction = vi.fn()
    render(timed({ onAction }))
    fireEvent.click(screen.getByText('Trust'))
    clickRow('All tools')
    clickRow('Click again to confirm — every tool runs without asking')
    expect(onAction).not.toHaveBeenCalled()
    expect(screen.getByRole('menu')).toBeInTheDocument()
  })

  it('a double click on the plain menu\'s confirming All tools row sends nothing', () => {
    pinClock()
    const onAction = vi.fn()
    render(<TrustDropdown fullCommand="ls /tmp" baseCommand="ls" isShell confirmTrustAll className={btnClass} onAction={onAction} />)
    fireEvent.click(screen.getByText('Trust'))
    const row = () => screen.getAllByRole('menuitem').find(b => /Trust all tools|Click again to confirm/.test(b.textContent ?? ''))!
    fireEvent.click(row())
    fireEvent.click(row())
    expect(onAction).not.toHaveBeenCalled()
    passConfirmDeadTime()
    fireEvent.click(row())
    expect(onAction).toHaveBeenCalledWith('trust')
  })

  it('the plain menu\'s confirming All tools row closes the menu, so a second click after the dead time sends nothing more', () => {
    // The site-trust card: only the menu button takes `disabled` while the
    // decision is in flight, so an armed row left open would send it again.
    const onAction = vi.fn()
    render(<TrustDropdown fullCommand="ls /tmp" baseCommand="ls" isShell confirmTrustAll className={btnClass} onAction={onAction} />)
    fireEvent.click(screen.getByText('Trust'))
    const row = screen.getAllByRole('menuitem').find(b => /Trust all tools|Click again to confirm/.test(b.textContent ?? ''))!
    fireEvent.click(row)
    passConfirmDeadTime()
    fireEvent.click(row)
    fireEvent.click(row)
    expect(onAction).toHaveBeenCalledTimes(1)
    expect(onAction).toHaveBeenCalledWith('trust')
    expect(screen.queryByRole('menu')).toBeNull()
  })

  it('a lone all-tools control disarms on a press outside it, where a click never focused it', () => {
    // Safari and Firefox on macOS do not focus a clicked button, so it never
    // blurs; a press anywhere else must still disarm it.
    const onAction = vi.fn()
    render(<><p>elsewhere</p><TrustDropdown fullCommand="" baseCommand="" isShell={false} hasCommand={false} timedGrants className={btnClass} onAction={onAction} /></>)
    const lone = screen.getByRole('button', { name: 'Trust all tools until this chat ends' })
    fireEvent.click(lone)
    fireEvent.pointerDown(lone)
    expect(lone).toHaveTextContent('Click again to confirm — every tool runs without asking')
    fireEvent.pointerDown(screen.getByText('elsewhere'))
    expect(lone).toHaveTextContent('Trust all tools until this chat ends')
    fireEvent.click(lone)
    expect(onAction).not.toHaveBeenCalled()
  })

  it('a lone all-tools control disarms on Escape', () => {
    const onAction = vi.fn()
    render(<TrustDropdown fullCommand="" baseCommand="" isShell={false} hasCommand={false} timedGrants className={btnClass} onAction={onAction} />)
    const lone = screen.getByRole('button', { name: 'Trust all tools until this chat ends' })
    fireEvent.click(lone)
    fireEvent.keyDown(lone, { key: 'Escape' })
    expect(lone).toHaveTextContent('Trust all tools until this chat ends')
    fireEvent.click(lone)
    expect(onAction).not.toHaveBeenCalled()
  })

  it('opens above the trigger, aligned to its end edge', () => {
    render(timed())
    fireEvent.click(screen.getByText('Trust'))
    const menu = screen.getByRole('menu')
    expect(menu).toHaveAttribute('side', 'top')
    expect(menu).toHaveAttribute('align', 'end')
  })
})
