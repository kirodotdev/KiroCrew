/**
 * Which harnesses get a row: Kiro CLI has none of its own while Kiro Agent can be
 * picked and a Kiro CLI pick would run on it, because Kiro Agent's Engine control
 * already runs on kiro-cli (docs/decisions/2026-10-28-a-kiro-cli-choice-runs-on-kas.md).
 * Where a Kiro CLI pick keeps the v2 launch, the row stays.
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
        kiroCliRunsOnKas: true,
      })
      expect(rows, current).toEqual([ACP_BACKEND_KAS, 'claude'])
    }
  })

  it('keeps the Kiro CLI row when a Kiro CLI pick keeps the v2 launch here', () => {
    // A kiro-cli without v3, or the bundle route: Kiro CLI is not Kiro Agent here.
    const { rows } = harnessList({
      backends: [probeRow('kiro'), { ...probeRow('kas'), installed: 'missing' }, probeRow('claude')],
      selectable: ['kiro', 'kas', 'claude'],
      current: 'claude',
      kiroCliRunsOnKas: false,
    })
    expect(rows).toEqual([ACP_BACKEND_KAS, ACP_BACKEND_KIRO, 'claude'])
  })

  it('keeps the Kiro CLI row when it is the saved choice', () => {
    const { rows } = harnessList({
      backends: [probeRow('kiro'), probeRow('kas'), probeRow('claude')],
      selectable: ['kiro', 'kas', 'claude'],
      current: ACP_BACKEND_KIRO,
      kiroCliRunsOnKas: true,
    })
    expect(rows).toEqual([ACP_BACKEND_KAS, ACP_BACKEND_KIRO, 'claude'])
  })

  it('keeps the Kiro CLI row when the schema does not offer Kiro Agent', () => {
    const { rows } = harnessList({
      backends: [probeRow('kiro'), probeRow('claude')],
      selectable: ['kiro', 'claude'],
      current: 'claude',
      kiroCliRunsOnKas: true,
    })
    expect(rows).toEqual([ACP_BACKEND_KIRO, 'claude'])
  })

  it('keeps the Kiro CLI row when the probe says Kiro Agent is not selectable', () => {
    const { rows } = harnessList({
      backends: [probeRow('kiro'), probeRow('kas', false), probeRow('claude')],
      selectable: undefined,
      current: 'claude',
      kiroCliRunsOnKas: true,
    })
    expect(rows).toEqual([ACP_BACKEND_KIRO, 'claude'])
  })
})
