import { describe, it, expect, vi } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'

import ProjectSuggestionCard from '../pages/chat/ProjectSuggestionCard'
import reducer, { setProjectSuggestion, clearProjectSuggestion, ageProjectSuggestion, FOLDER_SUGGESTION_MAX_TURNS } from '../store/chatSlice'

vi.mock('../i18n/t', () => ({
  i18nT: (key: string, vars?: Record<string, string>) =>
    `${key.split('.').pop() ?? key}${vars?.path ? `:${vars.path}` : ''}`,
}))

let nextTs = 1
function renderCard(over: Partial<React.ComponentProps<typeof ProjectSuggestionCard>> = {}) {
  const onAccept = vi.fn(async (): Promise<string | null> => null)
  const onUndo = vi.fn(async (): Promise<string | null> => null)
  const onDone = vi.fn()
  render(
    <ProjectSuggestionCard path="/r/app" ts={nextTs++} onAccept={onAccept} onUndo={onUndo} onDone={onDone} {...over} />,
  )
  return { onAccept: over.onAccept ?? onAccept, onUndo: over.onUndo ?? onUndo, onDone: over.onDone ?? onDone }
}

describe('ProjectSuggestionCard', () => {
  it('asks to work in the path from the next message', () => {
    renderCard()
    expect(screen.getByTestId('project-suggestion-text').textContent).toBe('work_in_prompt:/r/app')
  })

  it('Yes posts the move and closes on success', async () => {
    const { onAccept, onDone } = renderCard()
    fireEvent.click(screen.getByTestId('project-suggestion-accept'))
    await waitFor(() => expect(onDone).toHaveBeenCalledTimes(1))
    expect(onAccept).toHaveBeenCalledTimes(1)
  })

  it('a refused move (409) stays on the card with its error', async () => {
    const onAccept = vi.fn(async () => 'Background jobs are running: change the folder after they finish')
    const onDone = vi.fn()
    renderCard({ onAccept, onDone })
    fireEvent.click(screen.getByTestId('project-suggestion-accept'))
    expect(await screen.findByTestId('project-suggestion-error')).toBeTruthy()
    expect(screen.getByText(/Background jobs are running/)).toBeTruthy()
    expect(onDone).not.toHaveBeenCalled()
    expect(screen.getByTestId('project-suggestion-accept')).toBeTruthy()
  })

  it('No only takes the card away', () => {
    const { onAccept, onDone } = renderCard()
    fireEvent.click(screen.getByTestId('project-suggestion-decline'))
    expect(onDone).toHaveBeenCalledTimes(1)
    expect(onAccept).not.toHaveBeenCalled()
  })

  it('auto-apply moves once on mount, then offers Undo', async () => {
    const { onAccept, onUndo, onDone } = renderCard({ applied: true })
    expect(await screen.findByTestId('project-suggestion-undo')).toBeTruthy()
    expect(onAccept).toHaveBeenCalledTimes(1)
    expect(screen.getByTestId('project-suggestion-text').textContent).toBe('moved_to:/r/app')
    fireEvent.click(screen.getByTestId('project-suggestion-undo'))
    await waitFor(() => expect(onDone).toHaveBeenCalledTimes(1))
    expect(onUndo).toHaveBeenCalledTimes(1)
  })

  it('a failed auto-apply keeps the question and shows why', async () => {
    const onAccept = vi.fn(async () => 'Access denied')
    renderCard({ applied: true, onAccept })
    expect(await screen.findByText(/Access denied/)).toBeTruthy()
    expect(screen.getByTestId('project-suggestion-accept')).toBeTruthy()
  })
})

describe('projectSuggestions reducers', () => {
  const base = () => reducer(undefined, setProjectSuggestion({ slot: 's', path: '/r/app', previous: '/w', ts: 5 }))

  it('stores the card and clears it by ts', () => {
    const s = base()
    expect(s.projectSuggestions.s).toMatchObject({ path: '/r/app', previous: '/w', ts: 5, turns: 0 })
    expect(reducer(s, clearProjectSuggestion({ slot: 's', ts: 4 })).projectSuggestions.s).toBeDefined()
    expect(reducer(s, clearProjectSuggestion({ slot: 's', ts: 5 })).projectSuggestions.s).toBeUndefined()
  })

  it('ages out after the folder card limit of sends', () => {
    let s = base()
    for (let i = 0; i < FOLDER_SUGGESTION_MAX_TURNS; i++) s = reducer(s, ageProjectSuggestion({ slot: 's', ts: 5 }))
    expect(s.projectSuggestions.s).toBeDefined()
    s = reducer(s, ageProjectSuggestion({ slot: 's', ts: 5 }))
    expect(s.projectSuggestions.s).toBeUndefined()
  })

  it('a send against an older card generation does not age the new one', () => {
    const s = reducer(base(), ageProjectSuggestion({ slot: 's', ts: 1 }))
    expect(s.projectSuggestions.s.turns).toBe(0)
  })
})
