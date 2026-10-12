/**
 * A `topDown` flip moves the transcript's DOM, which reloads every iframe in it
 * in place. `ComposerFocusOrder` counts the flip as a kept-host move so each
 * `RemountOnHostMove` owner starts over with a new document, and the dock
 * (which holds no frame) stays mounted.
 */
import { describe, it, expect } from 'vitest'
import { useEffect } from 'react'
import { render } from '@testing-library/react'
import { KeptHostMovesProvider, RemountOnHostMove } from '../components/AdoptPaneHost'
import ComposerFocusOrder from '../pages/chat/ComposerFocusOrder'

/** Logs its own mounts, the way a frame owner starts its document over. */
function Counter({ log, name }: { log: string[]; name: string }) {
  useEffect(() => {
    log.push(`${name}:mount`)
    return () => { log.push(`${name}:unmount`) }
  }, [log, name])
  return null
}

function mounts(log: string[], name: string) {
  return log.filter(entry => entry === `${name}:mount`).length
}

function tree(topDown: boolean, log: string[], outer?: number) {
  const order = (
    <ComposerFocusOrder
      topDown={topDown}
      transcript={<RemountOnHostMove><Counter log={log} name="frame" /></RemountOnHostMove>}
      dock={<Counter log={log} name="dock" />}
    />
  )
  return outer === undefined ? order : <KeptHostMovesProvider value={outer}>{order}</KeptHostMovesProvider>
}

describe.each<[string, number | undefined]>([
  ['no outer provider', undefined],
  ['an outer count of 0', 0],
  ['an outer count of 1', 1],
])('ComposerFocusOrder with %s', (_label, outer) => {
  it('remounts a frame owner once on each flip and not on a re-render', () => {
    const log: string[] = []
    const view = render(tree(false, log, outer))
    expect(mounts(log, 'frame')).toBe(1)

    view.rerender(tree(false, log, outer))
    expect(mounts(log, 'frame')).toBe(1)

    view.rerender(tree(true, log, outer))
    expect(mounts(log, 'frame')).toBe(2)

    view.rerender(tree(true, log, outer))
    expect(mounts(log, 'frame')).toBe(2)

    view.rerender(tree(false, log, outer))
    expect(mounts(log, 'frame')).toBe(3)
  })

  it('keeps the dock mounted across a flip', () => {
    const log: string[] = []
    const view = render(tree(false, log, outer))
    view.rerender(tree(true, log, outer))
    view.rerender(tree(false, log, outer))
    expect(mounts(log, 'dock')).toBe(1)
    expect(log).not.toContain('dock:unmount')
  })
})

function focusTree(topDown: boolean, log: string[]) {
  return (
    <>
      <ComposerFocusOrder
        topDown={topDown}
        transcript={<div><RemountOnHostMove><Counter log={log} name="frame" /></RemountOnHostMove></div>}
        dock={<input aria-label="draft" />}
      />
      <button type="button">elsewhere</button>
    </>
  )
}

describe('ComposerFocusOrder keeps the composer focus across a flip', () => {
  it('runs in a DOM that drops the focus from a moved field', () => {
    const box = document.createElement('div')
    const field = document.createElement('input')
    box.append(field)
    document.body.append(box, document.createElement('div'))
    field.focus()
    expect(document.activeElement).toBe(field)
    document.body.appendChild(box)
    expect(document.activeElement).toBe(document.body)
    box.remove()
  })

  it('leaves the focus on the dock field when the flip back moves the dock', () => {
    const log: string[] = []
    const view = render(focusTree(true, log))
    const draft = view.getByLabelText('draft')
    draft.focus()
    expect(document.activeElement).toBe(draft)

    view.rerender(focusTree(false, log))
    expect(document.activeElement).toBe(draft)
    view.rerender(focusTree(true, log))
    expect(document.activeElement).toBe(draft)
    view.rerender(focusTree(false, log))
    expect(document.activeElement).toBe(draft)
    // The frame owner still starts over on each flip.
    expect(mounts(log, 'frame')).toBe(4)
  })

  it('leaves the focus on another field the person moved to', () => {
    const log: string[] = []
    const view = render(focusTree(true, log))
    const elsewhere = view.getByRole('button', { name: 'elsewhere' })
    view.getByLabelText('draft').focus()
    elsewhere.focus()
    view.rerender(focusTree(false, log))
    expect(document.activeElement).toBe(elsewhere)
  })
})

describe('ComposerFocusOrder under a changing outer count', () => {
  it('remounts a frame owner when only the outer value changes', () => {
    const log: string[] = []
    const view = render(tree(false, log, 0))
    view.rerender(tree(false, log, 1))
    expect(mounts(log, 'frame')).toBe(2)
    view.rerender(tree(true, log, 1))
    expect(mounts(log, 'frame')).toBe(3)
    view.rerender(tree(true, log, 2))
    expect(mounts(log, 'frame')).toBe(4)
    expect(mounts(log, 'dock')).toBe(1)
  })
})
