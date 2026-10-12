/**
 * The cover drawn while a closed session opens puts its message box where the
 * composer dock is: at the bottom edge in the default layout, and under the
 * title band at `dockTop` in the opt-in top-down layout. Otherwise the box and
 * its caret jump from the top edge to the bottom edge and back while the
 * session opens.
 */
import { describe, it, expect, afterEach } from 'vitest'
import { cleanup, render, screen } from '@testing-library/react'
import { Provider } from 'react-redux'
import { createTestStore } from './helpers'
import { OpeningSessionCover } from '../pages/chat/page/OpeningSession'
import { topDownDockTop } from '../pages/chat/composerDockMetrics'
import { recordAssignedTop } from './DockTopTestUtils'

const assignedTop = recordAssignedTop()
const session = { key: 'dashboard_chat-9-900', title: 'Closed plan', startedAt: 0, onComposing: () => {} }

function renderCover(props: { gutter?: number; topDown?: boolean; dockTop?: number }) {
  render(<Provider store={createTestStore()}><OpeningSessionCover session={session} {...props} /></Provider>)
  return screen.getByTestId('session-opening-box')
}

afterEach(() => { cleanup() })

describe('OpeningSessionCover message box', () => {
  it('sits at the bottom edge in the default layout', () => {
    const box = renderCover({ gutter: 12 })
    expect(box.className).toContain('bottom-0')
    expect(assignedTop(box)).toBeUndefined()
    expect(box.style.right).toBe('12px')
  })

  it('sits at the top-down dock top, under the title band, in the top-down layout', () => {
    const box = renderCover({ gutter: 12, topDown: true, dockTop: 64 })
    expect(box.className).not.toContain('bottom-0')
    expect(assignedTop(box)).toBe(topDownDockTop(64))
    expect(box.style.right).toBe('12px')
  })
})
