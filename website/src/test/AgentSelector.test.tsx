import { describe, it, expect, vi } from 'vitest'
import { render, screen, fireEvent, within } from '@testing-library/react'
import AgentSelector, { crewDisplayName } from '../components/AgentSelector'
import type { KiroCrewAgent } from '../components/AgentSelector'
import { i18nT } from '../i18n/t'

const agents: KiroCrewAgent[] = [
  { name: 'coding', kiro_agent: 'kirocrew', workspace: 'default', memory_store: 'default' },
  { name: 'oncall', kiro_agent: 'oncall-agent', workspace: 'oncall', memory_store: 'oncall-kb' },
  { name: 'research', kiro_agent: 'kirocrew', workspace: 'research', memory_store: 'research-mem' },
]

describe('AgentSelector', () => {
  it('renders current agent name', () => {
    render(<AgentSelector agents={agents} defaultAgent="coding" value="coding" onChange={() => {}} />)
    expect(screen.getByText('coding')).toBeInTheDocument()
  })

  it('shows dropdown on click', () => {
    render(<AgentSelector agents={agents} defaultAgent="coding" value="coding" onChange={() => {}} />)
    fireEvent.click(screen.getByLabelText('Switch agent'))
    expect(screen.getByRole('listbox')).toBeInTheDocument()
  })

  it('displays kiro_agent as subtitle', () => {
    render(<AgentSelector agents={agents} defaultAgent="coding" value="coding" onChange={() => {}} />)
    fireEvent.click(screen.getByLabelText('Switch agent'))
    expect(screen.getByText('oncall-agent')).toBeInTheDocument()
  })

  it('marks default agent with badge', () => {
    render(<AgentSelector agents={agents} defaultAgent="coding" value="oncall" onChange={() => {}} />)
    fireEvent.click(screen.getByLabelText('Switch agent'))
    expect(screen.getByText('default')).toBeInTheDocument()
  })

  it('calls onChange with KiroCrew agent name on selection', () => {
    const onChange = vi.fn()
    render(<AgentSelector agents={agents} defaultAgent="coding" value="coding" onChange={onChange} />)
    fireEvent.click(screen.getByLabelText('Switch agent'))
    fireEvent.click(screen.getByText('oncall'))
    expect(onChange).toHaveBeenCalledWith('oncall')
  })

  it('uses defaultAgent when value is empty', () => {
    render(<AgentSelector agents={agents} defaultAgent="coding" value="" onChange={() => {}} />)
    expect(screen.getByText('coding')).toBeInTheDocument()
  })

  it('filters the first Bot by the name its row shows, and by its key', () => {
    const withFirstBot: KiroCrewAgent[] = [...agents, { name: 'mate', kiro_agent: 'kirocrew', workspace: 'member-mate', memory_store: 'default' }]
    render(<AgentSelector agents={withFirstBot} defaultAgent="coding" value="coding" onChange={() => {}} />)
    fireEvent.click(screen.getByLabelText('Switch agent'))
    const box = screen.getByLabelText(i18nT('components.agentSelector.filter_agents'))
    const shown = i18nT('components.assistantWelcome.default_name')
    fireEvent.change(box, { target: { value: shown } })
    expect(within(screen.getByRole('listbox')).getAllByRole('option').map(o => o.textContent)).toEqual([expect.stringContaining(shown)])
    fireEvent.change(box, { target: { value: 'mate' } })
    expect(within(screen.getByRole('listbox')).getAllByRole('option')).toHaveLength(1)
  })
})

describe('crewDisplayName', () => {
  it('names the first mate by its localized label on any template; default keeps its name', () => {
    expect(crewDisplayName({ name: 'mate', kiro_agent: 'kirocrew' })).toBe('Bot')
    // A label of the user's own wins.
    expect(crewDisplayName({ name: 'mate', kiro_agent: 'kirocrew', display_name: 'Ada' })).toBe('Ada')
    // The reserved default member is presented exactly as before.
    expect(crewDisplayName({ name: 'default', kiro_agent: 'kirocrew' })).toBe('default')
    expect(crewDisplayName({ name: 'default' })).toBe('default')
    // The first crewmate is its key, whatever template it runs.
    expect(crewDisplayName({ name: 'mate', kiro_agent: 'kirocrew' })).toBe('Bot')
    expect(crewDisplayName({ name: 'helper', kiro_agent: 'kirocrew' })).toBe('helper')
  })
})
