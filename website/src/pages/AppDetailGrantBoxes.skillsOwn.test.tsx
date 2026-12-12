import { describe, expect, it } from 'vitest'
import { render, screen } from '@testing-library/react'
import { SkillsOwnBox } from './AppDetailGrantBoxes'

describe('SkillsOwnBox', () => {
  it('says the app writes skills of its own, each held for approval', () => {
    render(<SkillsOwnBox />)
    const box = screen.getByTestId('skills-own')
    expect(box.textContent).toContain('Adds and changes skills of its own. Each new or changed skill waits for your approval in the Skills tab.')
    expect(box.querySelector('code')?.textContent).toBe('skills')
  })
})
