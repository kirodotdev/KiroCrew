/**
 * `sidebarCollision`, session branch: which droppables a SESSION drag may resolve
 * to, pinned against hand-built dnd-kit geometry (no render).
 *
 * Contract:
 *  (1) A `pinned-session` droppable (a pinned row) is eligible only for a
 *      session picked up in the same container. Otherwise it is invisible to
 *      every sidebar step. An unpinned session resolving to one would be pinned
 *      by the drop (drag to pin), and the first collision carries `pinPlace`:
 *      'after' in the row's lower half, 'before' in its upper half or with no
 *      pointer. A pinned session's collision carries none.
 *  (2) The portaled `chat-pane-ref` zone, or a Split View pane, wins only when
 *      no sidebar droppable contains the pointer. A row from another container
 *      never wins that step.
 *  (3) A pointer-less (keyboard / synthetic) session drag with no sidebar
 *      droppable at all degrades to closestCenter over EVERY droppable; with a
 *      sidebar droppable present it never resolves to the pane.
 *  (4) A pointer drag inside no droppable falls back to the nearest SIDEBAR
 *      droppable by edge distance, never to the pane or a Split View pane.
 *  (5) In that fallback, a pinned row the drop would pin onto is a candidate
 *      only less than one row height from the drag, so a release far from the
 *      pinned rows pins nothing.
 *
 * Neighbouring cases already pinned elsewhere and not repeated here:
 *  - pane overlapping a containing sidebar folder, pane-only keyboard drag,
 *    edge-vs-centre near miss: dndCollisionDepth.test.tsx
 *  - sticky folder headers: ChatSidebar.stickyHeaderCollision.test.tsx
 *  - folder-drag branches: ChatSidebarMoreCoverage.test.tsx
 */
import { afterEach, describe, expect, it } from 'vitest'
import type { ClientRect, CollisionDetection, DroppableContainer } from '@dnd-kit/core'
import { sidebarCollision } from '../pages/ChatSidebar'

type Args = Parameters<CollisionDetection>[0]

function rect(top: number, bottom: number, left = 0, right = 240): ClientRect {
  return { top, bottom, left, right, width: right - left, height: bottom - top } as ClientRect
}

/** A droppable whose node is appended under `host`, so DOM containment between
 *  candidates is real (the leaf-first re-ranking reads `node.contains`). */
function container(id: string, r: ClientRect, host: HTMLElement, data: Record<string, unknown>): DroppableContainer {
  const node = document.createElement('div')
  host.appendChild(node)
  return {
    id,
    key: id,
    data: { current: data },
    rect: { current: r },
    node: { current: node },
    disabled: false,
  } as unknown as DroppableContainer
}

const nodeOf = (c: DroppableContainer) => c.node.current as HTMLElement

function args(opts: {
  active: Record<string, unknown>
  containers: DroppableContainer[]
  pointer: { x: number; y: number } | null
  collisionRect?: ClientRect
}): Args {
  return {
    active: { id: 'dragged', data: { current: opts.active }, rect: { current: { initial: null, translated: null } } },
    collisionRect: opts.collisionRect ?? rect(0, 20, 0, 40),
    droppableRects: new Map(opts.containers.map(c => [c.id, c.rect.current as ClientRect])),
    droppableContainers: opts.containers,
    pointerCoordinates: opts.pointer,
  } as unknown as Args
}

const ids = (hits: ReturnType<CollisionDetection>) => hits.map(h => String(h.id))

let roots: HTMLElement[] = []
function newRoot(): HTMLElement {
  const el = document.createElement('div')
  document.body.appendChild(el)
  roots.push(el)
  return el
}
afterEach(() => {
  for (const r of roots) r.remove()
  roots = []
})

/** Root lane 0..800 holding one pinned insertion target at 100..140 (container
 *  `root`). The pane, when present, lives in an unrelated DOM branch, as the
 *  portal puts it. */
function pinnedWorld() {
  const laneHost = newRoot()
  const lane = container('root-lane', rect(0, 800), laneHost, { type: 'folder-drop', folderId: null })
  const pinned = container('pinned-session:list:k2', rect(100, 140), nodeOf(lane),
    { type: 'pinned-session', key: 'k2', container: 'root' })
  return { lane, pinned }
}

const ON_PINNED_ROW = { x: 50, y: 120 }

describe('sidebarCollision — pinned-session eligibility', () => {
  it('resolves to the pinned target when the dragged session is pinned in the same container', () => {
    const { lane, pinned } = pinnedWorld()
    const hits = sidebarCollision(args({
      active: { type: 'session', key: 'k1', pinned: true, container: 'root' },
      containers: [lane, pinned],
      pointer: ON_PINNED_ROW,
    }))
    expect(ids(hits)[0]).toBe('pinned-session:list:k2')
  })

  it('ignores the pinned target when the dragged session was picked up in another container', () => {
    const { lane, pinned } = pinnedWorld()
    const hits = sidebarCollision(args({
      active: { type: 'session', key: 'k1', pinned: true, container: 'f1' },
      containers: [lane, pinned],
      pointer: ON_PINNED_ROW,
    }))
    expect(ids(hits)).toEqual(['root-lane'])
  })

  it('resolves an unpinned session in the same container to the pinned target, stamped with the half it is in', () => {
    const { lane, pinned } = pinnedWorld()
    for (const active of [
      { type: 'session', key: 'k1', pinned: false, container: 'root' },
      { type: 'session', key: 'k1', container: 'root' },
    ]) {
      // The row spans 100..140, so 120 is its middle and counts as the upper half.
      for (const [y, place] of [[101, 'before'], [120, 'before'], [121, 'after'], [139, 'after']] as const) {
        const hits = sidebarCollision(args({ active, containers: [lane, pinned], pointer: { x: 50, y } }))
        expect(ids(hits)[0]).toBe('pinned-session:list:k2')
        expect(hits[0].data?.pinPlace).toBe(place)
      }
    }
  })

  it('stamps no place on a pinned session\'s reorder, or on a hit that is not a pinned row', () => {
    const { lane, pinned } = pinnedWorld()
    const reorder = sidebarCollision(args({
      active: { type: 'session', key: 'k1', pinned: true, container: 'root' },
      containers: [lane, pinned],
      pointer: { x: 50, y: 130 },
    }))
    expect(ids(reorder)[0]).toBe('pinned-session:list:k2')
    expect(reorder[0].data?.pinPlace).toBeUndefined()
    const laneHit = sidebarCollision(args({
      active: { type: 'session', key: 'k1', pinned: false, container: 'root' },
      containers: [lane, pinned],
      pointer: { x: 50, y: 400 },
    }))
    expect(ids(laneHit)).toEqual(['root-lane'])
    expect(laneHit[0].data?.pinPlace).toBeUndefined()
  })

  it('stamps the near-miss fallback by the same halves, so just below the last pinned row is after it', () => {
    // Only the pinned row is a candidate, so the pointer sits outside every droppable.
    const pinned = container('pinned-session:list:k2', rect(100, 140), newRoot(),
      { type: 'pinned-session', key: 'k2', container: 'root' })
    const active = { type: 'session', key: 'k1', pinned: false, container: 'root' }
    const below = sidebarCollision(args({ active, containers: [pinned], pointer: { x: 50, y: 150 } }))
    expect(below[0].data?.pinPlace).toBe('after')
    const above = sidebarCollision(args({ active, containers: [pinned], pointer: { x: 50, y: 90 } }))
    expect(above[0].data?.pinPlace).toBe('before')
  })

  it('pins nothing on a release far from the pinned rows of the flat list with "Group by kind" on', () => {
    // There the unpinned rows' targets are disabled and the lane registers no
    // folder target, so the pinned rows (container `flat`) are the only
    // droppables dnd-kit hands the detector: it passes only enabled ones.
    const host = newRoot()
    const pinnedA = container('pinned-session:flat:a', rect(100, 140), host,
      { type: 'pinned-session', key: 'a', container: 'flat' })
    const pinnedB = container('pinned-session:flat:b', rect(140, 180), host,
      { type: 'pinned-session', key: 'b', container: 'flat' })
    const containers = [pinnedA, pinnedB]
    const active = { type: 'session', key: 'd', pinned: false, container: 'flat' }
    // On the dragged session's own row, far below the pinned rows.
    expect(sidebarCollision(args({ active, containers, pointer: { x: 50, y: 400 } }))).toEqual([])
    // The rows are 40px tall: 39px below the last one still pins after it, 40px does not.
    const near = sidebarCollision(args({ active, containers, pointer: { x: 50, y: 219 } }))
    expect(ids(near)).toEqual(['pinned-session:flat:b'])
    expect(near[0].data?.pinPlace).toBe('after')
    expect(sidebarCollision(args({ active, containers, pointer: { x: 50, y: 220 } }))).toEqual([])
    // A keyboard drag is held to the same limit, centre to centre.
    expect(sidebarCollision(args({ active, containers, pointer: null, collisionRect: rect(380, 420) }))).toEqual([])
    // A pinned session's own move is no pin, so it keeps the nearest pinned row.
    const move = sidebarCollision(args({ active: { ...active, pinned: true }, containers, pointer: { x: 50, y: 400 } }))
    expect(ids(move)[0]).toBe('pinned-session:flat:b')
  })

  it('hands a far miss to the nearest other target, as before pinned rows took unpinned drags', () => {
    const { lane, pinned } = pinnedWorld()
    // 60px right of both the lane and the pinned row: an edge tie that DOM
    // containment breaks in the pinned row's favour, but the row is too far to pin.
    const hits = sidebarCollision(args({
      active: { type: 'session', key: 'k1', pinned: false, container: 'root' },
      containers: [lane, pinned],
      pointer: { x: 300, y: 120 },
    }))
    expect(ids(hits)).toEqual(['root-lane'])
  })

  it('stamps a pointer-less (keyboard) join before the row', () => {
    const pinned = container('pinned-session:list:k2', rect(100, 140), newRoot(),
      { type: 'pinned-session', key: 'k2', container: 'root' })
    const hits = sidebarCollision(args({
      active: { type: 'session', key: 'k1', pinned: false, container: 'root' },
      containers: [pinned],
      pointer: null,
      collisionRect: rect(130, 150),
    }))
    expect(ids(hits)).toEqual(['pinned-session:list:k2'])
    expect(hits[0].data?.pinPlace).toBe('before')
  })

  it('keeps an ineligible pinned target out of the near-miss fallback too', () => {
    // Pointer 5px above both the lane's and the pinned row's top edge: an edge tie
    // that DOM containment would break in the pinned row's favour if it were a
    // candidate at all.
    const laneHost = newRoot()
    const lane = container('root-lane', rect(0, 800), laneHost, { type: 'folder-drop', folderId: null })
    const pinned = container('pinned-session:list:k2', rect(0, 40), nodeOf(lane),
      { type: 'pinned-session', key: 'k2', container: 'root' })
    const above = { x: 50, y: -5 }
    const eligible = sidebarCollision(args({
      active: { type: 'session', key: 'k1', pinned: true, container: 'root' },
      containers: [lane, pinned],
      pointer: above,
    }))
    expect(ids(eligible)[0]).toBe('pinned-session:list:k2')
    const ineligible = sidebarCollision(args({
      active: { type: 'session', key: 'k1', pinned: true, container: 'f1' },
      containers: [lane, pinned],
      pointer: above,
    }))
    expect(ids(ineligible)).toEqual(['root-lane'])
  })
})

describe('sidebarCollision — manual-session eligibility', () => {
  /** Root lane holding one unpinned row's target (container `root`). */
  function manualWorld() {
    const laneHost = newRoot()
    const lane = container('root-lane', rect(0, 800), laneHost, { type: 'folder-drop', folderId: null })
    const row = container('manual-session:list:k2', rect(100, 140), nodeOf(lane),
      { type: 'manual-session', key: 'k2', container: 'root' })
    return { lane, row }
  }

  it('resolves to the row when the dragged session is unpinned in the same container', () => {
    const { lane, row } = manualWorld()
    for (const active of [
      { type: 'session', key: 'k1', pinned: false, container: 'root' },
      { type: 'session', key: 'k1', container: 'root' },
    ]) {
      const hits = sidebarCollision(args({ active, containers: [lane, row], pointer: ON_PINNED_ROW }))
      expect(ids(hits)[0]).toBe('manual-session:list:k2')
    }
  })

  it('ignores the row for a session from another folder, so the drop files it into this one', () => {
    const { lane, row } = manualWorld()
    const hits = sidebarCollision(args({
      active: { type: 'session', key: 'k1', pinned: false, container: 'f1' },
      containers: [lane, row],
      pointer: ON_PINNED_ROW,
    }))
    expect(ids(hits)).toEqual(['root-lane'])
  })

  it('ignores the row for a pinned session, which moves only in the pinned order', () => {
    const { lane, row } = manualWorld()
    const hits = sidebarCollision(args({
      active: { type: 'session', key: 'k1', pinned: true, container: 'root' },
      containers: [lane, row],
      pointer: ON_PINNED_ROW,
    }))
    expect(ids(hits)).toEqual(['root-lane'])
  })

  it('keeps a pinned drag on its own container\'s unpinned row in the Flat lane, so the pins are not reordered', () => {
    // The Flat lane ("Group by kind" off) registers no folder target around its
    // rows, so the unpinned row under the pointer is inside no eligible target.
    // The nearest-edge fallback must not hand the drop to the pinned row above.
    const host = newRoot()
    const pinnedA = container('pinned-session:flat:a', rect(100, 140), host,
      { type: 'pinned-session', key: 'a', container: 'flat' })
    const pinnedB = container('pinned-session:flat:b', rect(140, 180), host,
      { type: 'pinned-session', key: 'b', container: 'flat' })
    const row = container('manual-session:flat:u1', rect(180, 220), host,
      { type: 'manual-session', key: 'u1', container: 'flat' })
    const hits = sidebarCollision(args({
      active: { type: 'session', key: 'a', pinned: true, container: 'flat' },
      containers: [pinnedA, pinnedB, row],
      pointer: { x: 50, y: 200 },
    }))
    expect(ids(hits)).toEqual(['manual-session:flat:u1'])
  })

  it('never resolves to another container\'s row when no eligible droppable contains the pointer', () => {
    // The long-lane shape: the root lane is only viewport-tall and the unfiled
    // bucket under it has collapsed to zero height, so the unfiled row under the
    // pointer sits inside no eligible target. Before the pane step read only the
    // pane, it read every droppable and handed the drop to this row, which the
    // drop handler ignores for a session from another folder.
    for (const type of ['manual-session', 'pinned-session'] as const) {
      const laneHost = newRoot()
      const lane = container('root-lane', rect(0, 100), laneHost, { type: 'folder-drop', folderId: null })
      const bucket = container('root-group', rect(100, 100), nodeOf(lane), { type: 'folder-drop', folderId: null })
      const row = container(`${type}:list:u1`, rect(300, 340), nodeOf(bucket), { type, key: 'u1', container: 'root' })
      const hits = sidebarCollision(args({
        active: { type: 'session', key: 'k1', pinned: type === 'pinned-session', container: 'f1' },
        containers: [lane, bucket, row],
        pointer: { x: 50, y: 320 },
      }))
      expect(ids(hits), type).not.toContain(`${type}:list:u1`)
      expect(ids(hits)[0], type).toBe('root-group')
    }
  })
})

describe('sidebarCollision — the chat-pane zone', () => {
  it('wins when the pointer is inside the pane and inside no sidebar droppable', () => {
    const laneHost = newRoot()
    const lane = container('root-lane', rect(0, 800, 0, 240), laneHost, { type: 'folder-drop', folderId: null })
    const pane = container('chat-pane-ref', rect(0, 900, 300, 1200), newRoot(), { type: 'chat-pane-ref' })
    const hits = sidebarCollision(args({
      active: { type: 'session', key: 'k1' },
      containers: [lane, pane],
      pointer: { x: 700, y: 400 },
    }))
    expect(ids(hits)).toEqual(['chat-pane-ref'])
  })

  it('hands a pointer inside a Split View pane to that pane, not to the nearest sidebar row', () => {
    const laneHost = newRoot()
    const lane = container('root-lane', rect(0, 800, 0, 240), laneHost, { type: 'folder-drop', folderId: null })
    const split = container('split-pane:l1', rect(0, 900, 300, 1200), newRoot(), { type: 'split-pane', show: null })
    const hits = sidebarCollision(args({
      active: { type: 'session', key: 'k1', container: 'f1' },
      containers: [lane, split],
      pointer: { x: 700, y: 400 },
    }))
    expect(ids(hits)).toEqual(['split-pane:l1'])
  })

  it('loses to an eligible pinned target that contains the pointer, even when the pane overlaps it', () => {
    const { lane, pinned } = pinnedWorld()
    // The pane is listed FIRST and spans the whole sidebar, so neither incoming
    // order nor geometry can be what hands the drop to the sidebar.
    const pane = container('chat-pane-ref', rect(0, 3000, 0, 2000), newRoot(), { type: 'chat-pane-ref' })
    const hits = sidebarCollision(args({
      active: { type: 'session', key: 'k1', pinned: true, container: 'root' },
      containers: [pane, lane, pinned],
      pointer: ON_PINNED_ROW,
    }))
    expect(ids(hits)).not.toContain('chat-pane-ref')
    expect(ids(hits)[0]).toBe('pinned-session:list:k2')
  })

  it('loses to the unpinned Flat row under a pinned drag, even when the pane lies under the drawer', () => {
    // The narrow Sessions drawer is drawn over the chat pane, so the pointer on
    // the row is inside the pane's rect too. The row must win, as on main, or
    // the drop adds the session to the open chat's draft.
    const host = newRoot()
    const pane = container('chat-pane-ref', rect(0, 3000, 0, 2000), newRoot(), { type: 'chat-pane-ref' })
    const pinnedB = container('pinned-session:flat:b', rect(140, 180), host,
      { type: 'pinned-session', key: 'b', container: 'flat' })
    const row = container('manual-session:flat:u1', rect(180, 220), host,
      { type: 'manual-session', key: 'u1', container: 'flat' })
    const hits = sidebarCollision(args({
      active: { type: 'session', key: 'a', pinned: true, container: 'flat' },
      containers: [pane, pinnedB, row],
      pointer: { x: 50, y: 200 },
    }))
    expect(ids(hits)).toEqual(['manual-session:flat:u1'])
  })

  it('loses to another container\'s row that holds the pointer, even when the pane lies under it', () => {
    // The long-lane shape again, with the pane under the drawer: the unfiled row
    // under the pointer is in no eligible target, yet it is still the sidebar,
    // so the drop falls through to the nearest sidebar target and not the pane.
    for (const type of ['manual-session', 'pinned-session'] as const) {
      const laneHost = newRoot()
      const pane = container('chat-pane-ref', rect(0, 3000, 0, 2000), newRoot(), { type: 'chat-pane-ref' })
      const lane = container('root-lane', rect(0, 100), laneHost, { type: 'folder-drop', folderId: null })
      const bucket = container('root-group', rect(100, 100), nodeOf(lane), { type: 'folder-drop', folderId: null })
      const row = container(`${type}:list:u1`, rect(300, 340), nodeOf(bucket), { type, key: 'u1', container: 'root' })
      const hits = sidebarCollision(args({
        active: { type: 'session', key: 'k1', pinned: type === 'pinned-session', container: 'f1' },
        containers: [pane, lane, bucket, row],
        pointer: { x: 50, y: 320 },
      }))
      expect(ids(hits), type).not.toContain('chat-pane-ref')
      expect(ids(hits)[0], type).toBe('root-group')
    }
  })
})

describe('sidebarCollision — pointer-less (keyboard) session drags', () => {
  it('with no sidebar droppable, degrades to closestCenter over every droppable', () => {
    // The only sidebar droppable is an INELIGIBLE pinned target, so the sidebar set
    // is empty; the fallback ranks everything, pane included, by centre distance.
    const pinned = container('pinned-session:list:k2', rect(0, 40, 0, 240), newRoot(),
      { type: 'pinned-session', key: 'k2', container: 'root' })
    const pane = container('chat-pane-ref', rect(0, 900, 300, 1200), newRoot(), { type: 'chat-pane-ref' })
    const nearPane = sidebarCollision(args({
      active: { type: 'session', key: 'k1' },
      containers: [pinned, pane],
      pointer: null,
      collisionRect: rect(440, 460, 730, 770),
    }))
    expect(ids(nearPane)).toEqual(['chat-pane-ref', 'pinned-session:list:k2'])
  })

  it('with a sidebar droppable present, never resolves to the pane, however close its centre is', () => {
    const folder = container('folder-drop:f1', rect(0, 40, 0, 240), newRoot(), { type: 'folder-drop', folderId: 'f1' })
    const pane = container('chat-pane-ref', rect(0, 900, 300, 1200), newRoot(), { type: 'chat-pane-ref' })
    const hits = sidebarCollision(args({
      active: { type: 'session', key: 'k1' },
      containers: [pane, folder],
      pointer: null,
      // Dead centre on the pane.
      collisionRect: rect(440, 460, 730, 770),
    }))
    expect(ids(hits)).toEqual(['folder-drop:f1'])
  })
})

describe('sidebarCollision — a pointer inside no droppable', () => {
  it('falls back to the nearest sidebar droppable by edge, never the pane even when its edge is nearer', () => {
    const near = container('folder-drop:near', rect(0, 40, 0, 240), newRoot(), { type: 'folder-drop', folderId: 'near' })
    const far = container('folder-drop:far', rect(200, 240, 0, 240), newRoot(), { type: 'folder-drop', folderId: 'far' })
    const pane = container('chat-pane-ref', rect(0, 900, 300, 1200), newRoot(), { type: 'chat-pane-ref' })
    // x=299 sits 1px left of the pane and 59px right of both folders.
    const hits = sidebarCollision(args({
      active: { type: 'session', key: 'k1' },
      containers: [pane, far, near],
      pointer: { x: 299, y: 20 },
    }))
    expect(ids(hits)).not.toContain('chat-pane-ref')
    expect(ids(hits)).toEqual(['folder-drop:near', 'folder-drop:far'])
  })

  it('never falls back to a Split View pane, even when its edge is nearer', () => {
    const near = container('folder-drop:near', rect(0, 40, 0, 240), newRoot(), { type: 'folder-drop', folderId: 'near' })
    const pane = container('split-pane:l1', rect(0, 900, 300, 1200), newRoot(), { type: 'split-pane', show: null })
    const hits = sidebarCollision(args({
      active: { type: 'session', key: 'k1' },
      containers: [pane, near],
      pointer: { x: 299, y: 20 },
    }))
    expect(ids(hits)).toEqual(['folder-drop:near'])
  })
})
