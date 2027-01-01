/**
 * RestartRequiredBadge — the restart hint must come from the schema, nothing else.
 *
 * The whole point of the flag is that a page cannot claim a restart the backend
 * did not declare, so the tests below pin both directions: a field marked
 * `requiresRestart` shows the pill, and a hot field, an unknown path, and a
 * schema that has not loaded yet all show NOTHING.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import { PartRestartNote, RestartRequiredBadge, SchemaRestartBadge, partRestartFromRows, partRestartWords, schemaRequiresRestart } from './RestartRequiredBadge'
import type { SchemaEntry } from './resolveSettingRef'
import { i18next } from '../../i18n/all'
import { i18nT } from '../../i18n/t'
import zh from '../../i18n/locales/zh-CN.json'

// The hook is mocked so the component needs no QueryClientProvider. `hookSchema`
// stands in for the fetch result; a test flips it to exercise the loading case.
let hookSchema: Map<string, SchemaEntry> | undefined
let hookError: Error | null = null
vi.mock('./useConfigSchema', () => ({
  useConfigSchema: () => hookSchema,
  useConfigSchemaQuery: () => ({ schema: hookSchema, error: hookError }),
}))

beforeEach(() => {
  hookSchema = undefined
  hookError = null
})

function entry(path: string, requiresRestart?: boolean): SchemaEntry {
  return { path, type: 'string', ...(requiresRestart ? { requiresRestart } : {}) }
}

const SCHEMA = new Map<string, SchemaEntry>([
  ['dashboard.url', entry('dashboard.url', true)],
  ['session.pool_size', entry('session.pool_size')],
])

describe('schemaRequiresRestart', () => {
  it('is true only for an entry the backend flagged', () => {
    expect(schemaRequiresRestart('dashboard.url', SCHEMA)).toBe(true)
    expect(schemaRequiresRestart('session.pool_size', SCHEMA)).toBe(false)
  })

  it('is false for an unknown path and for a schema that has not loaded', () => {
    expect(schemaRequiresRestart('nope.nope', SCHEMA)).toBe(false)
    expect(schemaRequiresRestart('dashboard.url', undefined)).toBe(false)
  })
})

describe('<SchemaRestartBadge>', () => {
  it('renders the pill for a boot-only field', () => {
    const { queryByTestId } = render(<SchemaRestartBadge configKey="dashboard.url" schemaIndex={SCHEMA} />)
    expect(queryByTestId('restart-required-badge')).not.toBeNull()
  })

  it('renders nothing for a field that hot-reloads', () => {
    const { container, queryByTestId } = render(
      <SchemaRestartBadge configKey="session.pool_size" schemaIndex={SCHEMA} />,
    )
    expect(queryByTestId('restart-required-badge')).toBeNull()
    expect(container.innerHTML).toBe('')
  })

  it('renders nothing for a path absent from the schema', () => {
    const { queryByTestId } = render(<SchemaRestartBadge configKey="not.a.field" schemaIndex={SCHEMA} />)
    expect(queryByTestId('restart-required-badge')).toBeNull()
  })

  it('falls back to the hook when no schemaIndex prop is given', () => {
    hookSchema = SCHEMA
    const { queryByTestId } = render(<SchemaRestartBadge configKey="dashboard.url" />)
    expect(queryByTestId('restart-required-badge')).not.toBeNull()
  })

  it('shows no hint while the schema is still loading', () => {
    // A slow fetch must not produce a pessimistic hint: unknown != restart.
    hookSchema = undefined
    const { queryByTestId } = render(<SchemaRestartBadge configKey="dashboard.url" />)
    expect(queryByTestId('restart-required-badge')).toBeNull()
  })
})

describe('<RestartRequiredBadge>', () => {
  it('carries a translated label and an explanatory title', () => {
    const { getByTestId } = render(<RestartRequiredBadge />)
    const el = getByTestId('restart-required-badge')
    // i18nT resolves against the real catalog, so the key must not leak through.
    expect(el.textContent?.trim()).not.toContain('components.restartRequiredBadge')
    expect(el.getAttribute('title')).toBeTruthy()
  })

  it('says when the setting applies, not that a change is waiting', () => {
    // The pill shows whenever the field is boot-only, saved change or not.
    const { getByTestId } = render(<RestartRequiredBadge />)
    expect(getByTestId('restart-required-badge').textContent?.trim()).toBe('takes effect after a restart')
  })

  it('surfaces a failed schema fetch as an ErrorNotice instead of a silent nothing', () => {
    // A fetch failure is not "hot": the badge cannot answer, and swallowing that
    // into null would strip every boot-only field of its hint with no signal.
    hookSchema = undefined
    hookError = new Error('Config schema fetch failed: 500')
    try {
      const { getByTestId, queryByTestId } = render(<SchemaRestartBadge configKey="dashboard.url" />)
      expect(getByTestId('restart-required-badge-error')).toBeInTheDocument()
      expect(queryByTestId('restart-required-badge')).toBeNull()
    } finally {
      hookError = null
    }
  })

  it('ignores the fetch error when a schemaIndex prop answers the question', () => {
    hookError = new Error('Config schema fetch failed: 500')
    try {
      const { getByTestId, queryByTestId } = render(
        <SchemaRestartBadge configKey="dashboard.url" schemaIndex={SCHEMA} />,
      )
      expect(getByTestId('restart-required-badge')).toBeInTheDocument()
      expect(queryByTestId('restart-required-badge-error')).toBeNull()
    } finally {
      hookError = null
    }
  })
})

describe('a field that restarts one part alone', () => {
  const PART_SCHEMA = new Map<string, SchemaEntry>([
    [
      'cron.max_workers',
      {
        path: 'cron.max_workers',
        type: 'integer',
        restartsComponent: 'cron_pool',
      },
    ],
  ])

  it('names the part and what restarting it interrupts, not a gateway restart', () => {
    const { queryByTestId } = render(
      <SchemaRestartBadge configKey="cron.max_workers" schemaIndex={PART_SCHEMA} />,
    )
    expect(queryByTestId('restart-required-badge')).toBeNull()
    const badge = queryByTestId('restarts-part-badge')
    expect(badge?.textContent).toBe('Changing this restarts the cron worker pool')
    // Not on hover only: the one thing a user notices is text beside the badge, and
    // the rest opens from a tip that Tab or a tap reaches.
    expect(badge?.getAttribute('title')).toBeNull()
    const consequence = queryByTestId('restarts-part-consequence')
    expect(consequence?.textContent?.trim()).toBe(i18nT('components.restartRequiredBadge.parts.cron_pool.consequence'))
    const tip = screen.getByRole('button', { name: i18nT('components.infoTip.more_information') })
    fireEvent.focus(tip)
    expect(screen.getByRole('tooltip').textContent).toBe(i18nT('components.restartRequiredBadge.parts.cron_pool.interrupts'))
  })

  it('says the shared MCP servers\' restart fails open tool calls and asks again for a sign-in held only in memory', () => {
    const words = partRestartWords('mcp_broker')
    expect(words?.consequence).toMatch(/tool calls .* fail/)
    expect(words?.consequence).toMatch(/sign-in only in memory asks for it again/)
  })

  it('names a gateway-wide reach only when a preview row says so', () => {
    const rows = [
      { field: 'restarts_part', part: 'mcp_broker' },
      { field: 'restart_interrupts', part: 'mcp_broker' },
    ]
    const narrow = partRestartFromRows(rows)
    expect(narrow?.wide).toBe(false)
    const wide = partRestartFromRows([...rows, { field: 'restart_scope', part: 'mcp_broker' }])
    expect(wide?.wide).toBe(true)
    render(<PartRestartNote words={wide!.words} wide testId="note" />)
    expect(screen.getByTestId('note-scope').textContent).toBe(i18nT('components.restartRequiredBadge.gateway_wide'))
    expect(partRestartFromRows([{ field: 'restarts_part', part: 'a_newer_part' }])).toBeNull()
  })

  it('words the part from the reader\'s catalog, not the backend\'s English', async () => {
    await i18next.changeLanguage('zh-CN')
    try {
      const { queryByTestId } = render(
        <SchemaRestartBadge configKey="cron.max_workers" schemaIndex={PART_SCHEMA} />,
      )
      expect(queryByTestId('restarts-part-badge')?.textContent).toBe(
        zh.components.restartRequiredBadge.parts.cron_pool.label,
      )
    } finally {
      await i18next.changeLanguage('en')
    }
  })

  it('shows no hint for a part this bundle has no words for, rather than a wrong one', () => {
    const unknown = new Map<string, SchemaEntry>([
      ['x.y', { path: 'x.y', type: 'integer', restartsComponent: 'a_part_from_a_newer_backend' }],
    ])
    const { container } = render(<SchemaRestartBadge configKey="x.y" schemaIndex={unknown} />)
    expect(container.textContent).toBe('')
  })

  it('has words for every part', () => {
    for (const name of ['cron_pool', 'kas_engines', 'mcp_broker', 'mcp_subscriptions']) {
      const words = partRestartWords(name)
      expect(words?.label).toBeTruthy()
      expect(words?.consequence).toBeTruthy()
      expect(words?.interrupts).toBeTruthy()
    }
    expect(partRestartWords('toString')).toBeUndefined()
  })

  it('is not a restart-required field', () => {
    expect(schemaRequiresRestart('cron.max_workers', PART_SCHEMA)).toBe(false)
  })
})
