/**
 * The app detail page's "Not given" card: the Crew API scopes the owner left unticked
 * when they installed the App (the App row's `crewApiGrant.declined`,
 * `apps/crew_api_grant.py`). Leaving one unticked is the owner's choice, so it is not
 * shown as a new permission that waits; this card says it is off and turns it on. Why
 * it is off is read once, so it sits in the title's info button.
 *
 * Turning one on is the page's own approval (`POST /api/apps/{name}/enable` with the
 * entry in `grantsConsent.crewApi`), the same call the page's banner for permissions
 * that wait makes. It also switches the App on, so the button is offered only while the
 * App is on. An approval the gateway stored that is not in effect yet (`approval_held`)
 * goes to the page, which shows it above its cards as it does for the banner: this card
 * is gone once the scope is approved.
 *
 * `CrewApiGivenBox` is the Permissions card's list of the scopes the App was given, in
 * the consent page's sentences; the tools it runs unasked have their own card.
 */
import { useState } from 'react'
import { api } from '../api/client'
import ErrorNotice from '../components/ErrorNotice'
import InfoTip from '../components/InfoTip'
import { appActionNotice, splitApprovalHeld } from '../components/appstore/backendRefused'
import { CrewApiScopeList, unattendedTool } from '../components/appstore/crewApiScopes'
import { Btn, Card, CardTitle } from '../components/ui'
import { i18nT } from '../i18n/t'

/** The given Crew API scopes the Permissions card lists. */
export function givenCrewApi(approved: unknown): string[] {
  return Array.isArray(approved) ? approved.filter((s): s is string => typeof s === 'string' && !unattendedTool(s)) : []
}

/** Whether the Permissions card has a row: a declared permission other than `crewApi`,
 * or a given Crew API scope. */
export function permissionsCardHasRows(permissions: Record<string, unknown>, approved: unknown): boolean {
  const declared = Object.entries(permissions).some(([key, value]) => key !== 'crewApi' && (Array.isArray(value) ? value.length > 0 : !!value))
  return declared || givenCrewApi(approved).length > 0
}

export function CrewApiGivenBox({ approved }: { approved?: string[] }) {
  const scopes = givenCrewApi(approved)
  if (scopes.length === 0) return null
  return (
    <div data-testid="app-crew-api-given">
      <div className="text-muted text-[11px] mb-1">{i18nT('components.appstore.trustAppModal.crew_api_heading')}</div>
      <CrewApiScopeList scopes={scopes} approved={approved} testId="given-crew-api" />
    </div>
  )
}

export default function AppDetailCrewApiNotGiven({ appName, label, enabled, declined, approved, onChanged, onApprovalHeld, onActionNotice }: {
  appName: string
  /** The App's name as the page shows it. */
  label: string
  enabled: boolean
  declined?: string[]
  approved?: string[]
  onChanged: () => void
  /** The gateway's `approval_held` words, '' when the approval is in effect. */
  onApprovalHeld?: (held: string) => void
  /** The rest of the enable reply as the page's notice (a backend that did not start,
   * warnings), '' when there is none: what the new-permission banner shows too. */
  onActionNotice?: (notice: string) => void
}) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const scopes = (declined ?? []).filter(scope => typeof scope === 'string')
  if (scopes.length === 0) return null
  const turnOn = async () => {
    setBusy(true)
    setError('')
    try {
      const result = await api.enableApp(appName, false, { api: [], events: [], crewApi: scopes })
      const { held, rest } = splitApprovalHeld(result)
      onApprovalHeld?.(held)
      onActionNotice?.(appActionNotice(label, rest, 'enable'))
      window.dispatchEvent(new Event('mc:apps-changed'))
      onChanged()
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    } finally {
      setBusy(false)
    }
  }
  return (
    <Card data-testid="app-crew-api-not-given">
      <CardTitle data-testid="not-given-title">
        {i18nT('pages.appDetailPage.crew_api_declined_title')}
        {/* Above the glyph, starting at it, so the bubble leaves the title beside it in view. */}
        <InfoTip text={i18nT('pages.appDetailPage.crew_api_declined_note', { name: label })} placement="top" />
      </CardTitle>
      <div className="mt-3 text-[13px]">
        <CrewApiScopeList scopes={scopes} approved={approved} testId="not-given-crew-api" toolIds />
      </div>
      <div className="mt-3 flex flex-wrap items-center gap-3">
        {enabled
          ? (
              <>
                <Btn small onClick={() => { void turnOn() }} busy={busy} disabled={busy} data-testid="not-given-turn-on">{i18nT('pages.appDetailPage.crew_api_declined_turn_on')}</Btn>
                {/* Turning the App off pauses the grant (`routes_enable._stop_crew_api_turns`);
                    an uninstall ends it (`protected_app_state.forget_grants`). */}
                <span className="text-[13px] text-muted" data-testid="not-given-take-back">{i18nT('pages.appDetailPage.crew_api_declined_take_back')}</span>
              </>
            )
          : <span className="text-[13px] text-muted">{i18nT('pages.appDetailPage.crew_api_declined_needs_on')}</span>}
      </div>
      {error && <div className="mt-3"><ErrorNotice message={error} variant="inline" askAgent /></div>}
    </Card>
  )
}
