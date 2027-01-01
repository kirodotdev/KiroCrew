/**
 * The app detail page's "Bots this app can reach" card: the Bot scopes the
 * manifest declares (`permissions.bots`) in plain words, and one checkbox per
 * Bot. The app reaches the ticked Bots and, with `bots:create` in
 * `permissions.crewApi`, the ones it made itself, which are a read-only group with
 * no checkbox. Such a Bot has a checkbox too when `permissions.bots` declares a scope,
 * which still needs the tick, or when it holds a tick the owner may want to remove. A
 * fresh install reaches none. Shown only for an installed app that declares a Bot scope, in
 * `permissions.bots` or as `bots:chat` / `bots:read` in `permissions.crewApi`.
 *
 * Owner only, like every app setting: `PUT /api/apps/{name}/bot-grants` refuses
 * any other caller, the app's own token included.
 */
import OwnerOnly from '../components/OwnerOnly'
import { useEffect, useState } from 'react'
import { Trans } from 'react-i18next'
import { Link } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import { api } from '../api/client'
import type { AppBotGrants } from '../api/client/apps'
import { membersRosterQuery } from '../api/membersQuery'
import { crewDisplayName } from '../components/AgentSelector'
import { Btn, Card, CardTitle, Checkbox } from '../components/ui'
import ErrorNotice from '../components/ErrorNotice'
import { usePreviewFlag } from '../hooks/usePreviewFlag'
import { i18nT } from '../i18n/t'
import { compareText } from '../i18n/format'
import { PREVIEW_BOT_CHAT_APP_TOOLS } from '../utils/previewFlags'
import AppDetailBotMemory from './AppDetailBotMemory'
import { useHeldReadError } from '../utils/queryReadFailed'

const SCOPE_TEXT: Record<string, () => string> = {
  read: () => i18nT('pages.appDetailPage.bots_scope_read'),
  wake: () => i18nT('pages.appDetailPage.bots_scope_wake'),
  tools: () => i18nT('pages.appDetailPage.bots_scope_tools'),
}

/** The Bot scopes an update added that wait for approval, for the reconsent notice. */
export function StagedBotScopes({ scopes }: { scopes: string[] }) {
  if (scopes.length === 0) return null
  return (
    <div>
      <div className="text-[13px]">{i18nT('pages.appDetailPage.grants_reconsent_bots')}</div>
      <ul className="mt-1 text-[13px] list-disc pl-5" data-testid="staged-bot-scopes">
        {scopes.map(s => <li key={s}>{SCOPE_TEXT[s]?.() ?? s}</li>)}
      </ul>
    </div>
  )
}

export default function AppDetailBotGrants({ appName, declared, crewApi }: { appName: string; declared: unknown; crewApi?: unknown }) {
  const scopes = Array.isArray(declared) ? declared.filter((s): s is string => typeof s === 'string' && s in SCOPE_TEXT) : []
  // The App's Crew API grant uses the same ticked Bots for `bots:chat` and `bots:read`.
  const crewApiBots = Array.isArray(crewApi) && crewApi.some(s => s === 'bots:chat' || s === 'bots:read')
  // Only `bots:chat` starts Bot turns, so only it has a Bot memory to choose.
  const crewApiChat = Array.isArray(crewApi) && crewApi.includes('bots:chat')
  const shown = scopes.length > 0 || crewApiBots
  const roster = useQuery({ ...membersRosterQuery, enabled: shown })
  const grants = useQuery<AppBotGrants>({
    queryKey: ['apps', appName, 'bot-grants'],
    queryFn: () => api.getAppBotGrants(appName),
    enabled: shown,
    refetchOnMount: 'always',
  })
  // The app can make a Bot at any time, and its switch or an approval changes what
  // it reaches: read the grants again when the roster or the app changed. Unsaved
  // ticks are separate state and stay.
  const { refetch } = grants
  const rosterReadAt = roster.dataUpdatedAt
  useEffect(() => { if (shown && rosterReadAt) void refetch() }, [shown, rosterReadAt, refetch])
  useEffect(() => {
    if (!shown) return
    const reread = () => { void refetch() }
    window.addEventListener('mc:apps-changed', reread)
    return () => window.removeEventListener('mc:apps-changed', reread)
  }, [shown, refetch])
  // Each read's last error, held through the re-read that clears `error` (a
  // failed read with nothing cached re-reads every 30s), so the notice holds.
  const grantsRead = useHeldReadError(grants)
  const rosterRead = useHeldReadError(roster)
  const [ticked, setTicked] = useState<string[] | null>(null)
  const [saving, setSaving] = useState(false)
  const [saved, setSaved] = useState(false)
  const [error, setError] = useState('')
  const botChatAppTools = usePreviewFlag(PREVIEW_BOT_CHAT_APP_TOOLS)
  useEffect(() => { setTicked(null); setSaved(false); setError('') }, [appName])
  if (!shown) return null

  const current = ticked ?? grants.data?.bots ?? []
  const approved = grants.data?.scopes ?? []
  const bots = [...(roster.data ?? [])].sort((a, b) => compareText(crewDisplayName(a), crewDisplayName(b)))
  // Bots the app made: it can use them through the Crew API with no tick.
  const made = grants.data?.appCreatedBots ?? []
  const madeNames = made.map(name => {
    const bot = bots.find(b => b.name === name)
    return bot ? crewDisplayName(bot) : name
  })
  const storedTicks = grants.data?.bots ?? []
  // Ticks not yet saved: a hand-off to an agent would leave the page and lose them.
  const unsavedTicks = ticked !== null && (ticked.length !== storedTicks.length || ticked.some(s => !storedTicks.includes(s)))
  const pickable = bots.filter(b => scopes.length > 0 || !made.includes(b.name) || current.includes(b.slug) || storedTicks.includes(b.slug))
  // With no Bot to tick, the card points at creating one instead of a Save that can never apply.
  const noBots = Boolean(roster.data) && bots.length === 0
  // With every Bot made by the app there is nothing to tick, so no hint and no Save.
  const showPicker = !noBots && (pickable.length > 0 || madeNames.length === 0)
  const toggle = (slug: string) => {
    setSaved(false)
    setTicked(current.includes(slug) ? current.filter(s => s !== slug) : [...current, slug])
  }
  const save = async () => {
    setSaving(true)
    setError('')
    try {
      const result = await api.setAppBotGrants(appName, current)
      setTicked(result.bots)
      setSaved(true)
      await grants.refetch()
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    } finally {
      setSaving(false)
    }
  }

  // A failed load of either query, as an Error (the query client types it loosely).
  const queryError = (grantsRead.error ?? rosterRead.error ?? null) as Error | null
  return (
    <Card data-testid="app-bot-grants">
      <CardTitle>{i18nT('pages.appDetailPage.bots_title')}</CardTitle>
      <ul className="mt-2 grid gap-1 text-[13px] text-text list-disc pl-5">
        {scopes.map(s => (
          <li key={s}>
            {SCOPE_TEXT[s]()}
            {grants.data && !approved.includes(s) && <span className="ml-1 text-warn">· {i18nT('pages.appDetailPage.grant_not_approved')}</span>}
            {s === 'tools' && !botChatAppTools && (
              <div className="text-[12px] text-muted" data-testid="bots-scope-tools-preview-off">
                <Trans
                  i18nKey="pages.appDetailPage.bots_scope_tools_preview_off"
                  components={{ preview: <Link to="/settings/developer/feature-previews" className="text-accent hover:underline" /> }}
                />
              </div>
            )}
          </li>
        ))}
        {crewApiBots && <li data-testid="bots-scope-crew-api">{i18nT('pages.appDetailPage.bots_scope_crew_api')}</li>}
      </ul>
      {madeNames.length > 0 && (
        <section className="mt-3" aria-labelledby={`bots-made-${appName}`} data-testid="bots-made-by-app">
          <h3 id={`bots-made-${appName}`} className="text-[13px] font-semibold text-text">{i18nT('pages.appDetailPage.bots_made_title')}</h3>
          <div className="text-[12px] text-muted">{i18nT('pages.appDetailPage.bots_made_hint')}</div>
          <ul className="mt-1 text-[13px] text-text list-disc pl-5">
            {madeNames.map((name, i) => <li key={made[i]}>{name}</li>)}
          </ul>
        </section>
      )}
      {noBots ? (
        <div className="mt-3 text-[13px] text-muted">
          {i18nT('pages.appDetailPage.bots_none')}{' '}
          <Link to="/members?create=1" className="text-accent hover:underline">{i18nT('pages.membersPage.add_member')}</Link>
        </div>
      ) : showPicker && (
        <div className="mt-3 text-[12px] text-muted">{madeNames.length > 0
          ? i18nT('pages.appDetailPage.bots_pick_hint_made')
          : i18nT('pages.appDetailPage.bots_pick_hint')}</div>
      )}
      <OwnerOnly action="app_bot_grants.write">
      <div className="mt-2 grid gap-1">
        {pickable.map(bot => {
          const id = `bot-grant-${appName}-${bot.slug}`
          const label = crewDisplayName(bot)
          return (
            <label key={bot.slug} htmlFor={id} className="flex items-center gap-2 text-[13px] text-text cursor-pointer select-none">
              <Checkbox id={id} aria-label={label} checked={current.includes(bot.slug)} onChange={() => toggle(bot.slug)} disabled={!grants.data || saving} />
              <span className="truncate">{label}</span>
            </label>
          )
        })}
      </div>
      {(error || queryError) && (
        ticked === null ? (
          <ErrorNotice message={error || String(queryError?.message ?? '')} variant="inline" askAgent />
        ) : (
          // No hand-off: the unsaved ticks are local state that the hand-off's
          // navigation to chat would discard.
          <ErrorNotice message={error || String(queryError?.message ?? '')} variant="inline" />
        )
      )}
      {showPicker && (
        <div className="mt-3 flex items-center gap-2">
          <Btn onClick={save} disabled={!grants.data || saving || ticked === null}>{i18nT('pages.appDetailPage.bots_save')}</Btn>
          {saved && <span className="text-[12px] text-ok-text" role="status">{i18nT('pages.appDetailPage.bots_saved')}</span>}
        </div>
      )}
      </OwnerOnly>
      {crewApiChat && <AppDetailBotMemory appName={appName} askAgent={!unsavedTicks} />}
    </Card>
  )
}
