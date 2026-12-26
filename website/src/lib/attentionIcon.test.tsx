/**
 * The shared attention state-to-icon mapping is the single source both the
 * session list and the session tabs draw from, so these tests pin the mapping
 * itself: which glyph and which tone each state gets. If a surface ever renders
 * a different glyph for `approval` or `question`, it is because it stopped using
 * this table, which is exactly the drift the table exists to prevent.
 */
import { describe, it, expect } from 'vitest'
import { render } from '@testing-library/react'
import { MessageCircleQuestionMark, ShieldAlert, ShieldCheck } from 'lucide-react'
import { ATTENTION_ICON, attentionGlyph } from './attentionIcon'

describe('attention icon mapping', () => {
  it('maps an owed approval to a warn-toned alert shield, never a check shield', () => {
    // A check mark reads as "approved", the opposite of an owed approval.
    expect(ATTENTION_ICON.approval.Icon).toBe(ShieldAlert)
    expect(ATTENTION_ICON.approval.Icon).not.toBe(ShieldCheck)
    expect(ATTENTION_ICON.approval.tone).toBe('var(--warn)')
  })

  it('maps an unanswered question to an info-toned question bubble', () => {
    expect(ATTENTION_ICON.question.Icon).toBe(MessageCircleQuestionMark)
    expect(ATTENTION_ICON.question.tone).toBe('var(--info)')
  })

  it('renders the glyph at the requested size, aria-hidden, in the state tone', () => {
    const approval = render(<>{attentionGlyph('approval', 14)}</>)
    const shield = approval.container.querySelector('svg')
    expect(shield).toBeTruthy()
    expect(shield!.getAttribute('width')).toBe('14')
    expect(shield!.getAttribute('aria-hidden')).toBe('true')
    expect(shield!.getAttribute('style')).toContain('var(--warn)')

    const question = render(<>{attentionGlyph('question', 10)}</>)
    const bubble = question.container.querySelector('svg')
    expect(bubble!.getAttribute('width')).toBe('10')
    expect(bubble!.getAttribute('style')).toContain('var(--info)')
  })
})
