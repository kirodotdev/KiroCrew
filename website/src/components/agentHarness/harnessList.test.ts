/**
 * Which harnesses get a row: the removed Kiro CLI harness has none, since a saved
 * Kiro CLI choice runs on Kiro Agent (the 2026-12-17 decision entry that drops
 * kiro-cli). Only a `current` that still names it keeps a row.
 */
import { describe, it, expect } from 'vitest'
import { ACP_BACKEND_KAS, ACP_BACKEND_KIRO } from '../../api/acpBackend'
import { harnessList } from './harnessList'

const probeRow = (id: string, selectable = true) => ({
  id,
  policy_id: id,
  selectable,
  installed: 'installed',
  missing_components: [],
  install_command: '',
  restart_required: false,
})

describe('harnessList Kiro CLI row', () => {
  it('lists no Kiro CLI row while Kiro Agent is offered and a Kiro CLI pick runs on it', () => {
    for (const current of [ACP_BACKEND_KAS, 'claude']) {
      const { rows } = harnessList({
        backends: [probeRow('kiro'), probeRow('kas'), probeRow('claude')],
        selectable: ['kiro', 'kas', 'claude'],
        current,
      })
      expect(rows, current).toEqual([ACP_BACKEND_KAS, 'claude'])
    }
  })

  it('lists no Kiro CLI row whatever kiro-cli or the policy says', () => {
    // The Kiro CLI harness is removed: no row when Kiro Agent is missing on this
    // host, not offered by the schema, or not selectable in the probe.
    const cases = [
      {
        backends: [probeRow('kiro'), { ...probeRow('kas'), installed: 'missing' }, probeRow('claude')],
        selectable: ['kas', 'claude'],
        want: [ACP_BACKEND_KAS, 'claude'],
      },
      { backends: [probeRow('kiro'), probeRow('claude')], selectable: ['kiro', 'claude'], want: ['claude'] },
      { backends: [probeRow('kiro'), probeRow('kas', false), probeRow('claude')], selectable: undefined, want: ['claude'] },
    ]
    for (const { backends, selectable, want } of cases) {
      const { rows } = harnessList({ backends, selectable, current: 'claude' })
      expect(rows).toEqual(want)
    }
  })

  it('keeps a row for a current that still names Kiro CLI, so the panel lists what is active', () => {
    const { rows } = harnessList({
      backends: [probeRow('kas'), probeRow('claude')],
      selectable: ['kas', 'claude'],
      current: ACP_BACKEND_KIRO,
    })
    expect(rows).toEqual([ACP_BACKEND_KAS, 'claude', ACP_BACKEND_KIRO])
  })
})
