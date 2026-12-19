// PublishHub — the single publish surface for an artifact.
//
// All publish destinations are *providers* rendered from one registry:
//   • App providers (e.g. deploy-web "Publish to public web (your AWS)") — fetched
//     from GET /api/publish-providers and rendered via the generic flow.
//
// Kinds supported: widget, html, markdown, svg, json, text (non-webapp).
// Webapp artifacts have their own deploy flow (Artifact Deploy page).

import { useRef, useState } from 'react'
import { useMutation, useMutationState, useQuery, useQueryClient } from '@tanstack/react-query'
import { useNavigate } from 'react-router-dom'
import { AlertCircle, AlertTriangle, Check, CloudOff, ExternalLink, Globe, Settings, Upload, X } from 'lucide-react'
import { api, type AppPublishProvider, type DeploySitesResponse } from '../api/client'
import type { Site } from '../hooks/useDirectDeploy'
import { Card, Btn, ContentSkeleton } from './ui'
import PublicPublishAckModal from './PublicPublishAckModal'
import ErrorDetails from './ErrorDetails'
import ErrorNotice from './ErrorNotice'
import { useConfirm } from './ConfirmDialog'
import SimpleSelect from './SimpleSelect'
import type { Artifact, PublishProviderDescriptor } from '../types'
import { safeHttpUrl } from '../lib/safeUrl'
import { usePreviewFlag } from '../hooks/usePreviewFlag'
import { PREVIEW_ARTIFACT_DEPLOY } from '../utils/previewFlags'
import { errMessage } from '../utils/thunkError'
import { toApiError } from '../api/apiError'
import { deploySiteIdFor, findLiveSite, isPublicWebDeploy, publishNoticeKey, readPublishOutcome } from '../lib/publishHelpers'

import { i18nT } from '../i18n/t'
import { fmtDate } from '../i18n/format'
import { apiTransport } from '../api/apiTransport'
interface UnifiedProvider {
  id: string
  label: string
  icon: typeof Globe
  configured: boolean
  setupRoute: string
  app?: AppPublishProvider
  /** Set for a row from the CORE registry (GET /api/artifacts/publish-providers).
   *  Its presence is what routes a publish at the artifact endpoint instead of the
   *  app row's declared endpoint -- see `requestPreview`. */
  core?: PublishProviderDescriptor
  /** The provider's own remedy text, rendered in place when `configured` is false.
   *  Only a provider knows WHICH action makes it available, so a core row explains
   *  itself here rather than sending the user to a generic setup page. */
  installHint?: string
  /** Whether the published link is served with no authentication. Decides whether the
   *  public-exposure warning and the blocking acknowledgment stand in front of the
   *  confirm: both say the content is going onto the open internet, which is false for
   *  a destination that stores it privately behind a login -- and a false gate teaches
   *  the user to click past the true one. App rows are the public-web deploy surface,
   *  so they are always reachable; a core row declares it via its descriptor. */
  publicReachable: boolean
}

const ICONS: Record<string, typeof Globe> = { Globe, Upload, Settings, ExternalLink }
function iconFor(name: string): typeof Globe {
  return ICONS[name] ?? Upload
}

export const TTL_72 = '72 hours (requires reaper)'

/**
 * Whether the deploy TTL ("Persistent" / "72 hours") may be chosen for this row.
 *
 * Never for a core row: the core publish route carries no `ttl_hours`, so offering
 * "72 hours" would hand back a link whose lifetime the destination decides while the
 * user believed the exposure was time-boxed. A core row offers its own periods
 * instead (`expiryOptionsFor`).
 */
export function ttlSelectableFor(selected: UnifiedProvider | undefined): boolean {
  return !selected?.core
}

/** A destination-declared expiry: whole days, or `null` for "no expiry". */
export type ExpiryChoice = number | null

/**
 * The expiry periods the panel offers for this row, or `[]` when there is nothing to
 * choose. Only a core row declares them, and only a FIRST publish gets the choice: the
 * destination sets the lifetime when the page is created.
 */
export function expiryOptionsFor(
  selected: UnifiedProvider | undefined,
  alreadyPublished: boolean,
): ExpiryChoice[] {
  if (alreadyPublished) return []
  const sm = selected?.core?.sharing_model
  const days = sm?.expiration_choices_days ?? []
  if (days.length === 0) return []
  return sm?.allows_no_expiration ? [...days, null] : [...days]
}

/**
 * The expiry the publish request carries, or `undefined` to leave it out.
 *
 * Derived like the visibility: the choice is one piece of state shared by every row, so
 * a period picked on one row must not ride along onto a row that does not offer it.
 * Anything the row cannot honour reads as the row's own default.
 */
export function effectiveExpiry(
  choice: ExpiryChoice | undefined,
  selected: UnifiedProvider | undefined,
  alreadyPublished: boolean,
): ExpiryChoice | undefined {
  const options = expiryOptionsFor(selected, alreadyPublished)
  if (options.length === 0) return undefined
  if (choice !== undefined && options.includes(choice)) return choice
  const fallback = selected?.core?.sharing_model.default_expiration_days
  return fallback !== undefined && options.includes(fallback) ? fallback : options[0]
}

const NO_EXPIRY = 'never'

function expiryLabel(v: ExpiryChoice): string {
  return v === null
    ? i18nT('components.publishHub.expiry_never')
    : i18nT('components.publishHub.expiry_after_days', { count: v })
}

/**
 * The TTL that actually applies to the current selection.
 *
 * `ttlHours` is ONE piece of state shared across rows, so hiding the control was not
 * enough: choosing "72 hours" on a row that supports expiry and then switching to a
 * core row that does not left the choice standing underneath the hidden control, and
 * the acknowledgment modal went on promising a time-boxed exposure for a link that is
 * permanent. Deriving from the same predicate that hides the control -- rather than
 * resetting the state when the selection changes -- is what makes the two unable to
 * disagree; a missed reset or a re-render ordering cannot bring the promise back.
 */
export function effectiveTtlHours(
  ttlChoice: string,
  selected: UnifiedProvider | undefined,
): number {
  return ttlSelectableFor(selected) && ttlChoice === TTL_72 ? 72 : 0
}

export type PublishVisibility = 'PRIVATE' | 'PUBLIC'
/** What a publication can already carry. The panel never offers SHARED, but a re-publish keeps it. */
export type StoredVisibility = PublishVisibility | 'SHARED'

/**
 * The visibilities the panel offers for this row, or `[]` when there is nothing to choose.
 *
 * Only a core row describes its sharing model, and the choice is offered only when that
 * model supports BOTH private and public publications. Shared is left out: it needs a
 * list of people, which this panel does not collect.
 *
 * Only a FIRST publish gets the choice. The panel's copy of an existing publication can
 * be stale, so a re-publish keeps the publication's own visibility instead (see
 * `effectiveVisibility`); the publish engine orders a narrowing re-publish sharing-first.
 */
export function visibilityOptionsFor(
  selected: UnifiedProvider | undefined,
  alreadyPublished: boolean,
): PublishVisibility[] {
  if (alreadyPublished) return []
  const sm = selected?.core?.sharing_model
  if (!sm) return []
  const out: PublishVisibility[] = []
  if (sm.supports_private) out.push('PRIVATE')
  if (sm.supports_public) out.push('PUBLIC')
  return out.length > 1 ? out : []
}

/**
 * The visibility the publish request actually carries for the current selection.
 *
 * Derived the same way as the TTL: the choice is one piece of state shared by every row,
 * so a "private" picked on one row must not ride along onto a row that offers no choice.
 * A re-publish keeps the publication's own visibility, so it neither widens a private
 * copy nor narrows a public one. Anything else the row cannot honour reads as public,
 * which is the request the panel has always sent.
 */
export function effectiveVisibility(
  choice: PublishVisibility,
  selected: UnifiedProvider | undefined,
  existing: string | null | undefined,
): StoredVisibility {
  // Only a core row publishes through the artifact's own publication. Any other row
  // (the public-web deploy surface) is public whatever the artifact's record says.
  if (!selected?.core) return 'PUBLIC'
  if (existing != null) {
    return existing === 'PRIVATE' || existing === 'SHARED' ? existing : 'PUBLIC'
  }
  return visibilityOptionsFor(selected, false).includes(choice) ? choice : 'PUBLIC'
}

/** The label for a visibility, shared by the choice and the confirm step so they read the same. */
function visibilityLabel(v: PublishVisibility): string {
  return v === 'PRIVATE'
    ? i18nT('components.publishHub.visibility_private')
    : i18nT('components.publishHub.visibility_public')
}

/** The JSON body of a failed publish, which carries the refusal fields the
 *  confirm reads (`code`, `blocked`, `error`). A body that is not JSON, such as
 *  a proxy's HTML 502, is thrown as the shared `ApiError`, so the banner shows
 *  its status or text rather than a JSON parse error. */
async function failedReplyFields(r: Response) {
  const err = await toApiError(r)
  try {
    return JSON.parse(err.body)
  } catch {
    throw err
  }
}

export function buildProviderList(
  appProviders: AppPublishProvider[],
  kind: string,
  coreProviders: PublishProviderDescriptor[] = [],
): UnifiedProvider[] {
  const list: UnifiedProvider[] = []
  for (const p of appProviders) {
    if (p.kinds.length && !p.kinds.includes(kind)) continue
    list.push({
      id: p.id,
      label: p.label,
      icon: iconFor(p.icon),
      configured: p.configured,
      setupRoute: p.setupRoute,
      app: p,
      publicReachable: true,
    })
  }
  // Core-registry rows come SECOND, and an id already claimed by an app row is
  // skipped. An enabled app may declare a row under a core destination's id, and
  // the pre-existing resolution for that clash is app-first (test_publish_providers
  // asserts the APP's endpoint wins). Ordering the merge this way keeps that
  // behaviour rather than quietly reversing it.
  const claimed = new Set(list.map(p => p.id))
  for (const c of coreProviders) {
    if (!c.capable || claimed.has(c.name)) continue
    list.push({
      id: c.name,
      label: c.display_name,
      icon: Globe,
      // `available` is the core registry's word for the same thing `configured` means
      // to an app row: usable right now, without the user going and setting something
      // up first. Missing means available -- the field is documented as omitted by
      // older gateways, so treating absence as "needs setup" would mark every
      // destination on such a gateway unusable.
      configured: c.available !== false,
      setupRoute: '',
      core: c,
      installHint: c.install_hint,
      // Only an explicit `false` turns the gate off. An older gateway omits the
      // field, and the wrong default there would be a public link with no warning.
      publicReachable: c.public_reachable !== false,
    })
  }
  return list
}

export function PublishHub({
  artifact,
  onClose,
}: {
  artifact: Artifact
  onClose?: () => void
}) {
  const navigate = useNavigate()
  const providersQuery = useQuery({
    queryKey: ['publish-providers'],
    queryFn: () => api.publishProviders(),
    staleTime: 30_000,
  })
  const appProviders = providersQuery.data?.providers ?? []
  // The core registry is a SECOND source and the panel has to read both. The app
  // endpoint deliberately omits built-in destinations ("registered frontend-side and
  // are not returned here"), so a provider registered by the edition -- which is how
  // a stock build gets any publish destination at all -- appears nowhere without this.
  const coreQuery = useQuery({
    queryKey: ['artifact-publish-providers', artifact.kind],
    queryFn: () => api.getArtifactPublishProviders(artifact.kind),
    staleTime: 30_000,
  })
  const coreProviders = coreQuery.data?.providers ?? []
  // Artifact Deploy is a Feature Preview, so its destination is not offered here
  // until the operator opts in: publishing through it spends money in a real AWS
  // account and puts the content on the open internet. Filtered at the ROW level
  // rather than by hiding the panel, because an artifact's other destinations are
  // unaffected by that choice.
  const deployPreview = usePreviewFlag(PREVIEW_ARTIFACT_DEPLOY)
  const unified = buildProviderList(appProviders, artifact.kind, coreProviders)
    .filter(p => deployPreview || !isPublicWebDeploy(p))
  const queryClient = useQueryClient()
  // An artifact already on the public web keeps its link in the AWS account, not
  // on the artifact, so the panel asks the deploy for it. Only when the public-web
  // row is offered AND set up: with no registered profile there is no account to
  // list. Shares the Artifact Deploy page's cache entry, which reads the same route.
  const publicWebRow = unified.find(p => isPublicWebDeploy(p))
  const lookupLiveSite = !!publicWebRow?.configured
  const sitesQuery = useQuery({
    queryKey: ['deploy-web', 'sites'],
    queryFn: () => api.deploySites(),
    enabled: lookupLiveSite,
    staleTime: 30_000,
    // A failed lookup leaves the panel exactly as it is without one, so a retry
    // would only hold the "checking" line on screen longer.
    retry: false,
  })
  const liveSite = lookupLiveSite ? findLiveSite(sitesQuery.data, artifact.slug) : null
  // The listing comes from resource tags, which take a minute or two to show a
  // site a deploy just created, so a publish writes its own result into the
  // cached list (as the Artifact Deploy page's deploy does): the next open of the
  // panel shows the link at once. A row the listing already has is left as is.
  const seedPublishedSite = (url: string) => {
    const siteId = deploySiteIdFor(artifact.slug)
    if (!siteId) return
    queryClient.setQueryData<DeploySitesResponse>(['deploy-web', 'sites'], prev => {
      const sites = prev?.sites ?? []
      if (sites.some(s => s.site_id === siteId)) return prev
      const seeded: Site = {
        site_id: siteId,
        url,
        profile: deployProfile || previewIdentity.profile,
        // CloudFront may still be spreading the site, so it is not called live yet.
        status: 'deploying',
      }
      return { ...(prev ?? { configured: true }), sites: [...sites, seeded] }
    })
  }
  const liveUrl = liveSite?.url ? safeHttpUrl(liveSite.url) : null
  // A lookup that could not read every account says so, beside a link shown from
  // an earlier read too: with no card on screen the panel otherwise looks like an
  // unpublished artifact's, and a publish from it may not update a page that
  // already exists in an account it could not read. A listing that could not run
  // here at all answers HTTP 200 with its reason in `error`, so that reason
  // counts as a failure as well.
  const listingErrors = [sitesQuery.data?.error, ...(sitesQuery.data?.profile_errors ?? [])]
    .filter((e): e is string => !!e)
  const lookupFailure = !lookupLiveSite
    ? ''
    : sitesQuery.error
      ? (errMessage(sitesQuery.error) || i18nT('components.errorBoundary.something_went_wrong'))
      : listingErrors.join('; ')

  // Withdrawing the published copy (#54400). The route refuses a publish to another
  // destination while a publication exists, so this is also the way to move an
  // artifact. Hide only the withdrawn publication until the refetch lands, not
  // another artifact or a later publication shown by this same mounted panel.
  //
  // The withdrawal lives in the app's mutation cache, keyed by slug, not in this
  // panel: closing the panel while the DELETE is in flight unmounts it, and the
  // reopened panel must still show the withdrawal pending, or its refusal.
  const { confirm, confirmDialog } = useConfirm()
  /** Every cached view a change of this artifact's publication can make stale: the
   *  record and the library list (the publication block), the sync banner's upstream
   *  status (it compares against the published copy), the comments (they merge the
   *  published copy's remote comments), the side panel's record for its source file,
   *  and the destinations' remote listings. */
  const invalidatePublicationViews = (slug: string) => Promise.all([
    queryClient.invalidateQueries({ queryKey: ['artifact', slug] }),
    queryClient.invalidateQueries({ queryKey: ['artifacts'] }),
    queryClient.invalidateQueries({ queryKey: ['upstream-status', slug] }),
    queryClient.invalidateQueries({ queryKey: ['artifact-comments', slug] }),
    queryClient.invalidateQueries({ queryKey: ['artifact-by-source-path'] }),
    queryClient.invalidateQueries({ queryKey: ['remote-artifacts'] }),
  ])
  const unpublishKey = ['artifact-unpublish', artifact.slug]
  const unpublishMutation = useMutation({
    mutationKey: unpublishKey,
    // `provider` is only for the refusal's next step, which may outlive the record.
    mutationFn: ({ artifact_id, published_at }: { artifact_id: string; published_at: string; provider: string }) =>
      api.unpublishArtifact(artifact.slug, { artifact_id, published_at }),
    // Options-level, so they run even when the panel closed meanwhile. A refusal can
    // mean the publication changed; either way, show the one that exists now.
    // Not returned: a returned promise would hold the withdrawal pending until every
    // refetch (and its retries) finished, long after the DELETE answered.
    onSettled: (_data, _error, confirmed) => {
      void invalidatePublicationViews(artifact.slug)
      // The remote viewer caches the withdrawn copy under its own keys, which never go
      // stale on their own; refresh them so a revisit asks the destination again.
      void queryClient.invalidateQueries({ queryKey: ['remote-artifact', confirmed.provider, confirmed.artifact_id] })
      void queryClient.invalidateQueries({ queryKey: ['remote-artifact-comments', confirmed.provider, confirmed.artifact_id] })
    },
  })
  // Filtered by slug here, not in `filters`: useMutationState re-reads on a cache
  // change only, so a filter naming the previous artifact would stick after the
  // same mounted panel is handed another one.
  const withdrawals = useMutationState({
    filters: { mutationKey: ['artifact-unpublish'] },
    select: m => ({
      slug: m.options.mutationKey?.[1],
      status: m.state.status,
      error: m.state.error,
      artifactId: (m.state.variables as { artifact_id: string } | undefined)?.artifact_id,
      provider: (m.state.variables as { provider: string } | undefined)?.provider ?? '',
      httpStatus: (m.state.error as { status?: number } | null)?.status,
    }),
  })
  const lastWithdrawal = withdrawals.filter(w => w.slug === artifact.slug).at(-1)
  const unpublishing = lastWithdrawal?.status === 'pending'
  const unpublishMessage = lastWithdrawal?.status === 'error'
    ? (errMessage(lastWithdrawal.error) || i18nT('components.errorBoundary.something_went_wrong'))
    : null
  const unpublishedId = lastWithdrawal?.status === 'success' ? lastWithdrawal.artifactId : undefined
  const publication = unpublishedId && unpublishedId === artifact.publication?.artifact_id
    ? null
    : artifact.publication
  const publicationLabel = coreProviders.find(p => p.name === publication?.provider)?.display_name
    || publication?.provider || ''
  const publicationUrl = publication && !publication.expired ? safeHttpUrl(publication.view_url || '') : null
  // An expired copy is already gone; the action removes its record.
  const unpublishLabel = publication?.expired
    ? i18nT('components.publishHub.unpublish_expired')
    : i18nT('components.publishHub.unpublish')
  const requestUnpublish = async () => {
    if (!publication || unpublishing || busy) return
    const ok = await confirm({
      title: publication.expired
        ? i18nT('components.publishHub.unpublish_expired_confirm_title')
        : i18nT('components.publishHub.unpublish_confirm_title'),
      body: publicationUrl
        ? i18nT('components.publishHub.unpublish_confirm_body', { link: publicationUrl })
        : i18nT('components.publishHub.unpublish_confirm_body_no_link', { provider: publicationLabel }),
      confirmLabel: unpublishLabel,
    })
    if (!ok) return
    // The confirmed publication rides along: if the artifact was published again since
    // (another tab), the gateway refuses rather than deleting a copy not shown here.
    // The outcome is read back through `useMutationState` above.
    unpublishMutation.mutate({
      artifact_id: publication.artifact_id,
      published_at: publication.published_at,
      provider: publication.provider ?? '',
    }, {
      // An open preview was built for the withdrawn publication (its visibility is
      // kept, not chosen); drop it so the destination's own choices are offered again.
      // Per-call, so it runs only while this panel is mounted and holds that preview.
      onSuccess: () => {
        setPreview(null)
        setScanBlocked(null)
        setContentDigest('')
        // A failed publish's error (for example "unpublish first") no longer applies.
        setResult(null)
      },
      // A 409 means the publication changed under the panel, so an open preview was
      // built for one that no longer exists.
      onError: (error: unknown) => {
        if ((error as { status?: number } | null)?.status !== 409) return
        setPreview(null)
        setScanBlocked(null)
        setContentDigest('')
      },
    })
  }

  // An expired publication is published afresh, and only on its own destination
  // (the route refuses a switch), so the panel opens on that destination.
  const expiredPublication = publication?.expired ? publication : null
  const [selectedId, setSelectedId] = useState<string>(expiredPublication?.provider ?? '')
  const [preview, setPreview] = useState<Record<string, unknown> | null>(null)
  const [contentDigest, setContentDigest] = useState<string>('')
  const [previewIdentity, setPreviewIdentity] = useState<{ profile: string; region: string }>({ profile: '', region: '' })
  const [scanBlocked, setScanBlocked] = useState<{ findings: string; count: number; credential?: boolean } | null>(null)
  // `error` is the discriminator the render keys off, so a success is the ABSENCE
  // of an error rather than a non-empty `url`: a destination can publish
  // successfully and expose no browsable link, and conflating the two is what
  // rendered a succeeded publish as a blank error.
  const [result, setResult] = useState<{ url?: string; error?: string; notice?: string; notice_code?: string; details?: string; remediation?: string } | null>(null)
  const [busy, setBusy] = useState(false)
  // Non-null while the blocking public-exposure acknowledgment is on screen.
  // `overrideScan` remembers WHICH commit path opened it, so acknowledging
  // resumes that path instead of collapsing both into a plain publish.
  const [ack, setAck] = useState<{ overrideScan: boolean } | null>(null)
  /** Latch making a confirmed publish at-most-once; see `confirmPublish`. */
  const publishInFlight = useRef(false)
  const [ttlHours, setTtlHours] = useState<string>('Persistent (no expiry)')
  // A TTL change invalidates an existing preview — the previewed TTL
  // must match the confirmed one, so force a fresh preview.
  const onTtlChange = (v: string) => { setTtlHours(v); setPreview(null) }

  const selected = unified.find(p => p.id === selectedId)
  // Updating the live site deploys with the profile whose account holds it. The
  // deploy reuses the site it finds by tag in the account it runs against, so the
  // default profile, pointed at a different account, would create a second site
  // under a new URL instead of updating this one.
  const updatingLiveSite = !!liveSite && !!selected && selected.id === publicWebRow?.id
  const deployProfile = updatingLiveSite ? (liveSite?.profile ?? '') : ''
  const busyPublishingLabel = updatingLiveSite
    ? i18nT('components.publishHub.updating_in_progress')
    : i18nT('components.publishHub.publishing_2')
  // Whether a TTL may be chosen for the CURRENT selection. One condition, read by
  // both the control's visibility and the value everything downstream uses, because
  // the bug here was those two disagreeing: `ttlHours` is a single piece of state
  // shared across rows, so picking "72 hours" on an app row and then switching to a
  // core row that cannot expire hid the control while leaving the choice standing —
  // and the acknowledgment modal went on promising a time-boxed exposure for a link
  // that is permanent. Deriving the value rather than resetting the state on
  // selection means no ordering or missed reset can bring the promise back.
  const ttlSelectable = ttlSelectableFor(selected)
  const selectedTtlHours = () => effectiveTtlHours(ttlHours, selected)
  const [visibilityChoice, setVisibilityChoice] = useState<PublishVisibility>('PUBLIC')
  // An expired publication counts as not yet published: it gets a first publish's choices.
  const existingVisibility = publication && !expiredPublication ? (publication.visibility ?? 'PUBLIC') : null
  const alreadyPublished = existingVisibility != null
  const visibilityOptions = visibilityOptionsFor(selected, alreadyPublished)
  const selectedVisibility = effectiveVisibility(visibilityChoice, selected, existingVisibility)
  const [expiryChoice, setExpiryChoice] = useState<ExpiryChoice | undefined>(undefined)
  const expiryOptions = expiryOptionsFor(selected, alreadyPublished)
  const selectedExpiry = effectiveExpiry(expiryChoice, selected, alreadyPublished)
  // The exposure warning and the acknowledgment describe a public link, so both need a
  // destination that serves without login AND a request that asks for public.
  const exposesPublicly = selected?.publicReachable !== false
    && (!selected?.core || selectedVisibility === 'PUBLIC')
  // A core row can be SELECTED while unconfigured (its remedy is its own hint, so
  // it is selected rather than routed away — see the provider-list onClick). But an
  // unconfigured destination cannot publish, so the confirm step must NOT offer a
  // live Publish CTA that only fails after the acknowledgment: show the remedy and a
  // link to set the destination up instead.
  const unconfiguredCore = !!(selected?.core && !selected.configured)

  /** First call: no confirm → get preview or scan-blocked. */
  const requestPreview = async () => {
    // Not while a withdrawal is pending: the publish would race the DELETE.
    if (!selected || unpublishing) return
    setBusy(true)
    setScanBlocked(null)
    setPreview(null)
    try {
      if (selected.core) {
        // A core row does NOT publish here. For a publicly reachable destination,
        // PublicPublishAckModal is the blocking acknowledgment in front of the publish
        // (#3599), and it is reached from the confirm step -- so posting on this first
        // click would make content world-readable with no consent shown at all. The
        // backend has no preview to return for this path, so the confirm step is
        // entered locally: consent is about what is ABOUT to happen, not about a digest.
        setPreview({ requires_confirm: true, core: true })
        return
      }
      const resp = await api.publishToProvider(
        artifact.slug, selected.id, selected.app, selectedTtlHours(), deployProfile || undefined,
      )
      const outcome = readPublishOutcome(resp)
      if (resp?.requires_confirm) {
        setPreview(resp)
        setContentDigest(typeof resp.content_digest === 'string' ? resp.content_digest : '')
        setPreviewIdentity({
          profile: typeof resp.profile === 'string' ? resp.profile : '',
          region: typeof resp.region === 'string' ? resp.region : '',
        })
      } else if (resp?.blocked && resp?.reason === 'scan') {
        // The scan-block 409 carries preview bindings too --
        // store them so an override-confirm is pinned to the scanned
        // content and the resolved identity.
        setContentDigest(typeof resp.content_digest === 'string' ? resp.content_digest : '')
        setPreviewIdentity({
          profile: typeof resp.profile === 'string' ? resp.profile : '',
          region: typeof resp.region === 'string' ? resp.region : '',
        })
        setScanBlocked({ findings: resp.findings as string, count: resp.count as number, credential: !!resp.credential })
      } else if (resp?.error) {
        setResult({ error: String(resp.error) })
      } else if (outcome) {
        // Immediate success (already deployed / no confirm needed), or a
        // persisted push failure the route reported with a 200.
        setResult('error' in outcome ? { error: outcome.error } : { url: outcome.url, notice: outcome.notice, notice_code: outcome.notice_code })
        if (!('error' in outcome) && isPublicWebDeploy(selected)) seedPublishedSite(outcome.url)
      } else {
        setResult({ error: i18nT('components.publishHub.unexpected_response') })
      }
    } catch (err: unknown) {
      setResult({ error: err instanceof Error ? err.message : i18nT('components.publishHub.publish_failed') })
    } finally {
      setBusy(false)
    }
  }

  /** Second call: confirm=true to proceed (+ optional override_scan). */
  const confirmPublish = async (overrideScan = false) => {
    if (!selected || unpublishing) return
    // A confirmed publish must happen AT MOST ONCE per acknowledgment. `busy`
    // alone cannot enforce that: the acknowledgment lives inside `Modal`'s
    // <AnimatePresence>, so on close framer-motion keeps rendering the exiting
    // subtree from the element it captured BEFORE `busy` flipped -- an enabled
    // `danger` button, still hit-testable for the exit duration. A second click
    // there would issue a second confirmed deploy of the same slug. A ref is
    // the latch because it is written synchronously, so it is already set for a
    // click dispatched in the same render generation (state would still read
    // stale). Released in `finally`, so a failed publish stays retryable.
    if (publishInFlight.current) return
    publishInFlight.current = true
    setBusy(true)
    try {
      if (selected.core) {
        // Reached only from the acknowledgment, same as the app path. A core row MUST NOT
        // go through the deploy endpoint below: with no app endpoint that path falls back
        // to `/api/deploy/deploy`, the per-artifact deploy machinery this destination
        // exists to replace.
        //
        // The withdrawal outcomes this publish supersedes are the ones already settled
        // when it is sent. Captured now, because the response can land after a newer
        // withdrawal began (from a reopened panel), and that one must stay.
        const mutations = queryClient.getMutationCache()
        const supersededWithdrawals = mutations
          .findAll({ mutationKey: ['artifact-unpublish', artifact.slug] })
          .filter(m => m.state.status !== 'pending')
        const resp = await api.publishArtifactToCoreProvider(
          artifact.slug,
          selected.id,
          selectedVisibility,
          selectedVisibility === 'SHARED' ? (publication?.shared_with ?? []) : [],
          selectedExpiry,
        )
        const outcome = readPublishOutcome(resp)
        if (!outcome) {
          // Same condition, same wording as the app path below: the response carried
          // neither a link nor a publication.
          setResult({ error: typeof resp?.error === 'string' ? resp.error : i18nT('components.publishHub.unexpected_response') })
        } else {
          setResult('error' in outcome ? { error: outcome.error } : { url: outcome.url, notice: outcome.notice, notice_code: outcome.notice_code })
          // The publish wrote the artifact's publication record, and nothing else tells
          // the cached views: refetch them, so a reopened panel shows the card and Unpublish.
          void invalidatePublicationViews(artifact.slug)
          // An earlier withdrawal's outcome (a refusal) is about the copy this publish
          // replaced; drop it so a reopened panel does not show it beside the new one.
          if (!('error' in outcome)) supersededWithdrawals.forEach(m => mutations.remove(m))
        }
        return
      }
      const endpoint = selected.app?.endpoint || '/api/deploy/deploy'
      const payload: Record<string, unknown> = {
        site_id: artifact.slug,
        artifact_slug: artifact.slug,
        provider_id: selected.id,
        confirm: true,
        ttl_hours: selectedTtlHours(),
      }
      if (contentDigest) payload.expected_content_digest = contentDigest
      if (deployProfile) payload.profile = deployProfile
      // Bind the previewed identity -- backend 409s (stale_preview) if
      // the resolved profile/region drifted between preview and confirm.
      if (previewIdentity.profile) payload.expected_profile = previewIdentity.profile
      if (previewIdentity.region) payload.expected_region = previewIdentity.region
      if (overrideScan) payload.override_scan = true
      const r = await apiTransport.request(endpoint, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-Session-Key': 'dashboard:ui' },
        body: JSON.stringify(payload),
      })
      const data = r.ok ? await r.json() : await failedReplyFields(r)
      const outcome = readPublishOutcome(data)
      if (data?.code === 'stale_preview') {
        // Content changed since preview — force re-preview
        setPreview(null)
        setContentDigest('')
        setResult({ error: i18nT('components.publishHub.content_changed_since_preview_re_run_publish_to') })
      } else if (data?.blocked && data?.reason === 'scan') {
        setScanBlocked({ findings: data.findings, count: data.count, credential: !!data.credential })
        setPreview(null)
      } else if (data?.error) {
        // Checked BEFORE the outcome: an error response is authoritative even if
        // it happens to carry other fields. `details` and `remediation` ride
        // along so the banner can hold the plain sentence while the technical
        // half goes behind the Details toggle.
        setResult({
          error: data.error,
          ...(typeof data.details === 'string' && data.details ? { details: data.details } : {}),
          ...(typeof data.remediation === 'string' && data.remediation
            ? { remediation: data.remediation } : {}),
        })
      } else if (outcome) {
        // `notice_code` travels with `notice` here for the same reason as the two
        // sibling sites above: the catalog selector keys the remedy copy off the code,
        // so dropping it silently downgrades a `distribution_disabled` notice to the
        // generic warning -- the one case whose whole point is telling the user how to
        // re-enable. Every site that reads an outcome must copy BOTH fields.
        setResult('error' in outcome ? { error: outcome.error } : { url: outcome.url, notice: outcome.notice, notice_code: outcome.notice_code })
        if (!('error' in outcome) && isPublicWebDeploy(selected)) seedPublishedSite(outcome.url)
      } else {
        // An unrecognized shape is a failure we cannot describe — say so.
        // Reporting it as `{url: ''}` (the previous shape) rendered the error
        // branch with an UNDEFINED message: a bare red icon and no text, on a
        // publish that had in fact succeeded.
        setResult({ error: i18nT('components.publishHub.unexpected_response') })
      }
    } catch (err: unknown) {
      setResult({ error: err instanceof Error ? err.message : i18nT('components.publishHub.publish_failed') })
    } finally {
      setBusy(false)
      publishInFlight.current = false
    }
  }

  /** The one place a commit click lands, for BOTH paths (clean confirm and scan
   *  override). A publicly reachable destination goes through the blocking
   *  acknowledgment first, and the acknowledgment's confirm is what calls
   *  `confirmPublish`. A destination that requires authentication publishes on this
   *  click: the acknowledgment's sentence -- "publish publicly" -- is false there, and
   *  the same `scanBlocked` reset the acknowledgment performs is done here so the
   *  override path settles identically whichever way it went. */
  const commitPublish = (overrideScan: boolean) => {
    if (unpublishing) return
    if (exposesPublicly) {
      setAck({ overrideScan })
      return
    }
    if (overrideScan) setScanBlocked(null)
    void confirmPublish(overrideScan)
  }

  // The artifact's own publication, with the way to withdraw it. Shown for an expired one
  // too: its record still blocks a publish elsewhere. Rendered outside destination
  // discovery, so a failed or empty listing never hides the way to withdraw the copy.
  const publicationCard = publication && (
    <div data-testid="publish-hub-publication" className="px-3 py-2.5 rounded-md border border-border space-y-2">
      <div className="flex items-center gap-2 text-sm font-medium text-text">
        <Globe size={16} className="text-accent shrink-0" />
        {/* An expired card names only its destination: the line below carries the date. */}
        {publication.expired
          ? publicationLabel
          : i18nT('pages.artifactDetailPage.published_to_provider', { provider: publicationLabel })}
      </div>
      {publication.expired && (
        <p className="text-[12px] text-warn-text">
          {i18nT('components.publishHub.previous_link_expired', { date: fmtDate(publication.expires_at) })}
        </p>
      )}
      {publicationUrl && (
        <div className="text-[12px] font-mono text-text break-all">{publicationUrl}</div>
      )}
      <Btn danger onClick={() => { void requestUnpublish() }} disabled={unpublishing || busy}>
        <CloudOff size={12} /> {unpublishing ? i18nT('components.publishHub.unpublishing') : unpublishLabel}
      </Btn>
    </div>
  )

  // A refused withdrawal's notice stands on its own: the refetch after a refusal can
  // remove the publication, and with it the card, while the reason still applies.
  const withdrawal = (publicationCard || unpublishMessage) && (
    <div className="space-y-2">
      {/* No hand-off: navigating away could lose unsaved edits in the artifact editor buffer. */}
      <ErrorNotice
        title={i18nT('components.publishHub.unpublish_failed')}
        message={unpublishMessage}
        messagePlacement="below"
        // Only a 502/503 is the destination failing to confirm or being unreachable. A
        // 409 (publication changed) or a failure that never reached the gateway did not
        // contact the destination, so the reason alone says what to do.
        footer={lastWithdrawal?.httpStatus !== 502 && lastWithdrawal?.httpStatus !== 503 ? undefined : <p>{i18nT('components.publishHub.unpublish_failed_next_step', {
          provider: coreProviders.find(p => p.name === lastWithdrawal?.provider)?.display_name
            || lastWithdrawal?.provider || '',
        })}</p>}
      />
      {publicationCard}
    </div>
  )

  // While EITHER provider source is still loading, hold a skeleton rather than the
  // empty state. `unified.length === 0` is true during that window too, so without
  // this gate a stock build flashes "No publish providers available" before the core
  // row arrives from its query.
  if (providersQuery.isLoading || coreQuery.isLoading) {
    return (
      <Card>
        <div className="flex items-center justify-between mb-2">
          <span className="text-sm font-semibold text-text-strong">{i18nT('components.publishHub.publish')}</span>
          {onClose && <Btn onClick={onClose} aria-label={i18nT('components.publishHub.close_publish_panel')}><X size={12} /></Btn>}
        </div>
        {withdrawal && <div className="mb-3">{withdrawal}</div>}
        <ContentSkeleton rows={2} />
        {confirmDialog}
      </Card>
    )
  }

  if (unified.length === 0) {
    return (
      <Card>
        <div className="flex items-center justify-between mb-2">
          <span className="text-sm font-semibold text-text-strong">{i18nT('components.publishHub.publish')}</span>
          {onClose && <Btn onClick={onClose} aria-label={i18nT('components.publishHub.close_publish_panel')}><X size={12} /></Btn>}
        </div>
        {withdrawal && <div className="mb-3">{withdrawal}</div>}
        <p className="text-sm text-muted">{i18nT('components.publishHub.no_publish_providers_available_for_this_artifact')}</p>
        {confirmDialog}
      </Card>
    )
  }

  return (
    <Card>
      <div className="flex items-center justify-between mb-3">
        <span className="text-sm font-semibold text-text-strong">{i18nT('components.publishHub.publish')}</span>
        {onClose && <Btn onClick={onClose} aria-label={i18nT('components.publishHub.close_publish_panel')}><X size={12} /></Btn>}
      </div>

      {/* Above the list / destination switch, so every view shows the publication and a
          pending or refused withdrawal: an expired publication opens on its own
          destination, and a reopened panel lands there again. */}
      {/* Also on a failed publish: a switch to another destination is refused with
          "unpublish first", and this is where that is done. */}
      {(!result || result.error) && withdrawal && <div className="mb-3">{withdrawal}</div>}

      {/* Provider list. Also shown when the preselected destination (an expired
          publication's own) is not among those listed. */}
      {!selected && (
        <div className="space-y-2">
          {/* The lookup never holds the list back: the destinations stay usable
              while it runs, and a failed lookup leaves them as they are. */}
          {lookupLiveSite && sitesQuery.isLoading && (
            <p role="status" className="text-[12px] text-muted">
              {i18nT('components.publishHub.checking_for_existing_public_link')}
            </p>
          )}
          {/* No hand-off: this panel sits on the artifact page beside an editable
              buffer, and the hand-off navigates away from unsaved edits. Check
              again re-reads the listing in place, and the destinations below
              stay usable. */}
          <ErrorNotice
            title={i18nT('components.publishHub.existing_link_check_failed')}
            message={lookupFailure || null}
            messagePlacement="below"
            footer={lookupFailure && (
              <div className="space-y-2">
                {/* With a link on screen the update already targets that page. */}
                {!liveSite && <p>{i18nT('components.publishHub.existing_link_check_failed_hint')}</p>}
                <Btn onClick={() => { void sitesQuery.refetch() }} disabled={sitesQuery.isFetching}>
                  {i18nT('components.publishHub.check_again')}
                </Btn>
              </div>
            )}
          />
          {/* An artifact already on the public web shows its link, and the
              public-web row becomes an update of that same site. Same tone and
              wording as the detail page's published-copy line. */}
          {liveSite && publicWebRow && (
            <div className="px-3 py-2.5 rounded-md border border-info/40 bg-info-subtle space-y-2">
              <div className="flex items-center gap-2 text-sm font-medium text-text">
                <Globe size={16} className="text-info shrink-0" />
                {i18nT('components.publishHub.published_on_public_web')}
              </div>
              {liveUrl && (
                <div className="text-[12px] font-mono text-text break-all">{liveUrl}</div>
              )}
              <div className="flex flex-wrap gap-2">
                {liveUrl && (
                  <a
                    href={liveUrl}
                    target="_blank"
                    rel="noreferrer"
                    className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-md border border-border text-[13px] text-text hover:border-border-strong hover:bg-bg-hover"
                  >
                    <ExternalLink size={12} /> {i18nT('components.publishHub.open_published_page')}
                  </a>
                )}
                <Btn primary onClick={() => setSelectedId(publicWebRow.id)} disabled={unpublishing}>
                  <Upload size={12} /> {i18nT('components.publishHub.update_same_url')}
                </Btn>
              </div>
              <p className="text-[12px] text-muted">{i18nT('components.publishHub.update_reviewed_first')}</p>
            </div>
          )}
          {unified.filter(p => !(liveSite && p.id === publicWebRow?.id)).map(p => {
            const Icon = p.icon
            return (
              <button
                key={p.id}
                type="button"
                disabled={unpublishing}
                className="w-full flex items-center gap-3 px-3 py-2.5 rounded-md border border-border hover:border-accent/40 hover:bg-accent-subtle transition-all text-left cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed"
                onClick={() => {
                  if (p.configured) {
                    setSelectedId(p.id)
                  } else if (p.core) {
                    // Select it rather than navigating. A core destination's setup is
                    // described by its OWN hint, shown below; sending the user to the
                    // deploy setup page would explain a different destination's flow.
                    setSelectedId(p.id)
                  } else {
                    navigate(p.setupRoute || '/deploy')
                  }
                }}
              >
                <Icon size={16} className="text-accent shrink-0" />
                <div className="flex-1 min-w-0">
                  <div className="text-sm font-medium text-text">{p.label}</div>
                  {!p.configured && (
                    <div className="text-[11px] text-warn flex items-center gap-1">
                      <Settings size={10} /> {i18nT('components.publishHub.setup_required')}
                    </div>
                  )}
                  {!p.configured && p.installHint && (
                    <div className="mt-1.5 text-[11px] leading-relaxed text-muted whitespace-pre-line">
                      {p.installHint}
                    </div>
                  )}
                </div>
              </button>
            )
          })}
        </div>
      )}

      {/* Preview — shows what will happen, user must confirm */}
      {selected && preview && !result && !scanBlocked && (
        <div className="space-y-3">
          <div className="text-sm text-muted">
            {updatingLiveSite
              ? i18nT('components.publishHub.ready_to_update')
              : i18nT('components.publishHub.publishing')} <span className="font-mono font-semibold text-text">{artifact.slug}</span> {i18nT('components.publishHub.via')}{' '}
            <span className="font-semibold text-text">{selected.label}</span>
          </div>
          <div className="text-[12px] text-muted space-y-1">
            {/* The deploy's own preview line speaks of a first publish; an update
                restates what it replaces instead. */}
            {updatingLiveSite
              ? <p className="text-text">{i18nT('components.publishHub.update_replaces_published_page')}</p>
              : typeof preview.message === 'string' && <p>{preview.message}</p>}
            {typeof preview.bytes === 'number' && <p>{i18nT('components.publishHub.size_kb', { size: (preview.bytes / 1024).toFixed(1) })}</p>}
            {typeof preview.scan === 'string' && <p>{i18nT('components.publishHub.scan')} {preview.scan}</p>}
            {selected.core && (visibilityOptions.length > 0 || alreadyPublished) && selectedVisibility !== 'SHARED' && (
              <p>
                {i18nT('components.publishHub.visibility')}:{' '}
                <span className="font-semibold text-text">{visibilityLabel(selectedVisibility)}</span>
              </p>
            )}
            {selectedExpiry !== undefined && (
              <p>
                {i18nT('components.publishHub.expiry')}:{' '}
                <span className="font-semibold text-text">{expiryLabel(selectedExpiry)}</span>
              </p>
            )}
          </div>
          {exposesPublicly && (
            <div className="flex items-start gap-2 text-[12px] text-warn-text p-2 rounded border border-warn/30 bg-warn-subtle">
              <AlertTriangle className="lucide-inline shrink-0" />
              <span>{i18nT('components.publishHub.public_exposure_warning')}</span>
            </div>
          )}
          <div className="flex gap-2">
            <Btn primary onClick={() => commitPublish(false)} disabled={busy || unpublishing}>
              {busy ? busyPublishingLabel : <><Upload size={12} /> {updatingLiveSite
                ? i18nT('components.publishHub.confirm_update')
                : selected.core && selectedVisibility === 'PRIVATE'
                  ? i18nT('components.publishHub.confirm_publish_private')
                  : i18nT('components.publishHub.confirm_publish')}</>}
            </Btn>
            <Btn onClick={() => { setPreview(null); setSelectedId('') }}>{i18nT('components.publishHub.back')}</Btn>
          </div>
        </div>
      )}

      {/* Scan blocked — user must acknowledge findings to override */}
      {selected && scanBlocked && !result && (
        <div className="space-y-3">
          <div className="flex items-center gap-2 text-sm text-warn">
            <AlertCircle size={14} /> {i18nT('components.publishHub.scan_blocked_finding', { count: scanBlocked.count })}
          </div>
          <div className="text-[12px] text-muted p-2 rounded border border-warn/30 bg-warn-subtle">
            {scanBlocked.findings}
          </div>
          {scanBlocked.credential ? (
            <>
              <p className="text-[12px] text-warn font-medium">
                {i18nT('components.publishHub.credential_security_findings_cannot_be_overridde')}
              </p>
              <div className="flex gap-2">
                <Btn onClick={() => { setScanBlocked(null); setSelectedId('') }}>{i18nT('components.publishHub.cancel')}</Btn>
              </div>
            </>
          ) : (
            <>
              <p className="text-[12px] text-muted">
                {i18nT('components.publishHub.publishing_is_blocked_until_scan_findings_are_re')}
              </p>
              {exposesPublicly && (
                <div className="flex items-start gap-2 text-[12px] text-warn-text p-2 rounded border border-warn/30 bg-warn-subtle">
                  <AlertTriangle className="lucide-inline shrink-0" />
                  <span>{i18nT('components.publishHub.public_exposure_warning')}</span>
                </div>
              )}
              <div className="flex gap-2">
                <Btn danger onClick={() => commitPublish(true)} disabled={busy || unpublishing}>
                  {busy ? busyPublishingLabel : i18nT('components.publishHub.override_publish_anyway')}
                </Btn>
                <Btn onClick={() => { setScanBlocked(null); setSelectedId('') }}>{i18nT('components.publishHub.cancel')}</Btn>
              </div>
            </>
          )}
        </div>
      )}

      {/* Initial confirm step — request preview */}
      {selected && !preview && !result && !scanBlocked && (
        <div className="space-y-3">
          <div className="text-sm text-muted">
            {updatingLiveSite
              ? i18nT('components.publishHub.update_question_lead')
              : i18nT('components.publishHub.publish')} <span className="font-mono font-semibold text-text">{artifact.slug}</span> {i18nT('components.publishHub.via')}{' '}
            <span className="font-semibold text-text">{selected.label}</span>?
          </div>
          {updatingLiveSite && (
            <p className="text-[12px] text-text">{i18nT('components.publishHub.update_replaces_published_page')}</p>
          )}
          {/* Unconfigured core destination: no live Publish. Offering one here lets the
              user pass the acknowledgment and only THEN hit a failure. Show the remedy
              (the provider's own hint) plus a link to set it up, and no Publish CTA. */}
          {unconfiguredCore ? (
            <>
              {selected.installHint && (
                <div className="text-[12px] leading-relaxed text-muted whitespace-pre-line">
                  {selected.installHint}
                </div>
              )}
              <div className="flex gap-2">
                <Btn primary onClick={() => navigate('/deploy')}>
                  <Settings size={12} /> {i18nT('components.publishHub.open_artifact_deploy')}
                </Btn>
                <Btn onClick={() => setSelectedId('')}>{i18nT('components.publishHub.back')}</Btn>
              </div>
            </>
          ) : (
            <>
          {/* A core row offers only the expiry periods its destination declares, on a
              first publish; the deploy TTL control is for the other rows, because the core
              publish route carries no `ttl_hours`. Both controls render from the same
              predicates their values derive from, so a hidden control can never leave a
              live choice behind it. */}
          {visibilityOptions.length > 0 && (
          <fieldset>
            <legend className="text-[11px] text-muted mb-1">{i18nT('components.publishHub.visibility')}</legend>
            <div className="flex gap-4">
              {visibilityOptions.map(v => {
                const label = visibilityLabel(v)
                return (
                <label key={v} className="flex items-center gap-1.5 text-sm text-text cursor-pointer">
                  <input
                    type="radio"
                    name="publish-visibility"
                    value={v}
                    aria-label={label}
                    checked={selectedVisibility === v}
                    onChange={() => setVisibilityChoice(v)}
                  />
                  {label}
                </label>
                )
              })}
            </div>
          </fieldset>
          )}
          {expiryOptions.length > 0 && (
          <div>
            <label className="text-[11px] text-muted block mb-1">{i18nT('components.publishHub.expiry')}</label>
            <SimpleSelect
              options={expiryOptions.map(v => (v === null ? NO_EXPIRY : String(v)))}
              optionLabels={expiryOptions.map(expiryLabel)}
              value={selectedExpiry === null ? NO_EXPIRY : String(selectedExpiry ?? '')}
              onChange={v => setExpiryChoice(v === NO_EXPIRY ? null : Number(v))}
              aria-label={i18nT('components.publishHub.expiry')}
            />
          </div>
          )}
          {ttlSelectable && (
          <div>
            <label className="text-[11px] text-muted block mb-1">{i18nT('components.publishHub.ttl_time_to_live')}</label>
            <SimpleSelect
              options={['Persistent (no expiry)', '72 hours (requires reaper)']}
              value={ttlHours}
              onChange={onTtlChange}
              aria-label={i18nT('components.publishHub.ttl_time_to_live')}
            />
            {/* An update re-arms the expiry for the page that already exists, so
                a time limit chosen here can delete a page that is persistent today. */}
            {updatingLiveSite && (
              <p className="mt-1 text-[11px] text-muted">{i18nT('components.publishHub.update_ttl_applies_to_page')}</p>
            )}
          </div>
          )}
          <div className="flex gap-2">
            <Btn primary onClick={requestPreview} disabled={busy || unpublishing}>
              {busy ? i18nT('components.publishHub.checking') : <><Upload size={12} /> {updatingLiveSite
                ? i18nT('components.publishHub.review_update')
                : i18nT('components.publishHub.publish')}</>}
            </Btn>
            <Btn onClick={() => setSelectedId('')}>{i18nT('components.publishHub.back')}</Btn>
          </div>
            </>
          )}
        </div>
      )}

      {/* Result */}
      {result && (
        <div className="space-y-2">
          {result.error ? (
            <div className="space-y-1.5">
              {/* Through ErrorNotice rather than a hand-written danger row: a
                  failed publish is a dead end that needs the structured surface
                  and the agent hand-off (errors-use-error-notice). */}
              <ErrorNotice message={result.error} askAgent />
              {/* Same split the deploy refusals use: the sentence stays in the
                  banner, the stack and parameter names go one click away. */}
              <ErrorDetails details={result.details} remediation={result.remediation} />
            </div>
          ) : (
            <div className="space-y-1.5">
              <div className="flex items-center gap-2 text-sm text-ok">
                <Check size={14} /> {i18nT('components.publishHub.published')}
                {result.url && safeHttpUrl(result.url) && (
                  <a href={safeHttpUrl(result.url)!} target="_blank" rel="noreferrer" className="text-accent hover:underline inline-flex items-center gap-1">
                    <ExternalLink size={12} /> {result.url}
                  </a>
                )}
              </div>
              {/* A notice rides WITH a success: the publish worked, the link just
                  is not reachable yet. Neutral/warn line beside the link, never
                  the danger surface `error` drives. */}
              {result.notice && (
                <div className="flex items-start gap-1.5 text-[12px] text-warn">
                  <AlertTriangle className="lucide-inline shrink-0" />
                  <span>{i18nT(publishNoticeKey({
                    rolling_out: 'components.publishHub.published_still_rolling_out',
                    distribution_disabled: 'components.publishHub.published_distribution_disabled',
                    origin_mismatch: 'components.publishHub.published_origin_mismatch',
                    notice_generic: 'components.publishHub.published_notice_generic',
                  }, result.notice_code))}</span>
                </div>
              )}
            </div>
          )}
          <Btn onClick={() => { setResult(null); setPreview(null); setScanBlocked(null); setSelectedId(''); onClose?.() }}>{i18nT('components.publishHub.done')}</Btn>
        </div>
      )}

      {/* Blocking public-exposure acknowledgment — the last thing between a
          human and a world-readable URL, for BOTH commit paths. Opened only by
          `commitPublish`, which never opens it for a destination that requires
          authentication: there the URL is not world-readable and the
          acknowledgment's own words would be untrue. */}
      <PublicPublishAckModal
        open={!!ack}
        target={artifact.slug}
        ttlHours={selectedTtlHours()}
        // The default sentence names `recall` and `destroy` -- the deploy surface's
        // actions. A core destination has neither, so it would be telling the user their
        // way out is something that does not exist. Say what actually ends the exposure.
        persistentExposureNote={
          !selected?.core
            ? undefined
            : typeof selectedExpiry === 'number'
              ? i18nT('components.publicPublishAckModal.exposure_window_provider_expiry', { count: selectedExpiry })
              : i18nT('components.publicPublishAckModal.exposure_window_persistent_withdrawable')
        }
        busy={busy}
        onCancel={() => setAck(null)}
        onConfirm={() => {
          const overrideScan = !!ack?.overrideScan
          if (overrideScan) setScanBlocked(null)
          // The acknowledgment stays MOUNTED and `busy`-disabled until the
          // publish settles, then closes. Closing first (the previous shape)
          // handed the exiting <AnimatePresence> subtree an enabled confirm
          // button for the exit duration; holding it open is what lets `busy`
          // actually reach the buttons. `confirmPublish` also latches, so the
          // at-most-once guarantee does not depend on this timing.
          void confirmPublish(overrideScan).finally(() => setAck(null))
        }}
      />
      {confirmDialog}
    </Card>
  )
}
