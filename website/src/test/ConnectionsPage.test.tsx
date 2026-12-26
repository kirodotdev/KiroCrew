import { isValidLoopbackReturnAddress, normalizeLoopbackReturnAddress } from '../utils/loopbackReturnAddress'
import { describe, expect, it } from 'vitest'
import type { ConnectionStatus } from '../api/client'
import type { ChatMessage, McpServer } from '../types'
import {
  confirmedGrantPresent,
  connectionStateFor,
  disconnectFeedback,
  effectiveOAuth,
  latestOAuthByServer,
  mintOutcome,
  probeIndicatesConnected,
  uninstallOnCancel,
  withMintedUrl,
  type OAuthState,
  type PendingConnect,
} from '../pages/connections/ConnectionsPage'
import { CONNECTION_PROVIDERS, isPreregisteredProvider, type ConnectionProvider } from '../pages/connections/registry'

const server = (status: string): McpServer => ({
  name: 'notion',
  command: '',
  url: 'https://mcp.notion.com/mcp',
  status,
  source: 'mcp.json',
  enabled: true,
})

/** One entry of the /api/connections/status authorization feed. */
const status = (over: Partial<ConnectionStatus> = {}): ConnectionStatus => ({
  slug: 'notion',
  status: 'connected',
  grantPresent: true,
  ...over,
})

describe('Connections card states', () => {
  it('lets a confirmed absent grant override a cached-ok probe', () => {
    // `ok` is a cached reachability verdict and outlives revocation; a CONFIRMED
    // absent grant is the fresher authorization fact and must win.
    expect(connectionStateFor(server('ok'), undefined, false, false)).toBe('not-verified')
    expect(connectionStateFor(server('ok'), undefined, false, true)).toBe('connected')
    // Indeterminate / not-yet-loaded (undefined) keeps the prior behaviour.
    expect(connectionStateFor(server('ok'), undefined, false, undefined)).toBe('connected')
    // A flow completed in THIS session outranks a possibly-lagging status poll.
    expect(connectionStateFor(server('ok'), { completed: true }, false, false)).toBe('connected')
  })

  it('covers not connected, waiting, connected, and needs-attention states', () => {
    expect(connectionStateFor(undefined, undefined)).toBe('not-connected')
    expect(connectionStateFor(server('unknown'), undefined)).toBe('waiting-for-approval')
    expect(connectionStateFor(server('ok'), undefined)).toBe('connected')
    expect(connectionStateFor(server('error'), undefined)).toBe('needs-attention')
  })

  /**
   * #1853: a tokenless probe of a remote OAuth server returns `needs_auth`. That
   * must read as "we cannot see this server's authorization" — not as a broken
   * connection, and not as the perpetual "waiting for approval" spinner the
   * fallthrough produced before this state existed.
   */
  it('offers Reconnect for a held grant the provider refused', () => {
    const refused = { ...server('ok'), authCrewHeld: true, authGrantRefused: true }
    expect(connectionStateFor(refused, undefined, false, true)).toBe('needs-attention')
    expect(connectionStateFor({ ...refused, status: 'needs_auth', authChallenge: true }, undefined, false, true))
      .toBe('needs-attention')
    // A mint in flight still shows its wait; a grant no one refused stays connected.
    expect(connectionStateFor(refused, undefined, false, true, true)).toBe('waiting-for-approval')
    // A completed chat banner from an earlier sign-in does not hide the refusal.
    expect(connectionStateFor(refused, { completed: true, failed: false, oauthUrl: 'https://auth.example/old', error: '', timestamp: 1 }, false, true))
      .toBe('needs-attention')
    expect(connectionStateFor({ ...server('ok'), authCrewHeld: true }, undefined, false, true)).toBe('connected')
  })

  it('reports needs_auth as not-verified rather than an error card', () => {
    expect(connectionStateFor(server('needs_auth'), undefined)).toBe('not-verified')
  })

  it('keeps the waiting card across a refresh while the backend mint is in flight', () => {
    // A reload mid-consent drops every per-tab signal (locallyWaiting, the chat
    // oauth message), but the backend's awaiting_consent verdict survives it —
    // the card must keep waiting, not silently fall back to Connect.
    expect(connectionStateFor(undefined, undefined, false, undefined, true))
      .toBe('waiting-for-approval')
    expect(connectionStateFor(server('needs_auth'), undefined, false, false, true))
      .toBe('waiting-for-approval')
    // A live mint attempt now outranks a cached-ok probe too: the mint side of
    // this fix validates an existing grant before ever reporting `granted`, so a
    // genuinely fresh `awaitingConsent` here means the old grant did not hold up
    // and a real consent flow is in progress. Claiming Connected from the stale
    // probe over that is the exact defect this fix closes.
    expect(connectionStateFor(server('ok'), undefined, false, true, true))
      .toBe('waiting-for-approval')
    // And a refused grant is still a real failure, not a spinner.
    expect(connectionStateFor(server('needs_auth'), {
      completed: false, failed: true, oauthUrl: '', error: 'denied', timestamp: 1,
    }, false, false, true)).toBe('needs-attention')
  })

  /**
   * The reported defect: clicking Connect on Stripe or Vercel (an already
   * -configured provider whose `/api/mcp` probe answers `ok` from a cached
   * handshake) flipped the card to Connected instantly, before the mint had
   * validated whether that old grant still worked. Test then forced kiro-cli's
   * real refresh, the pair turned out dead, and the card fell to not-authorized
   * — an authorization claim the card made with nothing behind it.
   *
   * A fresh mint attempt in THIS tab (`locallyWaiting`) or one the backend's
   * mint table reports in flight (`awaitingConsent`) must hold the card in the
   * waiting state regardless of what the 30-second status poll cached, until
   * the mint itself resolves the attempt one way or the other.
   */
  it('holds the waiting card through a fresh Connect click even over a cached-ok probe', () => {
    // The exact shape of the bug: server.status is the stale cached 'ok', and
    // this tab just started its own attempt. The click, not the cache, owns
    // the card until the mint answers.
    expect(connectionStateFor(server('ok'), undefined, true)).toBe('waiting-for-approval')
    // Same shape via the backend's mint table rather than local tab state —
    // covers a second tab watching the same provider's attempt.
    expect(connectionStateFor(server('ok'), undefined, false, true, true))
      .toBe('waiting-for-approval')
    // Once the flow completes in THIS session, completed evidence still wins
    // over everything, exactly as it always has.
    expect(connectionStateFor(server('ok'), { completed: true }, true))
      .toBe('connected')
    // And a refusal during that same attempt is a real failure, not a spinner
    // that quietly reverts to the stale cached 'ok'.
    expect(connectionStateFor(server('ok'), {
      completed: false, failed: true, oauthUrl: '', error: 'denied', timestamp: 1,
    }, true)).toBe('needs-attention')
  })

  it('lets live OAuth evidence outrank a tokenless needs_auth probe', () => {
    const oauth = (over: Partial<OAuthState>): OAuthState => ({
      completed: false, failed: false, oauthUrl: '', error: '', timestamp: 1, ...over,
    })
    // A grant in flight owns the card: the spinner belongs to that attempt.
    expect(connectionStateFor(server('needs_auth'), undefined, true)).toBe('waiting-for-approval')
    expect(connectionStateFor(server('needs_auth'), oauth({ oauthUrl: 'https://example.com/auth' })))
      .toBe('waiting-for-approval')
    // A completed grant is stronger evidence than a probe that cannot see tokens.
    expect(connectionStateFor(server('needs_auth'), oauth({ completed: true }))).toBe('connected')
    // A refused grant is a real failure and still reads as one.
    expect(connectionStateFor(server('needs_auth'), oauth({ failed: true, error: 'denied' })))
      .toBe('needs-attention')
  })

  it('keeps a newly added authorization error waiting until OAuth resolves', () => {
    expect(connectionStateFor(server('error'), undefined, true)).toBe('waiting-for-approval')
    expect(connectionStateFor(server('error'), {
      completed: false,
      failed: true,
      oauthUrl: '',
      error: 'denied',
      timestamp: 1,
    }, true)).toBe('needs-attention')
  })
})

/**
 * The chat message IS the card's approval-URL feed.
 *
 * The backend tags a request `card_owned` when this gallery owns the consent
 * flow; the tag tells the CHAT renderer not to duplicate the prompt, and the
 * message is still delivered precisely so the card can read the URL out of it.
 * If this ever filtered on the tag, connecting a provider would hand the user a
 * card with no Authorize link and no other surface offering one.
 */
describe('card-owned OAuth messages feed the card', () => {
  const oauthMsg = (meta: Record<string, unknown>): ChatMessage => ({
    role: 'mcp_oauth',
    content: '🔐 notion requires authentication.',
    cls: 'msg msg-info',
    ts: '2026-08-10T00:00:00Z',
    meta,
  })

  it('reads the approval URL off a card_owned message', () => {
    const feed = latestOAuthByServer(
      [oauthMsg({
        server_name: 'notion',
        oauth_url: 'https://mcp.notion.com/authorize?state=x',
        card_owned: true,
      })],
      {},
    )
    expect(feed.notion.oauthUrl).toBe('https://mcp.notion.com/authorize?state=x')
    expect(connectionStateFor(server('unknown'), feed.notion)).toBe('waiting-for-approval')
  })

  it('reads an unannotated message identically', () => {
    const feed = latestOAuthByServer(
      [oauthMsg({ server_name: 'notion', oauth_url: 'https://mcp.notion.com/authorize?state=x' })],
      {},
    )
    expect(feed.notion.oauthUrl).toBe('https://mcp.notion.com/authorize?state=x')
  })
})

/**
 * A minted URL is the feed for a card-initiated connect, and it is folded in
 * AFTER the banner staleness fence — a mint belongs to the click being served,
 * so it must never be discarded as a leftover from a prior attempt.
 */
describe('mint outcome table', () => {
  const held = { clearWait: false, probe: false, error: false }

  it.each([undefined, 'idle', 'minting', 'waiting'] as const)(
    'holds the wait for %s',
    state => {
      const row = state === undefined ? undefined : { slug: 'notion', state }
      expect(mintOutcome(row)).toEqual(held)
    },
  )

  it('probes on granted so the pre-consent error is replaced', () => {
    expect(mintOutcome({ slug: 'notion', state: 'granted' })).toEqual({
      clearWait: true, probe: true, error: false,
    })
  })

  it('surfaces an error on failed and keeps the entry for a retry', () => {
    expect(mintOutcome({ slug: 'notion', state: 'failed' })).toEqual({
      clearWait: true, probe: false, error: true,
    })
  })

  it('clears the wait on expired and leaves the entry alone', () => {
    // No terminal state deletes configuration. The card shows needs-attention and
    // the user retries with Connect or removes the entry with Disconnect --
    // deleting it automatically meant racing a sibling tab for the same row.
    const outcome = mintOutcome({ slug: 'notion', state: 'expired', token: 'abc' })
    expect(outcome).toEqual({ clearWait: true, probe: false, error: false })
    expect('uninstall' in outcome).toBe(false)
  })

  it("does not consume a terminal row carrying another tab's token", () => {
    // Two tabs, one slug-keyed row: B superseded A, so B's outcome is not A's
    // verdict. A stops waiting -- its row is gone, no verdict is coming -- but
    // claims nothing from B: no probe, no error.
    const ours: PendingConnect = { kind: 'new', sinceTs: 0, token: 'aaa' }
    const neutral = { clearWait: true, probe: false, error: false }
    for (const state of ['granted', 'failed', 'expired'] as const) {
      expect(mintOutcome({ slug: 'notion', state, token: 'bbb' }, ours)).toEqual(neutral)
    }
    // Its OWN row is still consumed normally -- granted probes, failed errors.
    expect(mintOutcome({ slug: 'notion', state: 'granted', token: 'aaa' }, ours))
      .toEqual({ clearWait: true, probe: true, error: false })
    expect(mintOutcome({ slug: 'notion', state: 'failed', token: 'aaa' }, ours))
      .toEqual({ clearWait: true, probe: false, error: true })
  })

  it('treats an untokened row or wait as ours', () => {
    // A row minted before the fence, or a POST that answered without a token,
    // must not deadlock the card into holding forever.
    const noToken: PendingConnect = { kind: 'new', sinceTs: 0 }
    expect(mintOutcome({ slug: 'notion', state: 'granted', token: 'bbb' }, noToken))
      .toEqual({ clearWait: true, probe: true, error: false })
    expect(mintOutcome({ slug: 'notion', state: 'granted' }, { ...noToken, token: 'aaa' }))
      .toEqual({ clearWait: true, probe: true, error: false })
  })
})

describe('minted approval URLs', () => {
  const minted = 'https://mcp.notion.com/authorize?state=minted'

  it('supplies the URL when no banner has arrived', () => {
    const merged = withMintedUrl(undefined, { slug: 'notion', state: 'waiting', oauth_url: minted })
    expect(merged?.oauthUrl).toBe(minted)
    expect(connectionStateFor(server('unknown'), merged)).toBe('waiting-for-approval')
  })

  it('survives the staleness fence that discards a stale banner', () => {
    const stale: OAuthState = {
      completed: false, failed: false, oauthUrl: 'https://old.example/authorize', error: '', timestamp: 5,
    }
    const fenced = effectiveOAuth(stale, { kind: 'new', sinceTs: 10 })
    expect(fenced).toBeUndefined()
    expect(withMintedUrl(fenced, { slug: 'notion', state: 'waiting', oauth_url: minted })?.oauthUrl)
      .toBe(minted)
  })

  it('leaves an existing banner URL in place', () => {
    const banner: OAuthState = {
      completed: false, failed: false, oauthUrl: 'https://banner.example/authorize', error: '', timestamp: 1,
    }
    expect(withMintedUrl(banner, { slug: 'notion', state: 'waiting', oauth_url: minted })?.oauthUrl)
      .toBe('https://banner.example/authorize')
  })

  it('preserves a terminal banner verdict while filling in the URL', () => {
    const failed: OAuthState = {
      completed: false, failed: true, oauthUrl: '', error: 'denied', timestamp: 1,
    }
    const merged = withMintedUrl(failed, { slug: 'notion', state: 'waiting', oauth_url: minted })
    expect(merged?.failed).toBe(true)
    expect(merged?.error).toBe('denied')
  })

  it.each(['idle', 'minting', 'granted', 'failed', 'expired'] as const)(
    'offers no URL in the %s state',
    state => {
      // Only `waiting` holds a redeemable URL; `expired` in particular carries
      // one the backend has already judged unredeemable.
      expect(withMintedUrl(undefined, { slug: 'notion', state, oauth_url: minted })).toBeUndefined()
    },
  )

  it('is a no-op when no mint exists', () => {
    expect(withMintedUrl(undefined, undefined)).toBeUndefined()
  })

  it('marks a minted URL so the card can drop the browser-tab copy', () => {
    // The mint opens no tab, so "finish approving in your browser" would send the
    // user looking for a window that never existed.
    const merged = withMintedUrl(undefined, { slug: 'notion', state: 'waiting', oauth_url: minted })
    expect(merged?.minted).toBe(true)
  })

  it('leaves a banner-sourced URL unmarked', () => {
    const banner: OAuthState = {
      completed: false, failed: false, oauthUrl: 'https://banner.example/authorize', error: '', timestamp: 1,
    }
    expect(withMintedUrl(banner, { slug: 'notion', state: 'waiting', oauth_url: minted })?.minted)
      .toBeUndefined()
  })
})

/**
 * A mint that ends without a URL must end the wait too. Consuming only `waiting`
 * left the card spinning forever on a failed or TTL-expired mint, with the poll
 * still running and copy telling the user to do something that cannot help.
 */

describe('stale OAuth banner fencing', () => {
  const banner = (timestamp: number, completed = true): OAuthState => ({
    completed,
    failed: !completed,
    oauthUrl: '',
    error: completed ? '' : 'denied',
    timestamp,
  })

  it('ignores banners at or below the click-time snapshot', () => {
    // The banner observed at click time (ts 100) must not resurface…
    const same = effectiveOAuth(banner(100), { kind: 'reconnect', sinceTs: 100 })
    expect(same).toBeUndefined()
    expect(connectionStateFor(server('unknown'), same, true)).toBe('waiting-for-approval')
    // …nor anything even older.
    expect(effectiveOAuth(banner(50), { kind: 'reconnect', sinceTs: 100 })).toBeUndefined()
  })

  it('honors banners raised after the snapshot', () => {
    const fresh = banner(300)
    expect(effectiveOAuth(fresh, { kind: 'reconnect', sinceTs: 100 })).toBe(fresh)
    expect(connectionStateFor(server('unknown'), fresh, true)).toBe('connected')
  })

  it('accepts the first banner when none existed at click time', () => {
    const first = banner(1)
    expect(effectiveOAuth(first, { kind: 'new', sinceTs: 0 })).toBe(first)
  })

  it('leaves banners untouched when no attempt is pending', () => {
    const oauth = banner(100)
    expect(effectiveOAuth(oauth, undefined)).toBe(oauth)
  })
})

describe('cancel semantics', () => {
  it('uninstalls only a cancelled new connect', () => {
    expect(uninstallOnCancel({ kind: 'new', sinceTs: 0 })).toBe(true)
    expect(uninstallOnCancel({ kind: 'reconnect', sinceTs: 0 })).toBe(false)
    expect(uninstallOnCancel(undefined)).toBe(false)
  })
})

describe('disconnect feedback', () => {
  it('keeps the provider revoke destination after removing the local entry', () => {
    expect(disconnectFeedback({
      name: 'Notion',
      revoke_page_url: 'https://www.notion.so/my-integrations',
    }, 'Disconnected locally.')).toEqual({
      kind: 'success',
      text: 'Disconnected locally.',
      revoke: {
        href: 'https://www.notion.so/my-integrations',
        provider: 'Notion',
      },
    })
  })
})

describe('loopback OAuth return-address validation', () => {
  it('accepts the loopback host set the backend admits, with a port and code', () => {
    expect(isValidLoopbackReturnAddress('http://127.0.0.1:43123/?code=one-time&state=s')).toBe(true)
    expect(isValidLoopbackReturnAddress('http://[::1]:43123/callback?code=one-time')).toBe(true)
    // kiro-cli's callback URL can be localhost-shaped; the backend accepts it,
    // so the client pre-check must not reject the exact paste the flow needs.
    expect(isValidLoopbackReturnAddress('http://localhost:43123/?code=one-time')).toBe(true)
  })

  it.each([
    'https://127.0.0.1:43123/?code=x',
    'http://10.0.0.5:43123/?code=x',
    'http://example.com:43123/?code=x',
    'http://127.0.0.1/?code=x',
    'http://127.0.0.1:43123/',
    'http://user@127.0.0.1:43123/?code=x',
    'http://127.0.0.1:43123/?code=x&code=y',
    'http://127.0.0.1:43123/?code=x#fragment',
  ])('rejects unsafe or incomplete return address %s', value => {
    expect(isValidLoopbackReturnAddress(value)).toBe(false)
  })

  // #7406: iOS Safari copies address-bar URLs without the scheme; the
  // scheme-less paste must normalize to http:// and validate.
  it.each([
    '127.0.0.1:43123/?code=one-time&state=s',
    'localhost:43123/callback?code=one-time',
    '[::1]:43123/?code=one-time',
  ])('accepts a scheme-less loopback paste %s via the http default', value => {
    expect(normalizeLoopbackReturnAddress(value)).toBe(`http://${value}`)
    expect(isValidLoopbackReturnAddress(value)).toBe(true)
  })

  it.each([
    // The http default must not widen containment beyond the strict form.
    '10.0.0.5:43123/?code=x',
    'evil.example:43123/?code=x',
    '127.0.0.1/?code=x',
    // An explicit non-http scheme stays rejected — no rewrite to http.
    'ftp://127.0.0.1:43123/?code=x',
  ])('scheme default still rejects %s', value => {
    expect(isValidLoopbackReturnAddress(value)).toBe(false)
  })

  it('leaves an already-schemed value untouched', () => {
    expect(normalizeLoopbackReturnAddress(' http://127.0.0.1:43123/?code=x '))
      .toBe('http://127.0.0.1:43123/?code=x')
  })
})

describe('the authorization axis resolves the needs_auth ambiguity', () => {
  // A tokenless probe answers `needs_auth` for BOTH a server nobody authorized
  // and one authorized outside the dashboard. `grantPresent` from
  // /api/connections/status is the fact that separates them.
  it('reads needs_auth with a grant on disk as connected', () => {
    expect(connectionStateFor(server('needs_auth'), undefined, false, true)).toBe('connected')
  })

  it('keeps needs_auth without a grant honest as not-verified', () => {
    expect(connectionStateFor(server('needs_auth'), undefined, false, false)).toBe('not-verified')
  })

  it('preserves the pre-status behaviour when the feed has not answered yet', () => {
    // Undefined is "not known", not "no grant": the card must not change meaning
    // on the first render before the status query resolves.
    expect(connectionStateFor(server('needs_auth'), undefined, false, undefined)).toBe('not-verified')
    expect(connectionStateFor(server('needs_auth'), undefined)).toBe('not-verified')
  })

  it('does not let a grant override a live attempt or a real failure', () => {
    const oauth = (over: Partial<OAuthState>): OAuthState => ({
      completed: false, failed: false, oauthUrl: '', error: '', timestamp: 1, ...over,
    })
    // A pending attempt still owns the card, grant or not.
    expect(connectionStateFor(server('needs_auth'), undefined, true, true)).toBe('waiting-for-approval')
    // A refused grant stays a failure: the artifacts existing does not make it work.
    expect(connectionStateFor(server('needs_auth'), oauth({ failed: true }), false, true))
      .toBe('needs-attention')
    // A grant says nothing about an endpoint that is actually broken.
    expect(connectionStateFor(server('error'), undefined, false, true)).toBe('needs-attention')
  })
})

describe('one probe reading serves both the badge and the Test button', () => {
  // The badge and the Test button used to fold the SAME probe answer twice, and
  // disagreed: a connected provider showed Connected beside a "test failed".
  // This is the single predicate both now consume, so the truth table is pinned
  // here rather than inferred from either surface.
  it('reads a tokenless needs_auth beside a grant as connected', () => {
    expect(probeIndicatesConnected('needs_auth', true)).toBe(true)
  })

  it('refuses needs_auth when no grant is held', () => {
    // Absent AND indeterminate: neither is a grant, so neither may claim health.
    expect(probeIndicatesConnected('needs_auth', false)).toBe(false)
    expect(probeIndicatesConnected('needs_auth', undefined)).toBe(false)
  })

  it('accepts ok unless the grant is CONFIRMED absent', () => {
    // Reachability is cached, so it outlives revocation — only a confirmed
    // absence is a fresher fact than it. Indeterminate keeps the prior verdict.
    expect(probeIndicatesConnected('ok', true)).toBe(true)
    expect(probeIndicatesConnected('ok', undefined)).toBe(true)
    expect(probeIndicatesConnected('ok', false)).toBe(false)
  })

  it('never lets a grant launder a broken or unknown probe', () => {
    for (const status of ['error', 'disabled', 'unknown', 'probing', 'outdated']) {
      expect(probeIndicatesConnected(status, true)).toBe(false)
      expect(probeIndicatesConnected(status, undefined)).toBe(false)
    }
  })

  it('collapses an indeterminate grant lookup to the honest hedge', () => {
    // `grantPresent: false` from a lookup that FAILED means "could not look" —
    // it must not reach either surface as a confirmed absence.
    expect(confirmedGrantPresent(undefined)).toBeUndefined()
    expect(confirmedGrantPresent(status({ grantPresent: false, grantIndeterminate: true })))
      .toBeUndefined()
    expect(confirmedGrantPresent(status({ grantPresent: false }))).toBe(false)
    expect(confirmedGrantPresent(status({ grantPresent: true }))).toBe(true)
  })
})

/**
 * A PRE-REGISTERED provider (GitHub, Asana) cannot register its own OAuth client,
 * so until an operator enters one under Settings → OAuth Apps the status feed
 * flags the row with `needsClientConfig`. The card is then an instruction, not
 * an offer to connect -- unless a consent is genuinely in flight, in which case
 * the live approval URL still has to be honoured.
 */
describe('a pre-registered provider without an operator client', () => {
  it('renders needs-configuration when nothing is in flight', () => {
    expect(connectionStateFor(undefined, undefined, false, false, false, true)).toBe('needs-configuration')
    // The flag outranks the not-connected fold even without a grant verdict.
    expect(connectionStateFor(undefined, undefined, false, undefined, false, true)).toBe('needs-configuration')
  })

  it('keeps a consent in flight as waiting-for-approval', () => {
    // The backend's mint table says a flow is live right now: an operator
    // configured, clicked Connect, then cleared the record. The URL is still
    // valid, so the card must stay in the waiting state and let the poll settle.
    expect(connectionStateFor(undefined, undefined, false, false, true, true)).toBe('waiting-for-approval')
    // The same holds for THIS tab's own pending click …
    expect(connectionStateFor(undefined, undefined, true, false, false, true)).toBe('waiting-for-approval')
    // … and for a chat-delivered approval URL, which never sets awaitingConsent.
    // The entry exists here because the chat banner only fires once Connect has
    // written it; with NO entry a lone URL never meant "waiting" (the `!server`
    // fold), and this flag does not change that rule.
    const oauth: OAuthState = { oauthUrl: 'https://github.com/login/oauth/authorize?state=x' }
    expect(connectionStateFor(server('needs_auth'), oauth, false, false, false, true)).toBe('waiting-for-approval')
    expect(connectionStateFor(undefined, oauth, false, false, false, true)).toBe('not-connected')
  })

  it('defaults the flag off so every existing call site is unchanged', () => {
    expect(connectionStateFor(undefined, undefined, false, false, false)).toBe('not-connected')
    expect(connectionStateFor(undefined, undefined, false, false, true)).toBe('waiting-for-approval')
  })
})

/**
 * The gallery roster mirrors the backend's `get_visible_providers`: launch-gated
 * providers ship, a pre-registered provider ships REGARDLESS of the gate (its
 * card is the instruction the operator needs to see), and vendor approval stays
 * a hard hide either way.
 */
describe('the visible provider roster', () => {
  const bySlug = (slug: string) => CONNECTION_PROVIDERS.find(p => p.slug === slug)

  it('includes the pre-registered providers even though they have not passed the launch gate', () => {
    for (const slug of ['github', 'asana']) {
      const provider = bySlug(slug)
      expect(provider, `${slug} should be visible`).toBeDefined()
      expect(provider!.launch_gate_passed).toBe(false)
      expect(isPreregisteredProvider(provider!)).toBe(true)
      expect(provider!.auth?.confidential).toBe(true)
    }
  })

  it('still hides a provider awaiting vendor approval', () => {
    // Canva is vendor_approval_pending in the registry today; assert on the
    // predicate rather than only the slug so the test says WHY it is hidden.
    expect(bySlug('canva')).toBeUndefined()
    const hidden: ConnectionProvider = {
      name: 'Pending', slug: 'pending', tier: 3, mcp_url: 'https://mcp.pending.example/mcp',
      revoke_page_url: '', docs_url: '', gotcha_copy: '', smoke_fixture: { tool: 't', args: {} },
      launch_gate_passed: false, vendor_approval_pending: true,
      auth: { mode: 'preregistered', confidential: true, redirect_port: 48199, registration_guide: 'oauth-app-registration/pending.md' },
    }
    // Same rule the filter applies: pre-registration does not override the veto.
    expect(!hidden.vendor_approval_pending && (hidden.launch_gate_passed || isPreregisteredProvider(hidden))).toBe(false)
  })

  it('treats an absent or dcr auth block as not pre-registered', () => {
    const notion = bySlug('notion')!
    expect(isPreregisteredProvider(notion)).toBe(false)
    expect(isPreregisteredProvider({ ...notion, auth: { mode: 'dcr' } })).toBe(false)
  })
})
