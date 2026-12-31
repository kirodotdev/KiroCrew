import { readFileSync, readdirSync } from 'node:fs'
import { join } from 'node:path'

import { frecencyScore, recordUse, _clearUsageForTest, type UsageMap } from './frecency'
import { rankRootRows, ROOT_GROUPS, type RootRow } from './rootIndex'

/**
 * Unit tests for the Command Bar root index and its frecency ranking.
 *
 * The root is the surface whose cost the whole design rests on, so two of these
 * are ratchets rather than behaviour checks: the root must stay purely local, and
 * a group must not be able to crowd out the others.
 */

function row(over: Partial<RootRow> = {}): RootRow {
  return { id: over.title ?? 'r', title: 'Row', group: 'commands', kind: 'invoke', ...over }
}

const DAY = 24 * 60 * 60 * 1000

describe('frecencyScore', () => {
  it('scores an unused row zero so a first-time row ranks on match quality alone', () => {
    expect(frecencyScore(undefined)).toBe(0)
    expect(frecencyScore({ count: 0, last: Date.now() })).toBe(0)
  })

  it('halves a use every 14 days', () => {
    const now = 100 * DAY
    const fresh = frecencyScore({ count: 1, last: now }, now)
    const aged = frecencyScore({ count: 1, last: now - 14 * DAY }, now)
    expect(fresh).toBeCloseTo(1, 6)
    expect(aged).toBeCloseTo(0.5, 6)
  })

  it('prefers frequency at equal recency and recency at equal frequency', () => {
    const now = 100 * DAY
    expect(frecencyScore({ count: 5, last: now }, now)).toBeGreaterThan(
      frecencyScore({ count: 1, last: now }, now),
    )
    expect(frecencyScore({ count: 3, last: now }, now)).toBeGreaterThan(
      frecencyScore({ count: 3, last: now - 30 * DAY }, now),
    )
  })
})

describe('recordUse', () => {
  beforeEach(() => _clearUsageForTest())

  it('increments and persists', () => {
    const once = recordUse('a', 1000)
    expect(once['a']).toEqual({ count: 1, last: 1000 })
    const twice = recordUse('a', 2000, once)
    expect(twice['a']).toEqual({ count: 2, last: 2000 })
  })

  it('survives a storage that throws', () => {
    const setItem = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new Error('quota')
    })
    expect(() => recordUse('a', 1000)).not.toThrow()
    setItem.mockRestore()
  })
})

describe('rankRootRows', () => {
  it('orders an empty query by frecency, not alphabetically', () => {
    const now = 10 * DAY
    const rows = [row({ id: 'z', title: 'Zebra' }), row({ id: 'a', title: 'Apple' })]
    const usage: UsageMap = { z: { count: 9, last: now } }
    expect(rankRootRows(rows, '', usage, now).map(r => r.id)).toEqual(['z', 'a'])
  })

  it('drops rows the query cannot match', () => {
    const rows = [row({ id: 'a', title: 'Restart Dev Fleet' }), row({ id: 'b', title: 'Settings' })]
    expect(rankRootRows(rows, 'restart', {}, 0).map(r => r.id)).toEqual(['a'])
  })

  it("ranks a row with its own matcher by that matcher alone", () => {
    const own = row({ id: 'own', title: 'Restart', keywords: ['reboot'], match: q => (q === 'zzq' ? { score: 7, indices: [1], field: 'title' } : null) })
    expect(rankRootRows([own], 'restart', {}, 0)).toEqual([])
    expect(rankRootRows([own], 'reboot', {}, 0)).toEqual([])
    const [hit] = rankRootRows([own], 'zzq', {}, 0)
    expect([hit.score, hit.indices, hit.matchField]).toEqual([7, [1], 'title'])
  })

  it('prices and draws an own-matcher hit off the title like any other row', () => {
    const viaSynonym = row({ id: 'kw', title: 'Mode', match: () => ({ score: 100, indices: [], field: 'keyword', matchedKeyword: 'theme' }) })
    const [kw] = rankRootRows([viaSynonym], 'theme', {}, 0)
    expect([kw.score, kw.matchField, kw.matchedKeyword]).toEqual([60, 'keyword', 'theme'])

    const viaDetail = row({ id: 'sub', title: 'Mode', subtitle: 'Display · Light or dark', match: () => ({ score: 30, indices: [], field: 'subtitle', discounted: true }) })
    const [sub] = rankRootRows([viaDetail], 'Dark', {}, 0)
    // Already discounted by the matcher, so not discounted twice.
    expect([sub.score, sub.matchField, sub.subtitleIndices]).toEqual([30, 'subtitle', [19, 20, 21, 22]])
  })

  it('returns highlight indices for a title match and none for an alias match', () => {
    const rows = [row({ id: 'a', title: 'Restart', keywords: ['reboot'] })]
    expect(rankRootRows(rows, 'res', {}, 0)[0].indices).toEqual([0, 1, 2])
    expect(rankRootRows(rows, 'reboot', {}, 0)[0].indices).toEqual([])
  })

  it('lets habit break a near tie but not beat a clearly better match', () => {
    const now = 10 * DAY
    const rows = [
      row({ id: 'used', title: 'Search Sessions' }),
      row({ id: 'exact', title: 'Se' }),
    ]
    const usage: UsageMap = { used: { count: 4, last: now } }
    // Exact-match on a never-used row still wins.
    expect(rankRootRows(rows, 'se', usage, now)[0].id).toBe('exact')
    // With no exact competitor, the used row leads.
    const near = [row({ id: 'used', title: 'Search Sessions' }), row({ id: 'cold', title: 'Search Skills' })]
    expect(rankRootRows(near, 'search s', usage, now)[0].id).toBe('used')
  })

  it('ranks a query by score across groups, so the best match is not held under its group', () => {
    // The bug this pins: group order is the IDLE page's filing order, and applying it
    // to a query result too makes the group the first sort key. Typing `dev fle` put
    // a contributed command that matched only through its subtitle above the app the
    // reader was spelling out, because `commands` files before `apps`.
    const rows = [
      row({
        id: 'approve',
        title: 'Approve and merge all PRs',
        subtitle: 'Merge every ready pull request behind a link, approving first where allowed',
        group: 'commands',
      }),
      row({ id: 'fleet', title: 'Dev Fleet', group: 'apps' }),
    ]
    const ranked = rankRootRows(rows, 'dev fle', {}, 0)
    // Both rows match — the command only via its subtitle — and the app scores higher.
    expect(ranked.map(r => r.id)).toEqual(['fleet', 'approve'])
    const [app, command] = ranked
    expect(app.score).toBeGreaterThan(command.score)
    expect(command.matchField).toBe('subtitle')
  })

  it("ranks a Customize tab below the reader's own sessions that hold the typed text", () => {
    const order = (query: string, tab: string, own: string, group: RootRow['group'] = 'recent', usage: UsageMap = {}) =>
      rankRootRows([row({ id: 'tab', title: tab, group: 'customize' }), row({ id: 'own', title: own, group })], query, usage, DAY).map(r => r.id)
    expect(order('bot', 'Bots', 'Bot setup')).toEqual(['own', 'tab'])
    expect(order('agent', 'Custom agents', 'Fix the agent login')).toEqual(['own', 'tab'])
    expect(order('bot', 'Bots', 'Bot setup', 'attention')).toEqual(['own', 'tab'])
    // Also when the tab was opened from the bar before.
    expect(order('bot', 'Bots', 'Bot setup', 'recent', { tab: { count: 9, last: DAY } })).toEqual(['own', 'tab'])
    // Letters that only stand scattered in a title do not push the tab down.
    expect(order('bot', 'Bots', 'Big report')).toEqual(['tab', 'own'])
    // The title is read as the matcher reads it: a full-width "bot" and a missing accent fold.
    expect(order('\uff42\uff4f\uff54', 'Bots', 'Bot setup')).toEqual(['own', 'tab'])
    expect(order('competences', 'Compétences', 'Compétences de mars')).toEqual(['own', 'tab'])
  })

  it("keeps the best Customize tabs under the cap below one of the reader's own sessions", () => {
    const tabs = ['Bots', 'Custom agents', 'Hooks', 'Kiro Powers', 'MCP Servers', 'Prompts', 'Skills', 'Steering']
    const rows = [...tabs.map(title => row({ title, group: 'customize' })), row({ title: 'Review deployment logs', group: 'recent' })]
    expect(rankRootRows(rows, 's', {}, DAY).map(r => r.title))
      .toEqual(['Review deployment logs', 'Skills', 'Steering', 'MCP Servers', 'Bots', 'Custom agents', 'Hooks'])
  })

  it('still files the SAME rows into group blocks on an empty query', () => {
    // The other half of the split, and the guard on it. Frecency is what makes the
    // regroup load-bearing here: the app is used daily so it OUTSCORES the command,
    // and score order alone would open the launcher on it. What a launcher opens on
    // is the product decision the block order carries, so the idle page keeps it.
    const now = 10 * DAY
    const rows = [
      row({
        id: 'approve',
        title: 'Approve and merge all PRs',
        subtitle: 'Merge every ready pull request behind a link, approving first where allowed',
        group: 'commands',
      }),
      row({ id: 'fleet', title: 'Dev Fleet', group: 'apps' }),
    ]
    const usage: UsageMap = { fleet: { count: 9, last: now } }
    const idle = rankRootRows(rows, '', usage, now)
    expect(idle.map(r => r.id)).toEqual(['approve', 'fleet'])
    // Not a tie broken by group: the app genuinely scores higher and is still second.
    expect(idle[1].score).toBeGreaterThan(idle[0].score)
  })

  it('lets frecency lift a row over an earlier group once a query ranks them', () => {
    // Habit and group order used to be unable to disagree under a query: the regroup
    // ran last, so a boost could only move a row inside its own block. A used app row
    // now outranks a cold command row on the strength of the boost alone.
    const now = 10 * DAY
    const rows = [
      row({ id: 'cmd', title: 'Deploy notes', group: 'commands' }),
      row({ id: 'app', title: 'Deploy notes', group: 'apps' }),
    ]
    const usage: UsageMap = { app: { count: 6, last: now } }
    expect(rankRootRows(rows, 'deploy', usage, now).map(r => r.id)).toEqual(['app', 'cmd'])
  })

  it('caps each group so one group cannot crowd out the others', () => {
    const many: RootRow[] = []
    for (let i = 0; i < 20; i++) many.push(row({ id: `app${i}`, title: `App ${i}`, group: 'apps' }))
    many.push(row({ id: 'cmd', title: 'App Command', group: 'commands' }))
    const out = rankRootRows(many, 'app', {}, 0)
    expect(out.filter(r => r.group === 'apps')).toHaveLength(6)
    expect(out.some(r => r.id === 'cmd')).toBe(true)
  })

  it('leaves the commands group room for contributed rows beyond its builtins', () => {
    // The group holds the product's own builtins AND whatever an installed app
    // declares. Under one shared cap the six builtins fill it, and an app's row is
    // dropped with nothing on screen saying so — the app installed fine, its
    // manifest was accepted, its row is simply absent. This is the regression adding
    // the crewmates row produced, and the reason the group has a cap of its own.
    const builtins = [
      'New Session',
      'Toggle Theme',
      'Search Sessions',
      'Search Artifacts',
      'Search Folders',
      'Search bots',
    ].map((title, i) => row({ id: `builtin${i}`, title, group: 'commands' }))
    // Demoted, the way `CommandBarOverlay` marks an argument-taking contribution: it
    // sorts last on an empty query, which is exactly where a tight cap removes it.
    const contributed = [
      row({ id: 'app-cmd-a', title: 'Approve all PRs', group: 'commands', idleDemote: true, contributed: true }),
      row({ id: 'app-cmd-b', title: 'Merge all PRs', group: 'commands', idleDemote: true, contributed: true }),
    ]
    const ids = rankRootRows([...builtins, ...contributed], '', {}, 0).map(r => r.id)
    for (const b of builtins) expect(ids).toContain(b.id)
    expect(ids).toContain('app-cmd-a')
    expect(ids).toContain('app-cmd-b')
  })

  it('keeps every contributed row no matter how many builtins the product adds', () => {
    // The boundary itself, stated as a rule rather than as a number: a builtin is not
    // counted, so there is no builtin count at which an app's row starts being dropped.
    // A cap that counted both populations made "we added a row" and "your app lost a
    // row" the same event, and an earlier fix for it -- a wider cap of 8 -- only moved
    // that boundary from six builtins to eight.
    const builtins = Array.from({ length: 30 }, (_, i) =>
      row({ id: `builtin${i}`, title: `Builtin ${i}`, group: 'commands' }),
    )
    const contributed = row({
      id: 'app-cmd',
      title: 'Approve all PRs',
      group: 'commands',
      idleDemote: true,
      contributed: true,
    })
    const ids = rankRootRows([...builtins, contributed], '', {}, 0).map(r => r.id)
    expect(ids).toContain('app-cmd')
  })

  it('ends a capped attention group on the caller\'s overflow row, and lifts the cap on request', () => {
    const rows: RootRow[] = Array.from({ length: 8 }, (_, i) => ({
      id: `attention:s${i}`,
      title: `Blocked ${i}`,
      group: 'attention' as const,
      kind: 'invoke' as const,
    }))
    rows.push({ id: 'command:x', title: 'Toggle Theme', group: 'commands', kind: 'invoke' })
    const attentionOverflowRow = (hidden: number): RootRow => ({
      id: 'attention:more',
      title: `+${hidden} more`,
      group: 'attention',
      kind: 'invoke',
    })

    const capped = rankRootRows(rows, '', {}, 0, { attentionOverflowRow })
    const attention = capped.filter(r => r.group === 'attention').map(r => r.id)
    // The cap of six, then the overflow row last, counting the two it held back.
    expect(attention).toHaveLength(7)
    expect(attention[attention.length - 1]).toBe('attention:more')
    expect(capped.find(r => r.id === 'attention:more')?.title).toBe('+2 more')

    const full = rankRootRows(rows, '', {}, 0, { attentionOverflowRow, attentionExpanded: true })
    expect(full.filter(r => r.group === 'attention').map(r => r.id)).toEqual(rows.slice(0, 8).map(r => r.id))

    // Without the option a cap still hides rows silently, as every other group expects.
    expect(rankRootRows(rows, '', {}, 0).some(r => r.id === 'attention:more')).toBe(false)
  })

  it('still caps CONTRIBUTED command rows, so one app cannot become an index', () => {
    // The cap is not removed, it is pointed at the population it was written for: a
    // page nobody has typed into stays short, and the rest of an app's twenty rows are
    // one keystroke away, because a typed query ranks every row on its match.
    const many = Array.from({ length: 20 }, (_, i) =>
      row({ id: `cmd${i}`, title: `Command ${i}`, group: 'commands', contributed: true }),
    )
    expect(rankRootRows(many, '', {}, 0)).toHaveLength(6)
  })

  it('leaves the product\'s own command list uncapped, which is where it is reviewable', () => {
    // The deliberate consequence of not counting builtins, pinned so it is a decision
    // rather than a discovery. A builtin list long enough to fill the first page is a
    // change in this repository, where the page it lands on is reviewed; an app's rows
    // arrive from a manifest nobody here reads, which is why only those are capped.
    const many = Array.from({ length: 12 }, (_, i) =>
      row({ id: `builtin${i}`, title: `Builtin ${i}`, group: 'commands' }),
    )
    expect(rankRootRows(many, '', {}, 0)).toHaveLength(12)
  })

  it('returns group blocks in launcher order, not in score order', () => {
    // What a launcher leads with is a product decision, so it must not depend on
    // which row happens to score highest — with no usage every score ties and the
    // tiebreak is alphabetical, which floated settings above the commands.
    const rows = [
      row({ id: 's', title: 'Attach screenshots', group: 'settings' }),
      row({ id: 'a', title: 'Beta app', group: 'apps' }),
      row({ id: 'c', title: 'Yankee command', group: 'commands' }),
    ]
    expect(rankRootRows(rows, '', {}, 0).map(r => r.group)).toEqual([
      'commands',
      'apps',
      'settings',
    ])
  })

  it('keeps ranking order inside a group', () => {
    const now = 10 * DAY
    const rows = [
      row({ id: 'cold', title: 'App Cold', group: 'apps' }),
      row({ id: 'hot', title: 'App Hot', group: 'apps' }),
    ]
    const usage: UsageMap = { hot: { count: 5, last: now } }
    expect(rankRootRows(rows, '', usage, now).map(r => r.id)).toEqual(['hot', 'cold'])
  })

  it('holds settings back on an empty query AND holds WEAK matches back under a query', () => {
    const rows: RootRow[] = []
    for (let i = 0; i < 8; i++) {
      rows.push(row({ id: `set${i}`, title: `Setting ${i}`, group: 'settings' }))
    }
    // Idle: settings are a searchable tail, not what the bar opens on.
    expect(rankRootRows(rows, '', {}, 0)).toHaveLength(2)
    // Typed: `set` is a substring of every title, so these are DIRECT hits — the
    // user is naming the group — and rank up to the ordinary per-group cap.
    expect(rankRootRows(rows, 'set', {}, 0)).toHaveLength(6)
  })

  it('caps WEAK settings matches under a query so recovery rows keep their room', () => {
    // The reproduction from #14927: a query that merely scatters across six long
    // setting titles as a subsequence — naming none of them — must not spend six
    // rows and bury the rows beneath settings. The recovery rows the overlay appends
    // after the ranked block live past the fold at the default popup height when
    // settings fill it. Here `archi` subsequence-matches eight settings but names
    // none, so the ranked block keeps only two of them, and the session row that
    // actually carries the typed word is not crowded out.
    const rows: RootRow[] = [
      row({ id: 'sess', title: 'archivist chat', group: 'recent' }),
      ...[
        'Reply threads on bot chat messages',
        'Earlier conversation one decision may carry, in characters',
        'Run a local gateway and reach it here',
        'Link Previews on chat history',
        'Auto-Open Git in Side Panel',
        'Notify when a background chat finishes',
        'Share crash reports to improve the app',
        'Reach the dashboard over a tunnel',
      ].map((title, i) => row({ id: `set${i}`, title, group: 'settings' })),
    ]
    const out = rankRootRows(rows, 'archi', {}, 0)
    // None of the eight settings contains "archi" as a substring, so all are weak
    // and the cap holds them to two regardless of how many fuzzily match.
    expect(out.filter(r => r.group === 'settings')).toHaveLength(2)
    // The row that actually names the typed word survives — not evicted by the tail.
    expect(out.some(r => r.id === 'sess')).toBe(true)
  })

  it('lets a DIRECT settings search surface every matching row under a query', () => {
    // The other half of the weak cap: a query that is a substring of the titles is
    // the user naming the setting, not a scattered miss, so those rows rank up to the
    // ordinary per-group cap. Searching settings on their own name must not be capped
    // to two — e.g. the three Voice "Speed" selects a reader types `speed` to find.
    const rows: RootRow[] = []
    for (let i = 0; i < 5; i++) {
      rows.push(row({ id: `spd${i}`, title: `Speed (provider ${i})`, group: 'settings' }))
    }
    const out = rankRootRows(rows, 'speed', {}, 0)
    expect(out.filter(r => r.group === 'settings')).toHaveLength(5)
  })

  it('opens on commands and apps, with settings behind them', () => {
    // The whole point of the settings idle cap: what a launcher LEADS WITH is a
    // product decision, and with no usage every score ties so the alphabet would
    // otherwise decide. This pins the opening page's composition, not just the cap.
    const rows: RootRow[] = []
    for (let i = 0; i < 4; i++) {
      rows.push(row({ id: `app${i}`, title: `Alpha app ${i}`, group: 'apps' }))
      rows.push(row({ id: `set${i}`, title: `Beta setting ${i}`, group: 'settings' }))
      rows.push(row({ id: `cmd${i}`, title: `Zulu command ${i}`, group: 'commands' }))
    }
    const groups = rankRootRows(rows, '', {}, 0).map(r => r.group)
    // Commands lead despite sorting last alphabetically; settings are held to two.
    expect(groups.slice(0, 4)).toEqual(['commands', 'commands', 'commands', 'commands'])
    expect(groups.filter(g => g === 'settings')).toHaveLength(2)
  })

  it('carries no folders group, so the folder list cannot reach the first page', () => {
    // The corpus is reached through a `view` row, and this is the structural half of
    // that decision: with no group to file them under, a future caller cannot push
    // folder rows into the root without first reopening the question.
    expect(ROOT_GROUPS).not.toContain('folders')
  })

  it('leads with the sessions that need the reader, then the ones they were last in', () => {
    // Group order is the product decision, and `recent` sits between the two things
    // it is not: a session waiting on the reader outranks one they merely left, and
    // both outrank a command they would otherwise have to go looking for.
    const rows = [
      row({ id: 'c', title: 'Alpha command', group: 'commands' }),
      row({ id: 'r', title: 'Zulu session', group: 'recent' }),
      row({ id: 'a', title: 'Mike session', group: 'attention' }),
    ]
    expect(rankRootRows(rows, '', {}, 0).map(r => r.group)).toEqual([
      'attention',
      'recent',
      'commands',
    ])
  })

  it('keeps an idle-ordered group in its own order, against the alphabet', () => {
    // "The last three sessions" is only true in the order the caller supplied. Every
    // score ties on an empty query, so the alphabetical tiebreak would otherwise
    // reorder them into a list that is no longer about recency at all. An
    // idle-ordered group is exempt from it and keeps the order it was supplied in.
    const rows = [
      row({ id: 'first', title: 'Zulu', group: 'recent' }),
      row({ id: 'second', title: 'Alpha', group: 'recent' }),
      row({ id: 'third', title: 'Mike', group: 'recent' }),
    ]
    expect(rankRootRows(rows, '', {}, 0).map(r => r.id)).toEqual(['first', 'second', 'third'])
  })

  it('keeps an idle-ordered group in its own order, against frecency too', () => {
    // The stronger half. A session opened from the bar eight times last week earns a
    // boost that would lift it over the one the reader just left — which is the one
    // fact this group exists to report, so the boost has to be declined here.
    const now = 10 * DAY
    const rows = [
      row({ id: 'just-left', title: 'Just left', group: 'recent' }),
      row({ id: 'habitual', title: 'Habitual', group: 'recent' }),
    ]
    const usage: UsageMap = { habitual: { count: 8, last: now } }
    expect(rankRootRows(rows, '', usage, now).map(r => r.id)).toEqual(['just-left', 'habitual'])
  })

  it('ranks an idle-ordered row on its match once a query narrows the list', () => {
    // Idle only: typing a session's name must find it, and at that point the row is
    // an ordinary candidate. A row whose title cannot match is dropped like any
    // other, so idle order is not a way to stay on screen.
    const rows = [
      row({ id: 'alpha', title: 'Alpha', group: 'recent' }),
      row({ id: 'beta', title: 'Beta', group: 'recent' }),
    ]
    expect(rankRootRows(rows, 'bet', {}, 0).map(r => r.id)).toEqual(['beta'])
  })
})

describe('root purity ratchet', () => {
  it('the root index reaches no backend', () => {
    // The design guarantee is structural, not a matter of care: if the root ever
    // gains a fetch, typing in it starts costing a request per keystroke again —
    // the exact regression this surface exists to remove.
    const src = readFileSync(join(__dirname, 'rootIndex.ts'), 'utf8')
    for (const forbidden of ['fetch(', 'api.', 'useQuery', 'axios']) {
      expect(src).not.toContain(forbidden)
    }
  })

  it('the overlay ranks the root from the live query, never the debounced one', () => {
    // Debounce belongs to the network path only. Ranking the local root through it
    // means two keystrokes then Enter -- a launcher's whole point -- activates the
    // row that was selected against the PREVIOUS query, and the fallback row is not
    // on screen yet either.
    // The overlay's whole source: the facade and every owner beside it.
    const src = readdirSync(__dirname).filter(f => /^(?:use)?[Cc]ommandBarOverlay\w*\.tsx?$/.test(f)).sort()
      .map(f => readFileSync(join(__dirname, f), 'utf8')).join('\n')
    expect(src).toMatch(/rankRootRows\(rootRows, query, usage[,)]/)
    expect(src).not.toMatch(/rankRootRows\(rootRows,\s*debounced/)
    // The fallback row rides the same live query. It used to be a `fallbackVisible`
    // boolean; it is now a slot pushed under that condition, so the condition is what
    // this pins rather than the name it was held in.
    expect(src).toMatch(/if \(query\.trim\(\)\.length > 0\)/)
    expect(src).toMatch(/tag: 'fallback'/)
    expect(src).not.toMatch(/if \(debounced\.trim\(\)\.length > 0\)/)
  })

  it('backs its aria-modal promise with a real focus trap', () => {
    // Declaring aria-modal without trapping Tab tells a keyboard or screen-reader
    // user that the page behind is unreachable when it is not, so the claim and the
    // trap have to travel together on the same element.
    const src = readFileSync(join(__dirname, 'CommandBarOverlay.tsx'), 'utf8')
    expect(src).toMatch(/useDialogFocusTrap\(dialogRef,/)
    const dialog = src.slice(src.indexOf('ref={dialogRef}'))
    // The window is generous because the props it spans carry their own reasoning in
    // comments; what is being asserted is that `aria-modal` sits on the SAME element
    // as the trap ref, not that it is within N characters of it.
    expect(dialog.slice(0, 1600)).toContain('aria-modal="true"')
  })
})
