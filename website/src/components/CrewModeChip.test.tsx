import { describe, it, expect, vi } from 'vitest'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import { act, render, screen, fireEvent, within } from '@testing-library/react'
import { CrewModeChip } from './CrewModeChip'
import { CONDUCTOR_MODE_EFFECT_EVENT } from '../lib/conductorModeEffect'
import CrewModeWelcome, { CREW_WELCOME_PLAY_SECS } from './CrewModeWelcome'

describe('CrewModeChip', () => {
  it('wears the lightning bolt, not the ghost', () => {
    render(<CrewModeChip onTurnOn={vi.fn()} />)
    const chip = screen.getByTestId('crew-mode-chip')
    expect(chip.querySelector('.lucide-zap')).not.toBeNull()
    expect(chip.querySelector('[data-testid="kiro-ghost-mark"]')).toBeNull()
  })

  it('reads off and reports it through aria-pressed', () => {
    render(<CrewModeChip onTurnOn={vi.fn()} />)
    const chip = screen.getByTestId('crew-mode-chip')
    expect(chip).toHaveAttribute('aria-pressed', 'false')
    expect(chip).toHaveAttribute('aria-label', 'Conductor mode')
  })

  it('shows only the text "Conductor mode", at every width', () => {
    render(<CrewModeChip onTurnOn={vi.fn()} />)
    const chip = screen.getByTestId('crew-mode-chip')
    expect(chip.textContent).toBe('Conductor mode')
    expect(chip.querySelector('.hidden, .sm\\:hidden, .sm\\:inline')).toBeNull()
  })

  it('says what turning it on does in its hint', () => {
    render(<CrewModeChip onTurnOn={vi.fn()} />)
    expect(screen.getByTestId('crew-mode-chip')).toHaveAttribute(
      'title',
      'Turn on conductor mode: each task runs in its own chat and reports back here.',
    )
  })

  it('has no on state and no off control', () => {
    render(<CrewModeChip onTurnOn={vi.fn()} />)
    const chip = screen.getByTestId('crew-mode-chip')
    expect(chip).not.toHaveTextContent('Conductor mode on')
    expect(chip.querySelector('svg.lucide-x')).toBeNull()
    expect(screen.queryByRole('button', { pressed: true })).toBeNull()
  })

  it('calls onTurnOn on click', () => {
    const onTurnOn = vi.fn()
    render(<CrewModeChip onTurnOn={onTurnOn} />)
    fireEvent.click(screen.getByTestId('crew-mode-chip'))
    expect(onTurnOn).toHaveBeenCalledTimes(1)
  })

  describe('the turn-on effect', () => {
    const listen = () => {
      const seen = vi.fn()
      window.addEventListener(CONDUCTOR_MODE_EFFECT_EVENT, seen)
      return { seen, stop: () => window.removeEventListener(CONDUCTOR_MODE_EFFECT_EVENT, seen) }
    }

    it('plays at once for a switch that starts on the click', () => {
      const { seen, stop } = listen()
      render(<CrewModeChip onTurnOn={() => {}} />)
      fireEvent.click(screen.getByTestId('crew-mode-chip'))
      expect(seen).toHaveBeenCalledTimes(1)
      stop()
    })

    it('waits for the confirm, and plays only when the person said yes', async () => {
      const { seen, stop } = listen()
      let answer: (ok: boolean) => void = () => {}
      render(<CrewModeChip onTurnOn={() => new Promise<boolean>(r => { answer = r })} />)
      fireEvent.click(screen.getByTestId('crew-mode-chip'))
      expect(seen).not.toHaveBeenCalled()
      await act(async () => { answer(true) })
      expect(seen).toHaveBeenCalledTimes(1)
      stop()
    })

    it('never plays when the confirm is cancelled', async () => {
      const { seen, stop } = listen()
      render(<CrewModeChip onTurnOn={() => Promise.resolve(false)} />)
      await act(async () => { fireEvent.click(screen.getByTestId('crew-mode-chip')) })
      expect(seen).not.toHaveBeenCalled()
      stop()
    })
  })

  it('cannot be pressed while disabled', () => {
    const onTurnOn = vi.fn()
    render(<CrewModeChip onTurnOn={onTurnOn} disabled />)
    const chip = screen.getByTestId('crew-mode-chip')
    expect(chip).toBeDisabled()
    fireEvent.click(chip)
    expect(onTurnOn).not.toHaveBeenCalled()
  })

  it('stays focusable while a reply runs, and ignores clicks', () => {
    const onTurnOn = vi.fn()
    render(<CrewModeChip onTurnOn={onTurnOn} busy />)
    const chip = screen.getByTestId('crew-mode-chip')
    // aria-disabled, not disabled: a keyboard still reaches it and hears its hint.
    expect(chip).not.toBeDisabled()
    expect(chip).toHaveAttribute('aria-disabled', 'true')
    // Busy reads as unavailable, never as pressed: dimmed like a disabled chip
    // (the accent edge and fill leave through crew-mode.css).
    expect(chip).toHaveClass('aria-disabled:opacity-60')
    expect(chip).toHaveClass('aria-disabled:cursor-not-allowed')
    expect(chip).toHaveAttribute('title', 'Available after the reply.')
    fireEvent.click(chip)
    expect(onTurnOn).not.toHaveBeenCalled()
  })

  it('fills the bolt only while on, so on and off differ at a glance', () => {
    const { rerender } = render(<CrewModeChip onTurnOn={vi.fn()} onTurnOff={vi.fn()} />)
    const bolt = () => screen.getByTestId('crew-mode-chip').querySelector('.lucide-zap')
    expect(bolt()).toHaveAttribute('fill', 'none')
    rerender(<CrewModeChip onTurnOn={vi.fn()} onTurnOff={vi.fn()} pressed />)
    expect(bolt()).toHaveAttribute('fill', 'currentColor')
  })

  it('is grey while off and wears the accent only while on', () => {
    const { rerender } = render(<CrewModeChip onTurnOn={vi.fn()} onTurnOff={vi.fn()} />)
    const chip = () => screen.getByTestId('crew-mode-chip')
    const bolt = () => chip().querySelector('.lucide-zap')!
    expect(chip()).toHaveClass('text-muted')
    expect(bolt()).not.toHaveClass('conductor-mode-accent')
    rerender(<CrewModeChip onTurnOn={vi.fn()} onTurnOff={vi.fn()} pressed />)
    expect(bolt()).toHaveClass('conductor-mode-accent')
  })

  it('draws no border of its own, so the glass edge is its only line', () => {
    render(<CrewModeChip onTurnOn={vi.fn()} />)
    expect(screen.getByTestId('crew-mode-chip')).toHaveClass('border', 'border-transparent')
    // A border colour in crew-mode.css would beat the utility class and draw a
    // second line beside the glass edge.
    const css = readFileSync(join(__dirname, '..', 'styles', 'crew-mode.css'), 'utf8')
    const chipRules = css.match(/[^{}]*\.crew-chip[^{}]*\{[^}]*\}/g) ?? []
    expect(chipRules.length).toBeGreaterThan(0)
    for (const rule of chipRules) expect(rule).not.toMatch(/border(-color)?\s*:/)
  })

  it('keeps the accessible name conductor mode', () => {
    render(<CrewModeChip onTurnOn={vi.fn()} />)
    expect(screen.getByRole('button', { name: 'Conductor mode', pressed: false })).toBeInTheDocument()
  })

  it('names the visible line that describes it', () => {
    render(<><CrewModeChip onTurnOn={vi.fn()} describedBy="note" /><span id="note">Available after the reply.</span></>)
    expect(screen.getByRole('button', { name: 'Conductor mode' })).toHaveAccessibleDescription('Available after the reply.')
  })

  it('fades when disabled for any other reason', () => {
    render(<CrewModeChip onTurnOn={vi.fn()} disabled />)
    expect(screen.getByTestId('crew-mode-chip')).toHaveClass('disabled:opacity-60')
  })

  describe('as the bolt alone, beside the permission button', () => {
    it('shows the bolt and no text, and keeps its name, state and hint', () => {
      render(<CrewModeChip iconOnly onTurnOn={vi.fn()} />)
      const sw = screen.getByRole('button', { name: 'Conductor mode', pressed: false })
      expect(sw.textContent).toBe('')
      expect(sw.querySelector('.lucide-zap')).not.toBeNull()
      expect(sw).toHaveAttribute('title', 'Turn on conductor mode: each task runs in its own chat and reports back here.')
    })

    it('wears the permission button\'s box, not the glass chip', () => {
      render(<CrewModeChip iconOnly onTurnOn={vi.fn()} />)
      const sw = screen.getByTestId('crew-mode-chip')
      expect(sw).toHaveClass('h-7', 'px-2', 'rounded-lg', 'bg-transparent', 'border-none', 'shrink-0', 'enabled:hover:bg-bg-hover')
      expect(sw).not.toHaveClass('crew-chip')
      expect(sw).not.toHaveClass('liquid-glass')
    })

    it('fills the bolt in the accent while on', () => {
      render(<CrewModeChip iconOnly onTurnOn={vi.fn()} onTurnOff={vi.fn()} pressed />)
      const bolt = screen.getByRole('button', { name: 'Conductor mode', pressed: true }).querySelector('.lucide-zap')
      expect(bolt).toHaveAttribute('fill', 'currentColor')
      expect(bolt).toHaveClass('conductor-mode-accent')
    })

    it('dims, drops its hover and ignores clicks while a reply runs', () => {
      const onTurnOn = vi.fn()
      render(<><CrewModeChip iconOnly onTurnOn={onTurnOn} busy describedBy="note" /><span id="note">Available after the reply.</span></>)
      const sw = screen.getByTestId('crew-mode-chip')
      expect(sw).not.toBeDisabled()
      expect(sw).toHaveAttribute('aria-disabled', 'true')
      expect(sw).toHaveClass('aria-disabled:opacity-60')
      expect(sw).not.toHaveClass('enabled:hover:bg-bg-hover')
      expect(sw).toHaveAttribute('title', 'Available after the reply.')
      expect(sw).toHaveAccessibleDescription('Available after the reply.')
      fireEvent.click(sw)
      expect(onTurnOn).not.toHaveBeenCalled()
    })
  })
})

describe('CrewModeWelcome', () => {
  it('shows the title, the slogan, the flow labels and one button, and no other words', () => {
    render(<CrewModeWelcome onOpenTaskBoard={vi.fn()} />)
    const page = screen.getByTestId('crew-mode-welcome')
    expect(within(page).getByRole('heading', { name: 'Conductor mode' })).toBeInTheDocument()
    expect(within(page).getByRole('button', { name: 'Board' })).toBeInTheDocument()
    expect(within(page).getAllByRole('button')).toHaveLength(1)
    // Every visible word on the page, in order: nothing beyond these.
    expect(page.textContent).toBe('Conductor modeYou set the goal. Your crew does the work.ProjectsSplitOwn chatsBoardNeeds youBoard')
  })

  it('reads the flow as an ordered list a screen reader can follow', () => {
    render(<CrewModeWelcome />)
    const flow = screen.getByRole('list', { name: 'How conductor mode works' })
    const steps = within(flow).getAllByRole('listitem').map(li => li.textContent)
    expect(steps).toEqual(['Projects', 'Split', 'Own chats', 'Board', 'Needs you'])
  })

  it('keeps the art and the arrows out of the accessibility tree', () => {
    render(<CrewModeWelcome />)
    const page = screen.getByTestId('crew-mode-welcome')
    expect(within(page).queryAllByRole('img')).toHaveLength(0)
    expect(within(page).getAllByTestId('kiro-ghost-mark').every(g => g.closest('[aria-hidden="true"]'))).toBe(true)
  })

  it('draws no sample board', () => {
    render(<CrewModeWelcome onOpenTaskBoard={vi.fn()} />)
    const page = screen.getByTestId('crew-mode-welcome')
    expect(within(page).queryByRole('region')).toBeNull()
    expect(within(page).queryByText('Your crew')).toBeNull()
    for (const sample of ['Example', 'Which day works for you?', 'Email']) {
      expect(page).not.toHaveTextContent(sample)
    }
  })

  it('stops moving the moment the person starts on the composer', () => {
    render(<><CrewModeWelcome /><textarea aria-label="composer" /></>)
    expect(screen.getByTestId('crew-mode-welcome')).toHaveAttribute('data-motion', 'playing')
    fireEvent.focusIn(screen.getByRole('textbox', { name: 'composer' }))
    expect(screen.getByTestId('crew-mode-welcome')).toHaveAttribute('data-motion', 'still')
  })

  it('stops moving while typing, even without a focus change', () => {
    render(<><CrewModeWelcome /><textarea aria-label="composer" /></>)
    fireEvent.input(screen.getByRole('textbox', { name: 'composer' }), { target: { value: 'a' } })
    expect(screen.getByTestId('crew-mode-welcome')).toHaveAttribute('data-motion', 'still')
  })

  it('settles on its final frame once it has played, and stays still', () => {
    vi.useFakeTimers()
    try {
      render(<CrewModeWelcome />)
      expect(screen.getByTestId('crew-mode-welcome')).toHaveAttribute('data-motion', 'playing')
      act(() => { vi.advanceTimersByTime(CREW_WELCOME_PLAY_SECS * 1000) })
      expect(screen.getByTestId('crew-mode-welcome')).toHaveAttribute('data-motion', 'still')
      act(() => { vi.advanceTimersByTime(60_000) })
      expect(screen.getByTestId('crew-mode-welcome')).toHaveAttribute('data-motion', 'still')
    } finally {
      vi.useRealTimers()
    }
  })

  it('plays its entrance once per chat: a later mount for the same chat starts on the final frame', () => {
    const first = render(<CrewModeWelcome chatKey="chat-replay" />)
    expect(screen.getByTestId('crew-mode-welcome')).toHaveAttribute('data-motion', 'playing')
    first.unmount()
    render(<CrewModeWelcome chatKey="chat-replay" />)
    expect(screen.getByTestId('crew-mode-welcome')).toHaveAttribute('data-motion', 'still')
  })

  it('plays for a different chat', () => {
    // Keys of its own: the played-once memory is module state, so sharing a key with
    // the test above would make the outcome depend on the order they run in.
    render(<CrewModeWelcome chatKey="chat-different-a" />).unmount()
    render(<CrewModeWelcome chatKey="chat-different-b" />)
    expect(screen.getByTestId('crew-mode-welcome')).toHaveAttribute('data-motion', 'playing')
  })

  it('plays for no more than about four seconds', () => {
    expect(CREW_WELCOME_PLAY_SECS).toBeLessThanOrEqual(4)
  })

  it('opens the Board from its one button', () => {
    const onOpenTaskBoard = vi.fn()
    render(<CrewModeWelcome onOpenTaskBoard={onOpenTaskBoard} />)
    fireEvent.click(screen.getByRole('button', { name: 'Board' }))
    expect(onOpenTaskBoard).toHaveBeenCalledTimes(1)
  })

  it('shows the board button as its icon alone where room is tight, name kept', () => {
    render(<CrewModeWelcome onOpenTaskBoard={vi.fn()} />)
    const btn = screen.getByTestId('crew-mode-open-board')
    // The name lives on the button itself, so hiding the label never loses it.
    expect(btn).toHaveAttribute('aria-label', 'Board')
    expect(btn).toHaveAttribute('title', 'Board')
    // The Board tab's own glyph, the lightning bolt.
    expect(btn.querySelector('svg.lucide-zap')).not.toBeNull()
    const label = screen.getByTestId('crew-mode-open-board-label')
    expect(label).toHaveTextContent('Board')
    // Hidden on a short screen and in a narrow column, by the page's own queries.
    expect(label.className).toContain('[@media(max-height:480px)]:hidden')
    expect(label.className).toContain('@max-[18rem]/crewwelcome:hidden')
    // On a short screen the page wraps into a row so the button sits beside the
    // title and the flow goes last, off the scroll box's bottom edge.
    const page = screen.getByTestId('crew-mode-welcome')
    expect(page.className).toContain('[@media(max-height:480px)]:flex-row')
    expect(screen.getByTestId('crew-mode-flow').parentElement!.className).toContain('[@media(max-height:480px)]:order-last')
    // A 44px target on touch, whatever the width.
    expect(btn.className).toContain('[@media(pointer:coarse)]:min-h-11')
    expect(btn.className).toContain('[@media(pointer:coarse)]:min-w-11')
  })

  it('leaves the button out when there is no board to open', () => {
    render(<CrewModeWelcome />)
    expect(screen.queryByTestId('crew-mode-open-board')).toBeNull()
    expect(screen.queryAllByRole('button')).toHaveLength(0)
  })
})
