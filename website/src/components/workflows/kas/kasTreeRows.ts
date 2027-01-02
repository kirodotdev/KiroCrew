/**
 * The rows a steps tree draws, planned from a run's (or a plan's) node tree:
 * one row per step, watch and group a person reads, each with the tree lines
 * to the left of its name. Pure, so the tree's shape is tested without a DOM.
 *
 * A plain sequence is a grouping a person never acts on, so it dissolves into
 * its children, except as a parallel's branch, where it is the branch: a branch
 * of one step is drawn as that step's row on a fork off the parallel's line,
 * and a longer one as a branch row whose steps hang off the branch's own,
 * thicker spine, so a step that runs after a fan inside the branch reads as
 * below the fan and not as one more parallel sibling. An included workflow is
 * kept as one row with its steps one level deeper.
 *
 *   plan
 *   verify-loop            ↻ 1/3
 *   ├ implement
 *   └ checks               parallel
 *     ├ test-behavior
 *     └ multi-model-review branch
 *       ┣ reviews          parallel
 *       ┃ ├ review-a
 *       ┃ └ review-b
 *       ┗ aggregate
 */
import type { KasRunNode } from '../../../api/client'
import { loopBodyChildren } from './kasModel'

/**
 * One indent column of a row, left to right. `through` is a line passing the
 * row, `tee` a line with a stub into the row, `elbow` a line that ends at the
 * row with a stub; the `fork-` lanes are a parallel's branch entries and the
 * `b-` lanes a long branch's spine, drawn thicker; `empty` draws nothing.
 */
export type KasTreeLane =
  | 'empty'
  | 'through'
  | 'tee'
  | 'elbow'
  | 'p-through'
  | 'fork-tee'
  | 'fork-elbow'
  | 'b-through'
  | 'b-tee'
  | 'b-elbow'

/** What a row stands for: a step, a watch, or one of the groups a person reads. */
export type KasTreeRowKind = 'step' | 'watch' | 'repeat' | 'parallel' | 'branch' | 'include' | 'group'

/** One drawn row of a steps tree. */
export interface KasTreeRow {
  kind: KasTreeRowKind
  /** The node whose name and state the row shows. */
  node: KasRunNode
  /** The indent columns before its name, left to right. */
  lanes: KasTreeLane[]
  /** The repeat a loop-body row belongs to, for the step's pass pager. */
  loop: KasRunNode | null
  /** The innermost included workflow's id, whose `id/` prefix the name drops. */
  includeId: string | null
  /** The paths of the included workflows the row sits in, outermost first; the
   *  row is drawn only while every one of them is open. */
  includePath: string[]
}

/** Rows past this many are not drawn, so a hostile tree cannot hang the page. */
const MAX_TREE_ROWS = 5000
const MAX_TREE_DEPTH = 32

interface Scope {
  loop: KasRunNode | null
  includeId: string | null
  includePath: string[]
}

/** A sequence a person did not put there on purpose: not an included workflow. */
function isPlainSequence(node: KasRunNode): boolean {
  return node.type === 'sequence' && !node.include
}

/** `nodes` with every plain sequence replaced by its children, recursively. */
function dissolve(nodes: readonly KasRunNode[], depth = 0): KasRunNode[] {
  if (depth > MAX_TREE_DEPTH) return []
  return nodes.flatMap(node => (isPlainSequence(node) ? dissolve(node.children, depth + 1) : [node]))
}

/** The rows of `nodes`, in drawing order. */
export function planTreeRows(nodes: readonly KasRunNode[]): KasTreeRow[] {
  const rows: KasTreeRow[] = []

  const push = (row: KasTreeRow) => {
    if (rows.length < MAX_TREE_ROWS) rows.push(row)
  }

  /** Nodes that run one after another, on a plain line (`seq`) or a branch's spine. */
  const walkSequence = (list: readonly KasRunNode[], depth: number, ancestors: KasTreeLane[], spine: boolean, scope: Scope) => {
    list.forEach((node, i) => {
      const last = i === list.length - 1
      const own: KasTreeLane = spine ? (last ? 'b-elbow' : 'b-tee') : last ? 'elbow' : 'tee'
      const below: KasTreeLane = last ? 'empty' : spine ? 'b-through' : 'through'
      const lanes = depth === 0 ? [] : [...ancestors, own]
      const childLanes = depth === 0 ? [] : [...ancestors, below]
      pushNode(node, lanes, childLanes, depth, scope)
    })
  }

  const pushNode = (node: KasRunNode, lanes: KasTreeLane[], childLanes: KasTreeLane[], depth: number, scope: Scope) => {
    if (depth > MAX_TREE_DEPTH || rows.length >= MAX_TREE_ROWS) return
    const base = { node, lanes, loop: scope.loop, includeId: scope.includeId, includePath: scope.includePath }
    if (node.include) {
      push({ ...base, kind: 'include' })
      walkSequence(dissolve(node.children), depth + 1, childLanes, false, {
        ...scope,
        includeId: node.id,
        includePath: [...scope.includePath, node.path],
      })
      return
    }
    if (node.type === 'step') {
      push({ ...base, kind: 'step' })
      return
    }
    if (node.type === 'watch') {
      push({ ...base, kind: 'watch' })
      return
    }
    if (node.type === 'repeat') {
      push({ ...base, kind: 'repeat' })
      walkSequence(dissolve(loopBodyChildren(node)), depth + 1, childLanes, false, { ...scope, loop: node })
      return
    }
    if (node.type === 'parallel') {
      push({ ...base, kind: 'parallel' })
      node.children.forEach((branch, j) => {
        const last = j === node.children.length - 1
        const branchLanes: KasTreeLane[] = [...childLanes, last ? 'fork-elbow' : 'fork-tee']
        const bodyLanes: KasTreeLane[] = [...childLanes, last ? 'empty' : 'p-through']
        const body = isPlainSequence(branch) ? dissolve(branch.children) : [branch]
        if (body.length === 1) {
          // A branch of one step is that step's row, on its fork.
          pushNode(body[0], branchLanes, bodyLanes, depth + 1, scope)
          return
        }
        push({ ...base, node: branch, lanes: branchLanes, kind: 'branch' })
        walkSequence(body, depth + 2, bodyLanes, true, scope)
      })
      return
    }
    // A group of a kind this tree has no row for: its name, then its children.
    push({ ...base, kind: 'group' })
    walkSequence(dissolve(node.children), depth + 1, childLanes, false, scope)
  }

  walkSequence(dissolve(nodes), 0, [], false, { loop: null, includeId: null, includePath: [] })
  return rows
}
