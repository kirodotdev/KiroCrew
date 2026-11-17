/**
 * usePointerDrag — a drag must terminate on EVERY capture-ending path.
 *
 * The hook's contract is capture-based dragging (setPointerCapture on
 * pointer-down, per its own doc comment "survives the pointer leaving the
 * element bounds (capture)"). The Pointer Events spec delivers
 * `lostpointercapture` as the terminal event when capture ends for any
 * reason: explicit release, a capture steal by another element, or a
 * browser-initiated cancellation. If the hook ignores it, a drag whose
 * capture dies mid-gesture never fires onEnd, and consumer onStart side
 * effects stay stuck while the component remains mounted — unmount guards
 * never run. Several resizer consumers set `document.body.style.userSelect =
 * 'none'` in onStart (one stranded drag makes the whole page unselectable
 * until some later drag happens to clean it up, #8271's symptom); others
 * pin body.cursor page-wide or strand teardown-critical dragging flags.
 */
import { describe, expect, it, vi } from 'vitest'
import { fireEvent, render } from '@testing-library/react'
import React from 'react'
import { usePointerDrag, type PointerDragOptions } from './usePointerDrag'

function Handle(props: PointerDragOptions) {
  const drag = usePointerDrag(props)
  return <div data-testid="drag-handle" {...drag} />
}

function renderHandle(props: PointerDragOptions) {
  const utils = render(<Handle {...props} />)
  return { ...utils, handle: utils.getByTestId('drag-handle') }
}

describe('usePointerDrag capture-loss termination', () => {
  it('fires onEnd when pointer capture is lost mid-drag (the stuck-drag path)', () => {
    const onStart = vi.fn()
    const onEnd = vi.fn()
    const { handle } = renderHandle({ onStart, onMove: () => {}, onEnd })

    fireEvent.pointerDown(handle, { pointerId: 1, clientX: 10, clientY: 10 })
    expect(onStart).toHaveBeenCalledTimes(1)

    // Capture dies without a pointerup/pointercancel ever reaching the
    // element (capture steal / browser cancellation). lostpointercapture is
    // the only notification the element gets.
    fireEvent.lostPointerCapture(handle, { pointerId: 1 })

    expect(onEnd).toHaveBeenCalledTimes(1)
  })

  it('reports `committed` on a capture-loss end exactly like a normal end', () => {
    const onEnd = vi.fn()
    // threshold 0 commits immediately on pointer-down.
    const { handle } = renderHandle({ onMove: () => {}, onEnd, threshold: 0 })

    fireEvent.pointerDown(handle, { pointerId: 1, clientX: 10, clientY: 10 })
    fireEvent.lostPointerCapture(handle, { pointerId: 1 })

    expect(onEnd).toHaveBeenCalledTimes(1)
    expect(onEnd.mock.calls[0][0]).toMatchObject({ committed: true })
  })

  it('normal pointerup still ends the drag exactly once', () => {
    const onEnd = vi.fn()
    const { handle } = renderHandle({ onMove: () => {}, onEnd })

    fireEvent.pointerDown(handle, { pointerId: 1, clientX: 10, clientY: 10 })
    fireEvent.pointerUp(handle, { pointerId: 1, clientX: 12, clientY: 12 })

    expect(onEnd).toHaveBeenCalledTimes(1)
  })

  it('does not double-fire onEnd when lostpointercapture follows a normal release', () => {
    // Browsers fire lostpointercapture after EVERY capture release, including
    // the releasePointerCapture the hook itself performs in a normal end —
    // the end path must stay idempotent per drag.
    const onEnd = vi.fn()
    const { handle } = renderHandle({ onMove: () => {}, onEnd })

    fireEvent.pointerDown(handle, { pointerId: 1, clientX: 10, clientY: 10 })
    fireEvent.pointerUp(handle, { pointerId: 1, clientX: 12, clientY: 12 })
    fireEvent.lostPointerCapture(handle, { pointerId: 1 })

    expect(onEnd).toHaveBeenCalledTimes(1)
  })

  it('ignores a stray lostpointercapture with no active drag', () => {
    const onStart = vi.fn()
    const onEnd = vi.fn()
    const { handle } = renderHandle({ onStart, onMove: () => {}, onEnd })

    fireEvent.lostPointerCapture(handle, { pointerId: 1 })

    expect(onStart).not.toHaveBeenCalled()
    expect(onEnd).not.toHaveBeenCalled()
  })

  it('a new drag after a capture-loss end works from a clean slate', () => {
    const onEnd = vi.fn()
    const { handle } = renderHandle({ onMove: () => {}, onEnd, threshold: 0 })

    fireEvent.pointerDown(handle, { pointerId: 1, clientX: 10, clientY: 10 })
    fireEvent.lostPointerCapture(handle, { pointerId: 1 })
    expect(onEnd).toHaveBeenCalledTimes(1)

    fireEvent.pointerDown(handle, { pointerId: 2, clientX: 30, clientY: 30 })
    fireEvent.pointerUp(handle, { pointerId: 2, clientX: 35, clientY: 30 })
    expect(onEnd).toHaveBeenCalledTimes(2)
  })

  it('ends a capture-loss drag from the last moved-to position, not the event coordinates', () => {
    // The Pointer Events spec does not define pointer coordinates on
    // lostpointercapture; browsers commonly deliver 0,0. If the end payload
    // trusted them, dx would resolve to ≈ -startX and consumers that
    // persist(apply(sign * dx)) in onEnd would commit a clamped/collapsed
    // layout to storage — a persisted wrong layout on the rare path.
    const onEnd = vi.fn()
    const { handle } = renderHandle({ onMove: () => {}, onEnd, threshold: 0 })

    fireEvent.pointerDown(handle, { pointerId: 1, clientX: 100, clientY: 100 })
    fireEvent.pointerMove(handle, { pointerId: 1, clientX: 150, clientY: 110 })
    fireEvent.lostPointerCapture(handle, { pointerId: 1, clientX: 0, clientY: 0 })

    expect(onEnd).toHaveBeenCalledTimes(1)
    expect(onEnd.mock.calls[0][0]).toMatchObject({
      dx: 50, dy: 10, x: 150, y: 110, committed: true,
    })
  })

  it('a normal pointerup still ends from its own (real) coordinates', () => {
    // Control: up/cancel coordinates are spec-defined — they stay
    // authoritative and refresh the tracked position.
    const onEnd = vi.fn()
    const { handle } = renderHandle({ onMove: () => {}, onEnd, threshold: 0 })

    fireEvent.pointerDown(handle, { pointerId: 1, clientX: 100, clientY: 100 })
    fireEvent.pointerMove(handle, { pointerId: 1, clientX: 150, clientY: 100 })
    fireEvent.pointerUp(handle, { pointerId: 1, clientX: 160, clientY: 105 })

    expect(onEnd).toHaveBeenCalledTimes(1)
    expect(onEnd.mock.calls[0][0]).toMatchObject({ dx: 60, dy: 5, x: 160, y: 105 })
  })

  it('a capture loss before any move ends at the drag origin (dx 0), not at 0,0', () => {
    const onEnd = vi.fn()
    const { handle } = renderHandle({ onMove: () => {}, onEnd })

    fireEvent.pointerDown(handle, { pointerId: 1, clientX: 100, clientY: 100 })
    fireEvent.lostPointerCapture(handle, { pointerId: 1, clientX: 0, clientY: 0 })

    expect(onEnd).toHaveBeenCalledTimes(1)
    expect(onEnd.mock.calls[0][0]).toMatchObject({
      dx: 0, dy: 0, x: 100, y: 100, committed: false,
    })
  })
})

describe('usePointerDrag pointercancel sentinel coordinates', () => {
  // pointercancel is platform-fired (touch scroll takeover, pen leaving range,
  // palm rejection) — the user never chose its position. Pointer Events L3
  // requires its coordinates to match the last dispatched pointer event, but
  // engines have shipped pointercancel with 0,0 (the spec carries an explicit
  // late "clarification about pointercancel coordinates" because behavior
  // diverged). Trusting the event's coordinates is therefore at best equal to
  // the hook's own tracker and at worst a dx of ≈ -startX that resizers
  // persist to storage. The end payload must derive from the tracker.

  it('a pointercancel with sentinel 0,0 coordinates ends from the last tracked position', () => {
    const onEnd = vi.fn()
    const { handle } = renderHandle({ onMove: () => {}, onEnd, threshold: 0 })

    fireEvent.pointerDown(handle, { pointerId: 1, clientX: 100, clientY: 100 })
    fireEvent.pointerMove(handle, { pointerId: 1, clientX: 150, clientY: 110 })
    // Legacy-engine shape: cancel delivered with default-initialized coords.
    fireEvent.pointerCancel(handle, { pointerId: 1, clientX: 0, clientY: 0 })

    expect(onEnd).toHaveBeenCalledTimes(1)
    expect(onEnd.mock.calls[0][0]).toMatchObject({
      dx: 50, dy: 10, x: 150, y: 110, committed: true,
    })
  })

  it('a pointercancel before any move ends at the drag origin (dx 0), not at 0,0', () => {
    const onEnd = vi.fn()
    const { handle } = renderHandle({ onMove: () => {}, onEnd })

    fireEvent.pointerDown(handle, { pointerId: 1, clientX: 100, clientY: 100 })
    fireEvent.pointerCancel(handle, { pointerId: 1, clientX: 0, clientY: 0 })

    expect(onEnd).toHaveBeenCalledTimes(1)
    expect(onEnd.mock.calls[0][0]).toMatchObject({
      dx: 0, dy: 0, x: 100, y: 100, committed: false,
    })
  })

  it('a spec-conformant pointercancel (coordinates match the last dispatched event) ends identically', () => {
    // Control: on an engine following Pointer Events L3 §4.2.7 the cancel
    // carries the last dispatched coordinates — exactly what the tracker
    // holds — so deriving from the tracker changes nothing.
    const onEnd = vi.fn()
    const { handle } = renderHandle({ onMove: () => {}, onEnd, threshold: 0 })

    fireEvent.pointerDown(handle, { pointerId: 1, clientX: 100, clientY: 100 })
    fireEvent.pointerMove(handle, { pointerId: 1, clientX: 150, clientY: 110 })
    fireEvent.pointerCancel(handle, { pointerId: 1, clientX: 150, clientY: 110 })

    expect(onEnd).toHaveBeenCalledTimes(1)
    expect(onEnd.mock.calls[0][0]).toMatchObject({
      dx: 50, dy: 10, x: 150, y: 110, committed: true,
    })
  })

  it('does not double-fire onEnd when lostpointercapture follows a pointercancel', () => {
    // The spec's implicit-release steps fire lostpointercapture immediately
    // after pointercancel for a captured pointer — the same idempotence
    // contract as the pointerup twin above.
    const onEnd = vi.fn()
    const { handle } = renderHandle({ onMove: () => {}, onEnd })

    fireEvent.pointerDown(handle, { pointerId: 1, clientX: 10, clientY: 10 })
    fireEvent.pointerCancel(handle, { pointerId: 1, clientX: 0, clientY: 0 })
    fireEvent.lostPointerCapture(handle, { pointerId: 1 })

    expect(onEnd).toHaveBeenCalledTimes(1)
  })
})

describe('usePointerDrag capture-acquisition failure', () => {
  // setPointerCapture can THROW (NotFoundError for an inactive pointerId, or
  // the element being disconnected at call time) — the hook wraps it in a
  // swallowed catch, which is the right liveness call (a drag should still
  // start). But an UNCAPTURED drag gets no retargeting and no
  // lostpointercapture (capture never existed): the moment the pointer leaves
  // the handle, move events stop, and a pointerup outside the element never
  // reaches it. `s.active` stays true, onEnd never fires, and every consumer
  // onStart side effect (body-wide user-select suppression, pinned
  // body.cursor, dragging flags) is stranded — the acquisition-side twin of
  // the capture-LOSS class the lostpointercapture handler heals. The fallback:
  // when acquisition fails, listen for that pointerId's up/cancel on window
  // so the drag can always terminate.

  function renderThrowingHandle(props: PointerDragOptions) {
    const utils = renderHandle(props)
    utils.handle.setPointerCapture = () => {
      throw new DOMException('InvalidPointerId', 'NotFoundError')
    }
    return utils
  }

  it('ATTACK: capture fails and pointerup lands outside the handle — the drag must still end', () => {
    const onEnd = vi.fn()
    const { handle } = renderThrowingHandle({ onMove: () => {}, onEnd, threshold: 0 })

    fireEvent.pointerDown(handle, { pointerId: 1, clientX: 100, clientY: 100 })
    // Uncaptured: the up fires on whatever is under the pointer — window
    // level is the only place the hook can still hear it.
    fireEvent.pointerUp(window, { pointerId: 1, clientX: 150, clientY: 110 })

    expect(onEnd).toHaveBeenCalledTimes(1)
    expect(onEnd.mock.calls[0][0]).toMatchObject({ x: 150, y: 110, committed: true })
  })

  it('ATTACK: capture fails and the platform cancels outside — sentinel coords must not corrupt the end', () => {
    const onEnd = vi.fn()
    const { handle } = renderThrowingHandle({ onMove: () => {}, onEnd, threshold: 0 })

    fireEvent.pointerDown(handle, { pointerId: 1, clientX: 100, clientY: 100 })
    fireEvent.pointerMove(handle, { pointerId: 1, clientX: 150, clientY: 110 })
    // Platform-fired cancel at window level with legacy sentinel coords: the
    // allow-list (pointerup only) must govern the fallback path too.
    fireEvent.pointerCancel(window, { pointerId: 1, clientX: 0, clientY: 0 })

    expect(onEnd).toHaveBeenCalledTimes(1)
    expect(onEnd.mock.calls[0][0]).toMatchObject({
      dx: 50, dy: 10, x: 150, y: 110, committed: true,
    })
  })

  it('CONTROL: the fallback ignores other pointers — only the failed-capture pointerId ends the drag', () => {
    const onEnd = vi.fn()
    const { handle } = renderThrowingHandle({ onMove: () => {}, onEnd, threshold: 0 })

    fireEvent.pointerDown(handle, { pointerId: 1, clientX: 100, clientY: 100 })
    // A different pointer (second touch) releasing elsewhere is not ours.
    fireEvent.pointerUp(window, { pointerId: 2, clientX: 300, clientY: 300 })
    expect(onEnd).not.toHaveBeenCalled()

    fireEvent.pointerUp(window, { pointerId: 1, clientX: 150, clientY: 110 })
    expect(onEnd).toHaveBeenCalledTimes(1)
  })

  it('CONTROL: element-delivered pointerup on an uncaptured drag ends exactly once (no window double-fire)', () => {
    // The pointer never left the handle: the up bubbles from the element
    // THROUGH window. React's synthetic handler and the window fallback both
    // see it — the s.active guard must keep the end single-fire.
    const onEnd = vi.fn()
    const { handle } = renderThrowingHandle({ onMove: () => {}, onEnd, threshold: 0 })

    fireEvent.pointerDown(handle, { pointerId: 1, clientX: 100, clientY: 100 })
    fireEvent.pointerUp(handle, { pointerId: 1, clientX: 120, clientY: 105 })

    expect(onEnd).toHaveBeenCalledTimes(1)
    expect(onEnd.mock.calls[0][0]).toMatchObject({ x: 120, y: 105 })
  })

  it('BENIGN: when capture succeeds, no window fallback is armed', () => {
    const addSpy = vi.spyOn(window, 'addEventListener')
    const onEnd = vi.fn()
    const { handle } = renderHandle({ onMove: () => {}, onEnd, threshold: 0 })

    fireEvent.pointerDown(handle, { pointerId: 1, clientX: 100, clientY: 100 })
    const pointerListeners = addSpy.mock.calls.filter(
      ([type]) => type === 'pointerup' || type === 'pointercancel',
    )
    addSpy.mockRestore()

    expect(pointerListeners).toHaveLength(0)
    // and the captured path still ends normally
    fireEvent.pointerUp(handle, { pointerId: 1, clientX: 120, clientY: 100 })
    expect(onEnd).toHaveBeenCalledTimes(1)
  })

  it('BENIGN: fallback listeners are removed once the drag ends (no leak across drags)', () => {
    const removeSpy = vi.spyOn(window, 'removeEventListener')
    const onEnd = vi.fn()
    const { handle } = renderThrowingHandle({ onMove: () => {}, onEnd, threshold: 0 })

    fireEvent.pointerDown(handle, { pointerId: 1, clientX: 100, clientY: 100 })
    fireEvent.pointerUp(window, { pointerId: 1, clientX: 150, clientY: 110 })
    expect(onEnd).toHaveBeenCalledTimes(1)

    const removed = removeSpy.mock.calls.filter(
      ([type]) => type === 'pointerup' || type === 'pointercancel',
    )
    removeSpy.mockRestore()
    expect(removed.length).toBeGreaterThanOrEqual(2)

    // A later, unrelated window pointerup must not re-fire onEnd.
    fireEvent.pointerUp(window, { pointerId: 1, clientX: 10, clientY: 10 })
    expect(onEnd).toHaveBeenCalledTimes(1)
  })

  it('BENIGN: a new drag after a fallback end works from a clean slate', () => {
    const onEnd = vi.fn()
    const { handle } = renderThrowingHandle({ onMove: () => {}, onEnd, threshold: 0 })

    fireEvent.pointerDown(handle, { pointerId: 1, clientX: 100, clientY: 100 })
    fireEvent.pointerUp(window, { pointerId: 1, clientX: 150, clientY: 110 })
    expect(onEnd).toHaveBeenCalledTimes(1)

    fireEvent.pointerDown(handle, { pointerId: 3, clientX: 30, clientY: 30 })
    fireEvent.pointerUp(window, { pointerId: 3, clientX: 40, clientY: 35 })
    expect(onEnd).toHaveBeenCalledTimes(2)
    expect(onEnd.mock.calls[1][0]).toMatchObject({ dx: 10, dy: 5 })
  })

  it('ATTACK: a capturing replacement drag disarms the failed pointer fallback', () => {
    // Mixed capture outcome on one handle: touch 1's setPointerCapture throws
    // (fallback armed for pointerId 1), then touch 2 lands and its capture
    // SUCCEEDS. The success path must still retire touch 1's fallback \u2014
    // otherwise touch 1 releasing at window level ends touch 2's drag, and
    // onEnd carries touch 2's origin with touch 1's release coordinates, which
    // a consumer persists as a wrong pane width.
    const onEnd = vi.fn()
    const { handle } = renderHandle({ onMove: () => {}, onEnd, threshold: 0 })

    // Touch 1: capture throws.
    const realSetPointerCapture = handle.setPointerCapture
    handle.setPointerCapture = () => {
      throw new DOMException('InvalidPointerId', 'NotFoundError')
    }
    fireEvent.pointerDown(handle, { pointerId: 1, clientX: 100, clientY: 100 })

    // Touch 2 on the same handle: capture succeeds, replacing the drag state.
    handle.setPointerCapture = realSetPointerCapture
    fireEvent.pointerDown(handle, { pointerId: 2, clientX: 300, clientY: 300 })

    // Touch 1 releases far away, at window level.
    fireEvent.pointerUp(window, { pointerId: 1, clientX: 150, clientY: 110 })
    expect(onEnd).not.toHaveBeenCalled()

    // Touch 2's own release is the one that ends it, from its own origin.
    fireEvent.pointerUp(handle, { pointerId: 2, clientX: 320, clientY: 300 })
    expect(onEnd).toHaveBeenCalledTimes(1)
    expect(onEnd.mock.calls[0][0]).toMatchObject({ dx: 20, dy: 0, x: 320, y: 300 })
  })

  it('BENIGN: unmount mid-uncaptured-drag removes the window fallback listeners', () => {
    const removeSpy = vi.spyOn(window, 'removeEventListener')
    const onEnd = vi.fn()
    const { handle, unmount } = renderThrowingHandle({ onMove: () => {}, onEnd, threshold: 0 })

    fireEvent.pointerDown(handle, { pointerId: 1, clientX: 100, clientY: 100 })
    unmount()

    const removed = removeSpy.mock.calls.filter(
      ([type]) => type === 'pointerup' || type === 'pointercancel',
    )
    removeSpy.mockRestore()
    expect(removed.length).toBeGreaterThanOrEqual(2)
  })
})

describe('usePointerDrag when the handle leaves the document mid-drag', () => {
  function Owner({ show, ...props }: PointerDragOptions & { show: boolean }) {
    // The drag's owner stays mounted (as useSidePanelSize does); only the handle goes.
    const drag = usePointerDrag(props)
    return <div>{show && <div data-testid="drag-handle" {...drag} />}</div>
  }

  it('regression pin for GPT finding F1 on 6e58e6ea54: a resizer whose handle is removed mid-drag ends the drag at its last position', async () => {
    const onEnd = vi.fn()
    const { getByTestId, rerender } = render(<Owner show onMove={() => {}} onEnd={onEnd} threshold={0} />)
    const handle = getByTestId('drag-handle')
    fireEvent.pointerDown(handle, { pointerId: 1, clientX: 100, clientY: 10 })
    fireEvent.pointerMove(handle, { pointerId: 1, clientX: 140, clientY: 10 })
    rerender(<Owner show={false} onMove={() => {}} onEnd={onEnd} threshold={0} />)
    // The observer reports the removal in a microtask.
    await Promise.resolve()
    expect(onEnd).toHaveBeenCalledTimes(1)
    expect(onEnd.mock.calls[0][0]).toMatchObject({ dx: 40, x: 140, committed: true })
  })
})

describe('usePointerDrag watches only the handle\'s parent for its removal', () => {
  it('regression pin for Design note 7098087693 on 6b70ebef89: a DOM change outside the handle\'s parent during a drag runs no detach check', async () => {
    const Observer = globalThis.MutationObserver
    let calls = 0
    globalThis.MutationObserver = class extends Observer {
      constructor(cb: MutationCallback) { super((m, o) => { calls++; cb(m, o) }) }
    } as typeof MutationObserver
    try {
      const outside = document.createElement('div')
      document.body.appendChild(outside)
      const { handle } = renderHandle({ onMove: () => {}, onEnd: () => {} })
      fireEvent.pointerDown(handle, { pointerId: 1, clientX: 10, clientY: 10 })
      outside.appendChild(document.createElement('span'))
      await Promise.resolve()
      expect(calls).toBe(0)
      outside.remove()
    } finally {
      globalThis.MutationObserver = Observer
    }
  })
})

describe('usePointerDrag when an ancestor of the handle leaves the document', () => {
  function Shell({ open, ...props }: PointerDragOptions & { open: boolean }) {
    // The drag's owner stays mounted; a wrapper further up (an exit animation's
    // subtree) is what goes, taking the handle's parent with it.
    const drag = usePointerDrag(props)
    return <div>{open && <section><div><div data-testid="drag-handle" {...drag} /></div></section>}</div>
  }

  it('regression pin for GPT block r51 (dcee306e99): removing an ancestor of the handle mid-drag ends the drag', async () => {
    const onEnd = vi.fn()
    const { getByTestId, rerender } = render(<Shell open onMove={() => {}} onEnd={onEnd} threshold={0} />)
    fireEvent.pointerDown(getByTestId('drag-handle'), { pointerId: 1, clientX: 10, clientY: 10 })
    rerender(<Shell open={false} onMove={() => {}} onEnd={onEnd} threshold={0} />)
    await Promise.resolve()
    expect(onEnd).toHaveBeenCalledTimes(1)
  })
})
