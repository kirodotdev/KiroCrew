import { useRef, useState } from 'react'
import Clickable from '../components/Clickable'
import { Link, useNavigate } from 'react-router-dom'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { AlertTriangle, ArrowLeft, Globe, Copy, Check, ExternalLink, RefreshCw, Trash2, Undo2, ShieldCheck, Terminal, ChevronDown, ChevronRight, Lock, CheckCircle, Rocket, Plus, Star } from 'lucide-react'
import type { Artifact } from '../types'
import { PageHeader, Card, CardTitle, StatCard, Btn, Input, Toggle , Badge} from '../components/ui'
import ErrorNotice from '../components/ErrorNotice'
import SimpleSelect from '../components/SimpleSelect'
import { useConfirm } from '../components/ConfirmDialog'
import PublicPublishAckModal from '../components/PublicPublishAckModal'
import ErrorDetails from '../components/ErrorDetails'
import DirectDeployFlow from '../components/DirectDeployFlow'
import { useDirectDeploy, TTL_CHOICES } from '../hooks/useDirectDeploy'
import InfoTip from '../components/InfoTip'
import { safeHttpUrl } from '../lib/safeUrl'
import { copyToClipboard, copyCode } from '../utils/clipboard'
import { formatCost } from '../utils/formatCost'
import { shlexQuote } from '../utils/posixQuote'

import { i18nT } from '../i18n/t'
import { Trans } from 'react-i18next'
import { fmtNumber, fmtRelative } from '../i18n/format'
import { ApiError, statusErrText, toApiError } from '../api/apiError'
import { errMessage } from '../utils/thunkError'
import { apiTransport } from '../api/apiTransport'
import { useOwnerOnlyAction } from '../hooks/sharedCrew/useOwnerOnlyAction'
const BASE = '/api/deploy'

// Shared copy affordance for this page's three copy sites. `code` routes a
// pasted-at-a-prompt shell command through copyCode (trims incidental
// whitespace); the two JSON/text sites use copyToClipboard verbatim. The check
// glyph is gated on the resolved boolean — never shown for a copy that did not
// actually land. Hoisted to module scope (rather than defined inside the page
// component) so its own `copied` state survives the page's re-renders instead
// of being torn down and rebuilt as a fresh component identity every time.
function CopyBtn({ text, code, size, children }: { text: string; code?: boolean; size: number; children: React.ReactNode }) {
  const [copied, setCopied] = useState(false)
  return (
    <Btn onClick={async () => {
      const ok = await (code ? copyCode(text) : copyToClipboard(text))
      if (ok) {
        setCopied(true)
        setTimeout(() => setCopied(false), 1500)
      }
    }}>
      {copied ? <Check size={size} className="text-ok" /> : <Copy size={size} />} {children}
    </Btn>
  )
}

// A one-line shell command with its own copy button — hoisted alongside
// CopyBtn for the same reason: kept inside the page component, a fresh
// function identity on every render would unmount/remount CopyBtn's `copied`
// state before the user ever saw the confirmation.
function CmdRow({ text }: { text: string }) {
  return (
    <div style={cmd}>
      {/* The command scrolls sideways on a narrow screen, so it takes a tab stop: a keyboard
          user otherwise cannot reach the end of it (axe scrollable-region-focusable). */}
      {/* eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex -- the tab stop IS the fix: a scroller that holds nothing focusable cannot be reached by keyboard otherwise */}
      <code tabIndex={0} style={{ overflow: 'auto', whiteSpace: 'nowrap' }}>{text}</code>
      <CopyBtn text={text} code size={11}>{i18nT('pages.artifactDeployPage.copy')}</CopyBtn>
    </div>
  )
}

/** The AWS sign-in commands, placed by the `<options/>` tag of the setup step's message.
 *  It takes no children: `<Trans>` wraps a self-closing component that has children in a
 *  new component type on every render, which would remount the rows and drop a copy check. */
function AwsLoginCommands() {
  return (
    <div style={{ marginTop: 6, display: 'flex', flexDirection: 'column', gap: 6 }}>
      <CmdRow text="aws configure sso        # recommended — short-lived, auto-refreshing" />
      <CmdRow text="aws configure --profile myweb   # or a long-lived named profile" />
    </div>
  )
}

interface ProfileEntry { name: string; region: string; account: string; verified_at: string; note: string }
interface ProfilesResp { profiles: ProfileEntry[]; default: string; available: string[] }
interface Site { site_id: string; bucket: string; distribution_id: string; status?: string; url?: string; profile?: string }
interface Reach { reachable: boolean; account?: string; s3_reachable?: boolean; cloudfront_reachable?: boolean; note?: string; detail?: string; profile?: string; error?: string }
// The LIVE resources a recall/destroy preview echoes back, resolved from the
// account by tag. Read defensively: an id the lookup could not see must degrade
// to '' so the confirmed call sends no expectation for it, rather than binding
// the teardown to the string "undefined".
interface SiteResources { bucket?: string; distribution_id?: string; distribution_arn?: string }
// One shape for both calls of the recall/destroy two-call guard: the unconfirmed
// call answers `requires_confirm` + `resources`, the confirmed one the teardown
// result, and `cancelled` marks the reply this page synthesizes locally when the
// user dismisses the dialog (paired with `status: 0`, which onSuccess filters).
interface SiteMutationResp {
  requires_confirm?: boolean
  action?: string
  site_id?: string
  resources?: SiteResources
  destructive?: boolean
  message?: string
  error?: string
  cancelled?: boolean
}

// Route all fetches through proper X-Session-Key header (client.ts pattern).
const _sk = { 'X-Session-Key': 'dashboard:ui' }
/** Catalog key per "Ready to deploy" column, resolved where the header renders —
 *  the same shape as `FILTER_LABEL_KEY` in chat-sidebar/SearchDock.tsx. `null` is the actions
 *  column, which carries no label. */
const READY_COLUMN_KEY: (string | null)[] = [
  'pages.artifactDeployPage.col_name',
  'pages.artifactDeployPage.col_status',
  'pages.artifactDeployPage.col_est_cost',
  'pages.artifactDeployPage.col_profile',
  'pages.artifactDeployPage.col_expiry',
  null,
]
// A non-2xx reply becomes a thrown `ApiError` (status + the backend's own
// `error`/`detail` text, via the shared factory), so a 4xx/5xx body reaches
// useQuery/useMutation `.error` instead of being handed back as `data`.
async function jget<T>(path: string): Promise<T> {
  const r = await fetch(BASE + path, { headers: { ..._sk } })
  if (!r.ok) throw await toApiError(r)
  return (await r.json()) as T
}
async function jsend<T>(path: string, body: unknown, method = 'POST'): Promise<{ status: number; data: T }> {
  const r = await apiTransport.request(BASE + path, { method, headers: { 'Content-Type': 'application/json', ..._sk }, body: JSON.stringify(body) })
  if (!r.ok) throw await toApiError(r)
  return { status: r.status, data: (await r.json()) as T }
}
// A failed pending confirm/dismiss, read through the same factory, so a proxy's
// HTML or plain-text 5xx shows its status or text rather than a JSON parse
// error. A reply with no reason keeps the card's `<action> failed (<status>)`.
async function pendingActionError(
  r: Response,
  failedKey: 'pages.artifactDeployPage.pending_deploy_failed_status' | 'pages.artifactDeployPage.dismiss_failed_status',
): Promise<ApiError> {
  const err = await toApiError(r)
  if (err.message === statusErrText(r.status, err.body)) err.message = i18nT(failedKey, { status: r.status })
  return err
}
// The top-level fields of a JSON object body, or `{}` for any other body.
function jsonBodyFields(body: string): Record<string, unknown> {
  try {
    const parsed: unknown = JSON.parse(body)
    return parsed && typeof parsed === 'object' && !Array.isArray(parsed) ? (parsed as Record<string, unknown>) : {}
  } catch {
    return {}
  }
}

const chip: React.CSSProperties = { background: 'var(--bg)', border: '1px solid var(--border)', color: 'var(--muted)', padding: '1px 7px', borderRadius: 9999, fontSize: 10.5, fontFamily: 'ui-monospace,Menlo,monospace' }
const cmd: React.CSSProperties = { background: 'var(--bg)', border: '1px solid var(--border)', borderRadius: 6, padding: '8px 10px', fontFamily: 'ui-monospace,Menlo,monospace', fontSize: 12, display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8 }
const label: React.CSSProperties = { fontSize: 11, color: 'var(--muted)', marginBottom: 4, display: 'block' }
const linkBtn: React.CSSProperties = { background: 'transparent', color: 'var(--accent)', border: '1px solid var(--accent-subtle)', padding: '6px 13px', borderRadius: 9999, fontSize: 12, fontWeight: 500, display: 'inline-flex', alignItems: 'center', gap: 5, textDecoration: 'none' }

export default function ArtifactDeployPage() {
  const qc = useQueryClient()
  const { confirm, confirmDialog } = useConfirm()
  const [reach, setReach] = useState<Reach | null>(null)
  const [policy, setPolicy] = useState('')
  const [boundaryPolicy, setBoundaryPolicy] = useState('')
  const [boundaryNote, setBoundaryNote] = useState('')
  const [policyTier, setPolicyTier] = useState<'static' | 'fullstack'>('static')
  const [notice, setNotice] = useState<string | null>(null)
  // Failed actions land here, separate from `notice` (success text only) so
  // the two never share one accent-styled card.
  const [failure, setFailure] = useState<string | null>(null)
  const [showGuide, setShowGuide] = useState(true)
  const [showSecurity, setShowSecurity] = useState(false)
  const [showNewProfile, setShowNewProfile] = useState(false)
  const [npName, setNpName] = useState('')
  const [npRegion, setNpRegion] = useState('us-west-2')
  const [npAccount, setNpAccount] = useState('')
  const [npRole, setNpRole] = useState('')
  const [npCreate, setNpCreate] = useState(false)

  const cfgQ = useQuery<{
    cloudDeploymentEnabled?: boolean
    cloudDeploymentDisabledReason?: string
    reaperInstallScript?: string
  }>({
    queryKey: ['deploy-web', 'config'],
    queryFn: () => jget('/config'),
  })
  const deployCfg = cfgQ.data
  // Resolved server-side: the install path differs between a ~/.kirocrew and a
  // ~/.kiro/crew root, so the browser cannot spell it. Falls back to the bare
  // name only on an older gateway that does not send it.
  const cleanupScriptPath = deployCfg?.reaperInstallScript || 'install-reaper.sh'
  // Absent means an older backend that predates the flag — treat as enabled so a
  // version skew never hides a working deploy surface. Only an explicit false
  // withholds it.
  const cloudDeploymentDisabled = deployCfg?.cloudDeploymentEnabled === false

  const profilesQ = useQuery<ProfilesResp>({
    queryKey: ['deploy-web', 'profiles'],
    queryFn: () => jget('/profiles'),
    enabled: !cloudDeploymentDisabled,
  })
  const profilesResp = profilesQ.data
  const profiles = profilesResp?.profiles || []
  const defaultProfile = profilesResp?.default || ''
  const availableProfiles = profilesResp?.available || []

  const sitesQ = useQuery<{ sites: Site[]; configured: boolean; profile_errors?: string[]; error?: string }>({
    queryKey: ['deploy-web', 'sites'],
    queryFn: () => jget('/list'),
    refetchInterval: 30000,
  })
  const sitesResp = sitesQ.data
  const sites = sitesResp?.sites || []
  const profileErrors = sitesResp?.profile_errors || []
  // A host that cannot list at all (native Windows) still answers 200, so its
  // reason arrives in the body, never as `sitesQ.error`.
  const listError = sitesResp?.error || ''

  const webappQ = useQuery<{ artifacts: Artifact[] }>({
    queryKey: ['deploy-web', 'webapps'],
    queryFn: async () => {
      const r = await fetch('/api/artifacts?kind=webapp')
      if (!r.ok) throw await toApiError(r)
      return (await r.json()) as { artifacts: Artifact[] }
    },
    refetchInterval: 30000,
  })
  const webappResp = webappQ.data
  const webapps = (webappResp?.artifacts || []).filter((a) => a.webapp_metadata)
  const webappCost = (a: Artifact): number => {
    const est = a.webapp_metadata?.cost?.estimates || []
    return est.length ? Math.max(...est.map((e: { usd?: number }) => Number(e.usd) || 0)) : 0
  }
  const deployedWebapps = webapps.filter((a) => a.webapp_metadata?.deploy_target?.public_url)
  const draftWebapps = webapps.filter(
    (a) => !a.webapp_metadata?.deploy_target?.public_url && a.webapp_metadata?.lifecycle?.status !== 'expired')
  const navigate = useNavigate()
  const [draftProfiles, setDraftProfiles] = useState<Record<string, string>>({})
  // The chat hand-off is now the FALLBACK, not the action. It is reached only
  // when the backend says this app has no built static root for the direct path
  // to publish (`webapp_root_unavailable`) — and the button that reaches it says
  // "Deploy via agent", because a button labelled "Deploy" that opens a chat is
  // the loop this page was reported for (#12816).
  const launchDeployChat = (slug: string) => {
    const chosen = draftProfiles[slug] || defaultProfile
    ;(window as unknown as { __mc_chat_launch?: { message: string; ts: number } }).__mc_chat_launch = {
      message:
        `Deploy the app artifact "${slug}" to my AWS account using the ` +
        `artifact-deploy skill: adapt it to the deploy contract, ship it, and give me the public link.` +
        (chosen ? ` Use the AWS profile "${chosen}".` : ''),
      ts: Date.now(),
    }
    navigate('/chat')
  }
  const totalWebappUsd = deployedWebapps.reduce((s, a) => s + webappCost(a), 0)

  const refreshProfiles = () => {
    qc.invalidateQueries({ queryKey: ['deploy-web', 'profiles'] })
    qc.invalidateQueries({ queryKey: ['deploy-web', 'sites'] })
  }
  // jsend throws on any non-2xx reply, so every failure — a backend `{error}`
  // body as much as a network rejection — arrives here and is shown through
  // ErrorNotice; onSuccess only ever sees a 2xx.
  const addProfile = useMutation({
    mutationFn: (p: { name: string; region: string; create?: boolean; account?: string; role?: string; default?: boolean }) =>
      jsend<{ error?: string }>('/profiles', p),
    onSuccess: (_res, p) => {
      setFailure(null)
      setNotice(p.create
        ? i18nT('pages.artifactDeployPage.created_and_registered_profile', { name: p.name })
        : i18nT('pages.artifactDeployPage.registered_profile', { name: p.name }))
      setShowNewProfile(false); setNpName(''); setNpAccount(''); setNpRole(''); setNpCreate(false)
      refreshProfiles()
    },
    onError: (e) => setFailure((errMessage(e) || i18nT('components.errorBoundary.something_went_wrong'))),
  })
  const profilesHeld = useOwnerOnlyAction('saved_credentials.write')
  const setDefaultProfile = useMutation({
    mutationFn: (name: string) => jsend<{ error?: string }>(`/profiles/${encodeURIComponent(name)}`, { default: true }, 'PUT'),
    onSuccess: () => {
      setFailure(null)
      refreshProfiles()
    },
    onError: (e) => setFailure((errMessage(e) || i18nT('components.errorBoundary.something_went_wrong'))),
  })
  const removeProfile = useMutation({
    mutationFn: (name: string) => jsend<{ error?: string }>(`/profiles/${encodeURIComponent(name)}`, {}, 'DELETE'),
    onSuccess: () => {
      setFailure(null)
      setNotice(i18nT('pages.artifactDeployPage.removed_from_registry_your_aws_config_is_untouche'))
      refreshProfiles()
    },
    onError: (e) => setFailure((errMessage(e) || i18nT('components.errorBoundary.something_went_wrong'))),
  })
  // Each Verify is numbered, and only the newest one may set the verdict: two
  // checks can be in flight at once (one per profile row), and an older one
  // that lands last would otherwise show its profile's verdict under the
  // newer click.
  const verifySeq = useRef(0)
  // The profiles with a check in flight: each row's Verify stays locked until
  // its own check settles.
  const [verifying, setVerifying] = useState<ReadonlySet<string>>(() => new Set())
  const verify = useMutation({
    mutationFn: (name: string) => jsend<Reach>('/verify', { profile: name }),
    onMutate: (name) => {
      setVerifying(prev => new Set(prev).add(name))
      return { seq: ++verifySeq.current }
    },
    onSettled: (_data, _err, name) => {
      setVerifying(prev => { const next = new Set(prev); next.delete(name); return next })
    },
    onSuccess: ({ data }, _name, ctx) => {
      refreshProfiles()
      if (ctx?.seq === verifySeq.current) setReach(data)
    },
    // A rejected check (400 body or transport failure) is an unreachable
    // verdict too — it renders through the same unreachable notice below.
    onError: (e, name, ctx) => {
      if (ctx?.seq !== verifySeq.current) return
      setReach({ reachable: false, profile: name, error: (errMessage(e) || i18nT('components.errorBoundary.something_went_wrong')) })
    },
  })

  const loadPolicyMut = useMutation({
    mutationFn: () => jget<{ policy: string; boundary_policy?: string; boundary_policy_name?: string; boundary_note?: string }>(`/iam-policy?tier=${policyTier}`),
    onSuccess: (data) => {
      setFailure(null)
      setPolicy(data.policy)
      // Fullstack also requires the permissions-boundary policy —
      // iam:CreateRole is conditioned on it, so first deploy fails without it.
      setBoundaryPolicy(data.boundary_policy || '')
      setBoundaryNote(data.boundary_note ? `${data.boundary_note} (name: ${data.boundary_policy_name || ''})` : '')
    },
    onError: (e) => setFailure((errMessage(e) || i18nT('components.errorBoundary.something_went_wrong'))),
  })

  const recallMut = useMutation({
    // Two-call guard mirroring destroy — preview resolves the
    // LIVE resources, the dialog names them, and the confirmed call binds to
    // them so a recreated site is refused (409) instead of being emptied.
    // Either call failing throws out of jsend and lands in onError.
    mutationFn: async (s: Site): Promise<{ status: number; data: SiteMutationResp }> => {
      const prev = await jsend<SiteMutationResp>('/recall', { site_id: s.site_id, profile: s.profile || '' })
      const r: SiteResources = prev.data.resources || {}
      const ok = await confirm({
        title: i18nT('pages.artifactDeployPage.recall_title'),
        body: i18nT('pages.artifactDeployPage.recall_confirm', { name: s.site_id, bucket: r.bucket || '?' }),
        confirmLabel: i18nT('pages.artifactDeployPage.recall_button'),
      })
      if (!ok) return { status: 0, data: { cancelled: true } }
      return jsend<SiteMutationResp>('/recall', {
        site_id: s.site_id, confirm: true, profile: s.profile || '',
        expected_bucket: r.bucket || '', expected_distribution_id: r.distribution_id || '',
      })
    },
    onSuccess: ({ status }, s) => {
      if (status === 0) return
      setFailure(null)
      setNotice(i18nT('pages.artifactDeployPage.recalled', { name: s.site_id }))
      qc.invalidateQueries({ queryKey: ['deploy-web', 'sites'] })
    },
    onError: (e) => setFailure((errMessage(e) || i18nT('components.errorBoundary.something_went_wrong'))),
  })

  const destroyMut = useMutation({
    // Two-call guard on the irreversible path. The preview call
    // resolves the LIVE resources; the dialog names those; the confirmed
    // call binds to them so a site recreated since preview is refused (409).
    // Either call failing throws out of jsend and lands in onError.
    mutationFn: async (s: Site): Promise<{ status: number; data: SiteMutationResp }> => {
      const prev = await jsend<SiteMutationResp>('/destroy', { site_id: s.site_id, profile: s.profile || '' })
      const r: SiteResources = prev.data.resources || {}
      const ok = await confirm({
        title: i18nT('pages.artifactDeployPage.destroy_title'),
        body: i18nT('pages.artifactDeployPage.destroy_confirm', { name: s.site_id, bucket: r.bucket || '?', distribution: r.distribution_id || '?' }),
        confirmLabel: i18nT('pages.artifactDeployPage.destroy_button'),
      })
      if (!ok) return { status: 0, data: { cancelled: true } }
      return jsend<SiteMutationResp>('/destroy', {
        site_id: s.site_id, confirm: true, profile: s.profile || '',
        expected_bucket: r.bucket || '', expected_distribution_id: r.distribution_id || '',
      })
    },
    onSuccess: ({ status }, s) => {
      if (status === 0) return
      setFailure(null)
      setNotice(i18nT('pages.artifactDeployPage.destroying', { name: s.site_id }))
      qc.invalidateQueries({ queryKey: ['deploy-web', 'sites'] })
    },
    onError: (e) => setFailure((errMessage(e) || i18nT('components.errorBoundary.something_went_wrong'))),
  })

  function loadPolicy() { loadPolicyMut.mutate() }
  function recall(s: Site) {
    // Confirmation happens inside the mutation using LIVE previewed resources.
    recallMut.mutate(s)
  }
  function destroy(s: Site) {
    // Confirmation happens inside the mutation using LIVE previewed resources.
    destroyMut.mutate(s)
  }

  // Computed stats for the StatCard row
  const totalDeployments = sites.length + deployedWebapps.length
  const estCost = totalWebappUsd

  return (
    <>
      <PageHeader title={i18nT('pages.artifactDeployPage.artifact_deploy')} subtitle={i18nT('pages.artifactDeployPage.one_console_for_deploying_artifacts_to_your_own')} />
      <div className="px-4 md:px-6 pb-8 overflow-y-auto flex-1 min-h-0" style={{ color: 'var(--text)' }}>

      {/* Deploy is a sub-surface of Artifacts: always give the way back to the
          gallery so the console never feels like a dead end. It sits inside the
          standard content container rather than above PageHeader, because the
          page shell requires the header to be the page's first element, and it
          uses the shared `Btn` primitive with no className of its own: the
          layout contract wants the primitive, and restyling one would add a site
          to the restyle ratchet, so the spacing lives on the wrapper. */}
      <div className="mb-4 pl-rail-offset-0 pr-rail-offset-0">
        <Btn
          onClick={() => navigate('/artifacts')}
          aria-label={i18nT('pages.artifactDeployPage.back_to_artifacts')}
        >
          <ArrowLeft size={14} aria-hidden="true" />
          {i18nT('pages.artifactDeployPage.back_to_artifacts')}
        </Btn>
      </div>
      {/* Cloud deployment withheld: the PROVISIONING half of this console is
          hidden below, but the deployments table and its recall/destroy actions
          stay — a policy that stops new deployments must not strand exposure
          created while it was still permitted, which is the same reason those
          routes are ungated on the backend. */}
      {cloudDeploymentDisabled && (
        <Card>
          <CardTitle>
            <Lock size={14} aria-hidden="true" />
            {i18nT('pages.artifactDeployPage.cloud_deployment_disabled')}
          </CardTitle>
          <p style={{ fontSize: 13, color: 'var(--muted)', margin: 0 }}>
            {deployCfg?.cloudDeploymentDisabledReason === 'native_windows'
              ? i18nT('pages.artifactDeployPage.cloud_deployment_disabled_windows_detail')
              : i18nT('pages.artifactDeployPage.cloud_deployment_disabled_detail')}
          </p>
        </Card>
      )}

      {/* StatCard row — mirrors AgentsPage/ArtifactsPage pattern */}
      <div className="grid gap-3.5 grid-cols-[repeat(auto-fit,minmax(150px,1fr))] mb-6">
        <StatCard label={i18nT('pages.artifactDeployPage.profiles')} value={fmtNumber(profiles.length)} />
        <StatCard label={i18nT('pages.artifactDeployPage.active_deployments')} value={fmtNumber(totalDeployments)} accent />
        <StatCard label={i18nT('pages.artifactDeployPage.ready_to_deploy')} value={fmtNumber(draftWebapps.length)} delay={60} />
        <StatCard label={i18nT('pages.artifactDeployPage.est_cost_not_a_bill')} value={estCost > 0 ? `≤ ${formatCost(estCost)}` : formatCost(0)} delay={120} />
      </div>

      {/* Read failures for the config + profiles queries. Sites/webapps report
          inside the Deployments card, beside their own Refresh button. */}
      {(cfgQ.isError || profilesQ.isError) && (
        <div className="flex flex-col gap-2 mb-3">
          {/* No hand-off while the new-profile form (npName/npAccount/npRole)
              is open — it is unsaved and the hand-off unmounts this page.
              With the form closed nothing on the page is at risk. */}
          <ErrorNotice message={cfgQ.isError ? (errMessage(cfgQ.error) || i18nT('components.errorBoundary.something_went_wrong')) : null} askAgent={!showNewProfile} />
          <ErrorNotice message={profilesQ.isError ? (errMessage(profilesQ.error) || i18nT('components.errorBoundary.something_went_wrong')) : null} askAgent={!showNewProfile} />
          <div>
            <Btn onClick={() => { if (cfgQ.isError) cfgQ.refetch(); if (profilesQ.isError) profilesQ.refetch() }}>
              <RefreshCw size={12} /> {i18nT('pages.artifactDeployPage.retry')}
            </Btn>
          </div>
        </div>
      )}

      {/* No hand-off while the new-profile form (npName/npAccount/npRole) is
          open — a failed register/verify/remove leaves it filled and unsaved,
          and the hand-off unmounts this page. With the form closed the inputs
          of every action here are already persisted, so hand-off is safe. */}
      <ErrorNotice message={failure} onDismiss={() => setFailure(null)} askAgent={!showNewProfile} className="mb-3" />

      {notice && (
        <Card style={{ whiteSpace: 'pre-wrap', borderColor: 'var(--accent)', fontSize: 12 }}>{notice}</Card>
      )}

      {!cloudDeploymentDisabled && (<>
      {/* Getting started guide */}
      <Card>
        <Clickable style={{ display: 'flex', alignItems: 'center', gap: 6, cursor: 'pointer', marginBottom: showGuide ? 12 : 0 }}
             aria-expanded={showGuide}
             onClick={() => setShowGuide((v) => !v)}>
          {showGuide ? <ChevronDown size={15} aria-hidden="true" /> : <ChevronRight size={15} aria-hidden="true" />}
          <CardTitle className="!mb-0"><Terminal size={15} aria-hidden="true" /> {i18nT('pages.artifactDeployPage.getting_started_one_time_aws_setup')}</CardTitle>
        </Clickable>
        {showGuide && (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 12, fontSize: 13 }}>
            <div>
              {/* The command list is part of the message so the "pick one" lead-in never ends a catalog value. */}
              <Trans i18nKey="pages.artifactDeployPage.authenticate_in_your_terminal" components={{ b: <b />, options: <AwsLoginCommands /> }} />
              <div style={{ marginTop: 8, padding: '8px 10px', borderRadius: 6, border: '1px solid var(--warn-border, #fde68a)', background: 'var(--warn-subtle, #fffbeb)', color: 'var(--warn-text)', fontSize: 11.5, lineHeight: 1.5 }}>
                <b>{i18nT('pages.artifactDeployPage.two_things_that_trip_people_up')}</b>
                <ul style={{ margin: '4px 0 0', paddingLeft: 16 }}>
                  <li><Trans i18nKey="pages.artifactDeployPage.configure_profile_on_gateway_host" components={{ b: <b />, aws: <code>{i18nT('pages.artifactDeployPage.aws')}</code> }} /></li>
                  <li><Trans i18nKey="pages.artifactDeployPage.sso_needs_cli_v2" components={{ b: <b />, error: <code>{i18nT('pages.artifactDeployPage.missing_sso_start_url_sso_region')}</code>, path: <code>{i18nT('pages.artifactDeployPage.path')}</code> }} /></li>
                </ul>
              </div>
            </div>
            <div><Trans i18nKey="pages.artifactDeployPage.enter_profile_then_save_and_verify" components={{ b: <b /> }} /></div>
            <div>
              <b>{i18nT('pages.artifactDeployPage.3_apply_the_iam_policy')}</b>{' '}
              <Trans
                i18nKey="pages.artifactDeployPage.apply_iam_policy_yourself"
                components={{ action: <b>{i18nT('pages.artifactDeployPage.get_iam_policy')}</b>, iam: <code>{i18nT('pages.artifactDeployPage.aws_iam')}</code> }}
              />
            </div>
            {/* Step 4 exists because its absence was a trap: the deploy TTL
                defaults to a finite window, a finite window needs this stack, and
                nothing above ever mentioned it — so a first deploy failed on a
                precondition the setup guide had never named. Optional, and the
                page now defaults new deploys to permanent, so skipping it costs
                nothing but auto-expiry. */}
            <div>
              {/* The explainer is its own block rather than trailing the bold
                  heading inline. Two catalog values in one inline run is a
                  render-time fragment: a translator sees two stubs and the
                  pseudolocale shows them colliding. On its own line it reads as
                  the step's note, which is what it is. */}
              <b>{i18nT('pages.artifactDeployPage.4_optional_install_auto_cleanup')}</b>
              <div>{i18nT('pages.artifactDeployPage.auto_cleanup_explainer')}</div>
              <div style={{ marginTop: 6 }}>
                {/* The script path arrives already shlex-quoted from the gateway; the
                    profile and region are quoted here the same way, so a value with a
                    space or `;` stays one argument when the line is pasted. */}
                <CmdRow text={`${cleanupScriptPath} --profile ${defaultProfile ? shlexQuote(defaultProfile) : '<profile>'} --region ${shlexQuote(npRegion.trim() || 'us-west-2')}`} />
              </div>
            </div>
            <span style={{ color: 'var(--accent)', fontSize: 12, cursor: 'default' }}>
              {i18nT('pages.artifactDeployPage.full_setup_guide_profile_aws_cli_v2_troubleshoot')}
            </span>
          </div>
        )}
      </Card>

      {/* Security model (collapsible) — the public-by-link warning stays visible even when collapsed */}
      <Card>
        <Clickable style={{ display: 'flex', alignItems: 'center', gap: 6, cursor: 'pointer', marginBottom: 8 }}
             aria-expanded={showSecurity}
             onClick={() => setShowSecurity((v) => !v)}>
          {showSecurity ? <ChevronDown size={15} aria-hidden="true" /> : <ChevronRight size={15} aria-hidden="true" />}
          <CardTitle className="!mb-0"><Lock size={15} aria-hidden="true" /> {i18nT('pages.artifactDeployPage.how_this_is_secured')}</CardTitle>
        </Clickable>
        <div style={{ display: 'flex', alignItems: 'flex-start', gap: 8, padding: '8px 10px', borderRadius: 6, border: '1px solid color-mix(in srgb, var(--warn) 30%, transparent)', background: 'var(--warn-subtle)', color: 'var(--warn-text)', fontSize: 12.5, lineHeight: 1.5, marginBottom: showSecurity ? 12 : 0 }}>
          <AlertTriangle className="lucide-inline" style={{ flexShrink: 0, marginTop: 2 }} />
          <span style={{ fontWeight: 600 }}>{i18nT('pages.artifactDeployPage.public_by_link_warning')}</span>
        </div>
        {showSecurity && (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 10, fontSize: 12.5, lineHeight: 1.55 }}>
            <div>
              <b>{i18nT('pages.artifactDeployPage.your_credentials_never_touch_kirocrew')}</b>{' '}
              <Trans
                i18nKey="pages.artifactDeployPage.only_profile_name_is_stored"
                components={{ b: <b />, aws: <code>{i18nT('pages.artifactDeployPage.aws')}</code>, profile: <code>{i18nT('pages.artifactDeployPage.profile')}</code> }}
              />
            </div>
            <div>
              <b>{i18nT('pages.artifactDeployPage.the_origin_bucket_is_private')}</b>{' '}
              <Trans
                i18nKey="pages.artifactDeployPage.bucket_created_private"
                components={{ b: <b />, ownership: <code>{i18nT('pages.artifactDeployPage.bucketownerenforced')}</code>, arn: <code>{i18nT('pages.artifactDeployPage.aws_sourcearn')}</code> }}
              />
            </div>
            {/* The exposure claim itself lives in the always-visible banner above;
                this line carries only the facts that banner does not state. */}
            <div>{i18nT('pages.artifactDeployPage.random_domain_note')}</div>
            <div>
              <b>{i18nT('pages.artifactDeployPage.pre_publish_scan_sensitive_path_guard')}</b>{' '}
              <Trans
                i18nKey="pages.artifactDeployPage.content_scanned_before_upload"
                components={{ aws: <code>{i18nT('pages.artifactDeployPage.aws_2')}</code>, ssh: <code>{i18nT('pages.artifactDeployPage.ssh')}</code> }}
              />
            </div>
            <div>
              <Trans i18nKey="pages.artifactDeployPage.confirm_gate_audit_detail" components={{ b: <b /> }} />
            </div>
            <span style={{ color: 'var(--accent)', fontSize: 12, cursor: 'default' }}>
              {i18nT('pages.artifactDeployPage.full_setup_security_docs')}
            </span>
          </div>
        )}
      </Card>

      {/* Profiles section — CardTitle + InfoTip pattern */}
      <Card>
        <div className="flex justify-between items-center">
          <CardTitle>
            {i18nT('pages.artifactDeployPage.aws_profiles_count', { count: profiles.length })} <InfoTip text={i18nT('pages.artifactDeployPage.aws_profiles_tip')} />
          </CardTitle>
          <span style={{ display: 'flex', gap: 6, alignItems: 'center' }}>
            <Btn disabled={profilesHeld} aria-expanded={showNewProfile} onClick={() => setShowNewProfile((v) => !v)}><Plus size={12} /> {i18nT('pages.artifactDeployPage.new_profile')}</Btn>
            <SimpleSelect
              options={['static', 'fullstack']}
              value={policyTier}
              onChange={(v) => setPolicyTier(v as 'static' | 'fullstack')}
              aria-label={i18nT('pages.artifactDeployPage.policy_tier')}
              style={{ minWidth: 120 }}
            />
            <Btn onClick={loadPolicy}>{i18nT('pages.artifactDeployPage.get_iam_policy')}</Btn>
          </span>
        </div>
        {profiles.length === 0 && (
          <div style={{ fontSize: 13, color: 'var(--muted)', marginBottom: 8 }}>
            {i18nT('pages.artifactDeployPage.no_profiles_yet_register_one_below_every_deploy')}
          </div>
        )}
        {/* Profiles table — table-striped pattern */}
        {profiles.length > 0 && (
          <table className="w-full border-collapse table-striped">
            <thead>
              <tr>
                {/* The first column is the default-profile star and carries no label. */}
                {['',
                  i18nT('pages.artifactDeployPage.col_name'),
                  i18nT('pages.artifactDeployPage.col_account'),
                  i18nT('pages.artifactDeployPage.col_region'),
                  i18nT('pages.artifactDeployPage.col_status'),
                  i18nT('pages.artifactDeployPage.col_actions'),
                ].map((h, i) => (
                  <th key={i} className="text-left text-muted text-[12px] uppercase tracking-[.04em] px-2.5 py-2 border-b border-border font-medium">{h}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {profiles.map((p) => (
                <tr key={p.name} className="hover:bg-bg-hover transition-colors">
                  <td className="px-2.5 py-2 border-b border-border">
                    <Btn
                      disabled={profilesHeld}
                      title={p.name === defaultProfile ? i18nT('pages.artifactDeployPage.default_profile') : i18nT('pages.artifactDeployPage.make_default')}
                      aria-label={p.name === defaultProfile
                        ? i18nT('pages.artifactDeployPage.is_the_default_profile', { name: p.name })
                        : i18nT('pages.artifactDeployPage.make_the_default_profile', { name: p.name })}
                      onClick={() => p.name !== defaultProfile && setDefaultProfile.mutate(p.name)}
                      style={{ background: 'transparent', border: 'none', padding: 0, display: 'inline-flex' }}
                      className="!px-0 !py-0 !border-0">
                      <Star size={14} fill={p.name === defaultProfile ? 'var(--accent)' : 'none'} stroke={p.name === defaultProfile ? 'var(--accent)' : 'var(--muted)'} />
                    </Btn>
                  </td>
                  <td className="px-2.5 py-2 border-b border-border text-sm font-mono font-semibold">{p.name}</td>
                  <td className="px-2.5 py-2 border-b border-border text-sm text-muted">{p.account ? i18nT('pages.artifactDeployPage.account_short', { account: p.account }) : '—'}</td>
                  <td className="px-2.5 py-2 border-b border-border text-sm text-muted">{p.region}</td>
                  <td className="px-2.5 py-2 border-b border-border text-sm">
                    {p.verified_at
                      ? <span style={{ color: 'var(--ok)', fontSize: 11, display: 'inline-flex', alignItems: 'center', gap: 3 }}><CheckCircle size={11} /> {i18nT('pages.artifactDeployPage.verified')}</span>
                      : <span style={{ color: 'var(--muted)', fontSize: 11 }}>{i18nT('pages.artifactDeployPage.unverified')}</span>}
                  </td>
                  <td className="px-2.5 py-2 border-b border-border text-sm">
                    <span style={{ display: 'flex', gap: 6 }}>
                      {/* Locked while this row's own check runs; another row stays free to check.
                          `aria-disabled` plus the guard, NOT `disabled`, which leaves the tab
                          order and drops a keyboard user's focus while the check runs. */}
                      <Btn
                        aria-disabled={verifying.has(p.name) || undefined}
                        className="aria-disabled:opacity-30 aria-disabled:cursor-default"
                        onClick={() => { if (!verifying.has(p.name)) verify.mutate(p.name) }}
                      ><ShieldCheck size={11} /> {i18nT('pages.artifactDeployPage.verify')}</Btn>
                      <Btn disabled={profilesHeld} aria-label={i18nT('pages.artifactDeployPage.remove_from_registry', { name: p.name })}
                        onClick={async () => {
                          if (await confirm({
                            title: i18nT('pages.artifactDeployPage.remove_profile_title'),
                            body: i18nT('pages.artifactDeployPage.remove_profile_confirm', { name: p.name }),
                            confirmLabel: i18nT('pages.artifactDeployPage.remove_profile_button'),
                          })) removeProfile.mutate(p.name)
                        }}>
                        <Trash2 size={11} /> {i18nT('pages.artifactDeployPage.remove')}
                      </Btn>
                    </span>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
        {availableProfiles.length > 0 && (
          <div style={{ marginTop: 10, fontSize: 12, color: 'var(--muted)', display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
            <span>{i18nT('pages.artifactDeployPage.found_in_your_aws_config')}</span>
            {availableProfiles.slice(0, 8).map((n) => (
              <Btn key={n} disabled={profilesHeld} onClick={() => addProfile.mutate({ name: n, region: 'us-west-2' })}>
                <Plus size={10} /> {n}
              </Btn>
            ))}
            {availableProfiles.length > 8 && <span>{i18nT('pages.artifactDeployPage.more_count', { count: availableProfiles.length - 8, n: fmtNumber(availableProfiles.length - 8) })}</span>}
          </div>
        )}
        {showNewProfile && (
          <div style={{ marginTop: 12, padding: 12, background: 'var(--bg)', border: '1px solid var(--border)', borderRadius: 6 }}>
            <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', marginBottom: 8 }}>
              <span style={{ flex: 1, minWidth: 160 }}>
                <label style={label} htmlFor="np-name">{i18nT('pages.artifactDeployPage.profile_name_2')}</label>
                <Input id="np-name" style={{width: '100%' }} placeholder={i18nT('pages.artifactDeployPage.e_g_my_sandbox')} value={npName} onChange={(e) => setNpName(e.target.value)} />
              </span>
              <span style={{ minWidth: 140 }}>
                <label style={label} htmlFor="np-region">{i18nT('pages.artifactDeployPage.region')}</label>
                <Input id="np-region" style={{width: '100%' }} placeholder={i18nT('pages.artifactDeployPage.us_west_2')} value={npRegion} onChange={(e) => setNpRegion(e.target.value)} />
              </span>
            </div>
            <div style={{ fontSize: 12, display: 'inline-flex', alignItems: 'center', gap: 6, marginBottom: 8 }}>
              <Toggle checked={npCreate} onChange={setNpCreate} label={i18nT('pages.artifactDeployPage.also_create_in_aws_config')} />
              <span style={{ color: 'var(--muted)', fontSize: 11 }}><Trans i18nKey="pages.artifactDeployPage.writes_only_region_via_command" components={{ cmd: <code>{i18nT('pages.artifactDeployPage.aws_configure_set')}</code> }} /></span>
            </div>
            {npCreate && (
              <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', marginBottom: 8 }}>
                <span style={{ minWidth: 160 }}>
                  <label style={label} htmlFor="np-account">{i18nT('pages.artifactDeployPage.account_12_digits_optional_iam_identity_style')}</label>
                  <Input id="np-account" style={{width: '100%' }} placeholder="123456789012" value={npAccount} onChange={(e) => setNpAccount(e.target.value)} />
                </span>
                <span style={{ minWidth: 140 }}>
                  <label style={label} htmlFor="np-role">{i18nT('pages.artifactDeployPage.role_optional')}</label>
                  <Input id="np-role" style={{width: '100%' }} placeholder={i18nT('pages.artifactDeployPage.admin')} value={npRole} onChange={(e) => setNpRole(e.target.value)} />
                </span>
              </div>
            )}
            <Btn primary disabled={!npName.trim()}
              onClick={() => addProfile.mutate({ name: npName.trim(), region: npRegion.trim() || 'us-west-2', create: npCreate, account: npAccount.trim(), role: npRole.trim() })}>
              {npCreate ? i18nT('pages.artifactDeployPage.create_register') : i18nT('pages.artifactDeployPage.register')}
            </Btn>
          </div>
        )}
        {reach && (
          <div style={{ marginTop: 10, fontSize: 12 }}>
            {reach.reachable
              ? <span style={{ display: 'inline-flex', alignItems: 'center', gap: 4, color: 'var(--ok)' }}>
                  <CheckCircle size={12} /> {reach.account
                    ? i18nT('pages.artifactDeployPage.profile_reachable_account', { profile: reach.profile, account: reach.account })
                    : i18nT('pages.artifactDeployPage.profile_reachable', { profile: reach.profile })}
                </span>
              : <>
                  {/* No hand-off while the new-profile form (npName/npAccount/npRole)
                      is open — it is unsaved and the hand-off unmounts this page.
                      With the form closed the verified profile is already
                      registered, so nothing is lost. */}
                  <ErrorNotice variant="inline" message={reach.detail || reach.error || i18nT('pages.artifactDeployPage.not_reachable')} askAgent={!showNewProfile} />
                </>}
            <div style={{ color: 'var(--muted)', fontSize: 11 }}>{reach.note}</div>
          </div>
        )}
        {policy && (
          <div style={{ marginTop: 10 }}>
            <div style={{ fontSize: 11, color: 'var(--muted)', marginBottom: 4 }}>
              {i18nT('pages.artifactDeployPage.apply_this_policy_yourself_kirocrew_never_edits')}
              {policyTier === 'fullstack' && <span style={{ color: 'var(--accent)' }}> {i18nT('pages.artifactDeployPage.fullstack_tier_includes_lambda_api_gateway_dynam')}</span>}
            </div>
            {/* eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex -- the tab stop IS the fix: a capped scroller that holds nothing focusable cannot be reached by keyboard otherwise */}
            <pre tabIndex={0} style={{ background: 'var(--bg)', border: '1px solid var(--border)', borderRadius: 6, padding: 10, fontSize: 11, maxHeight: 240, overflow: 'auto' }}>{policy}</pre>
            <CopyBtn text={policy} size={12}>{i18nT('pages.artifactDeployPage.copy_policy')}</CopyBtn>
            {boundaryPolicy && (
              <div style={{ marginTop: 10 }}>
                <div style={{ fontSize: 11, color: 'var(--warn-text)', marginBottom: 4 }}>
                  {boundaryNote || i18nT('pages.artifactDeployPage.fullstack_also_requires_the_permissions_boundary')}
                </div>
                {/* eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex -- the tab stop IS the fix: a capped scroller that holds nothing focusable cannot be reached by keyboard otherwise */}
                <pre tabIndex={0} style={{ background: 'var(--bg)', border: '1px solid var(--border)', borderRadius: 6, padding: 10, fontSize: 11, maxHeight: 200, overflow: 'auto' }}>{boundaryPolicy}</pre>
                <CopyBtn text={boundaryPolicy} size={12}>{i18nT('pages.artifactDeployPage.copy_boundary_policy')}</CopyBtn>
              </div>
            )}
          </div>
        )}
        <div style={{ marginTop: 12, fontSize: 12, color: 'var(--muted)', display: 'flex', alignItems: 'center', gap: 6 }}>
          <Globe size={13} stroke={'var(--accent)'} />
          {i18nT('pages.artifactDeployPage.to_publish_open_an_artifact_and_choose')} <b style={{ color: 'var(--text)' }}>{i18nT('pages.artifactDeployPage.publish_publish_to_public_web_your_aws')}</b>.
        </div>
      </Card>

      {/* Pending confirmations — deploy previews awaiting human confirm.
          No hand-off while the new-profile form (npName/npAccount/npRole) is
          open on this page; otherwise the pending entries are server-persisted
          and nothing is lost. */}
      <PendingConfirmations qc={qc} askAgent={!showNewProfile} />

      {/* Ready to deploy — CardTitle + InfoTip */}
      {draftWebapps.length > 0 && (
        <Card>
          <CardTitle>
            {i18nT('pages.artifactDeployPage.ready_to_deploy_count', { count: draftWebapps.length })} <InfoTip text={i18nT('pages.artifactDeployPage.ready_to_deploy_tip')} />
          </CardTitle>
          {/* Six columns with fixed-width controls overflow a 320px viewport, so
              this table scrolls sideways rather than widening the whole page. */}
          <div className="overflow-x-auto">
          <table className="w-full border-collapse table-striped">
            <thead>
              <tr>
                {READY_COLUMN_KEY.map((k, i) => (
                  <th key={k ?? `col-${i}`} className="text-left text-muted text-[12px] uppercase tracking-[.04em] px-2.5 py-2 border-b border-border font-medium">{k ? i18nT(k) : ''}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {draftWebapps.map((a) => (
                <DraftRow
                  key={a.slug}
                  artifact={a}
                  cost={webappCost(a)}
                  profiles={profiles.map((p) => p.name)}
                  defaultProfile={defaultProfile}
                  chosenProfile={draftProfiles[a.slug] || defaultProfile || ''}
                  onProfileChange={(v) => setDraftProfiles((m) => ({ ...m, [a.slug]: v }))}
                  onAgentDeploy={() => launchDeployChat(a.slug)}
                />
              ))}
            </tbody>
          </table>
          </div>
          <div style={{ paddingTop: 10, fontSize: 11, color: 'var(--muted)' }}>
            {i18nT('pages.artifactDeployPage.deploy_publishes_directly_from_this_page')}
          </div>
        </Card>
      )}

      </>)}

      {/* Deployments — CardTitle + InfoTip + table-striped */}
      <Card>
        <div className="flex justify-between items-center">
          <CardTitle>
            {i18nT('pages.artifactDeployPage.deployments_count', { count: sites.length + deployedWebapps.length })} <InfoTip text={i18nT('pages.artifactDeployPage.deployments_tip')} />
          </CardTitle>
          <Btn onClick={() => { qc.invalidateQueries({ queryKey: ['deploy-web', 'sites'] }); qc.invalidateQueries({ queryKey: ['deploy-web', 'webapps'] }) }}><RefreshCw size={12} /> {i18nT('pages.artifactDeployPage.refresh')}</Btn>
        </div>
        {/* Read failures sit beside the Refresh button above, which is their
            retry. No hand-off while the new-profile form (npName/npAccount/
            npRole) is open — it is unsaved and the hand-off unmounts this
            page; otherwise the listing holds no draft. */}
        {(sitesQ.isError || listError || webappQ.isError || profileErrors.length > 0) && (
          <div className="flex flex-col gap-2 mb-3">
            <ErrorNotice message={sitesQ.isError ? (errMessage(sitesQ.error) || i18nT('components.errorBoundary.something_went_wrong')) : (listError || null)} askAgent={!showNewProfile} />
            <ErrorNotice message={webappQ.isError ? (errMessage(webappQ.error) || i18nT('components.errorBoundary.something_went_wrong')) : null} askAgent={!showNewProfile} />
            <ErrorNotice
              title={profileErrors.length > 0 ? i18nT('pages.artifactDeployPage.profile_errors_title') : undefined}
              message={profileErrors.length > 0 ? profileErrors.join('\n') : null}
              askAgent={!showNewProfile}
            />
          </div>
        )}
        {sites.length + deployedWebapps.length === 0 && !listError && (
          <div style={{ fontSize: 13, color: 'var(--muted)' }}>
            {i18nT('pages.artifactDeployPage.no_deployments_yet_publish_an_artifact_from_its')} <b style={{ color: 'var(--text)' }}>{i18nT('pages.artifactDeployPage.deploy')}</b>.
            {/* An empty list is not proof there is nothing deployed: this table is
                a live read of AWS resource tags, and tagging is eventually
                consistent, so a site that exists is invisible here for a minute
                or two. Saying so stops a fresh deploy reading as a failure. */}
            <div style={{ marginTop: 6, fontSize: 12 }}>
              {i18nT('pages.artifactDeployPage.deployments_read_live_from_tags')}
            </div>
          </div>
        )}
        {(sites.length + deployedWebapps.length > 0) && (
          <table className="w-full border-collapse table-striped">
            <thead>
              <tr>
                {[
                  i18nT('pages.artifactDeployPage.col_name'),
                  i18nT('pages.artifactDeployPage.col_type'),
                  i18nT('pages.artifactDeployPage.col_status'),
                  i18nT('pages.artifactDeployPage.col_profile'),
                  i18nT('pages.artifactDeployPage.col_url'),
                  i18nT('pages.artifactDeployPage.col_cost'),
                  i18nT('pages.artifactDeployPage.col_actions'),
                ].map((h, i) => (
                  <th key={i} className="text-left text-muted text-[12px] uppercase tracking-[.04em] px-2.5 py-2 border-b border-border font-medium">{h}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {/* Static site rows */}
              {sites.map((s) => (
                <tr key={`static-${s.site_id}`} className="hover:bg-bg-hover transition-colors">
                  <td className="px-2.5 py-2 border-b border-border text-sm font-semibold">{s.site_id}</td>
                  <td className="px-2.5 py-2 border-b border-border text-sm"><span style={{ border: '1px solid var(--border)', color: 'var(--muted)', padding: '1px 6px', borderRadius: 9999, fontSize: 10, fontWeight: 500 }}>{i18nT('pages.artifactDeployPage.static')}</span></td>
                  <td className="px-2.5 py-2 border-b border-border text-sm"><Badge variant={s.status === 'deployed' || s.status === 'live' ? 'ok' : s.status === 'error' ? 'err' : 'warn'}>{s.status || i18nT('pages.artifactDeployPage.unknown')}</Badge></td>
                  <td className="px-2.5 py-2 border-b border-border text-sm">{s.profile ? <span style={chip}>{s.profile}</span> : <span style={{ color: 'var(--muted)' }}>—</span>}</td>
                  <td className="px-2.5 py-2 border-b border-border text-sm" style={{ maxWidth: 200, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{s.url ? (safeHttpUrl(s.url) ? <a href={safeHttpUrl(s.url)!} target="_blank" rel="noreferrer" style={{ color: 'var(--accent)' }}>{s.url}</a> : <span style={{ color: 'var(--muted)' }}>{s.url}</span>) : '—'}</td>
                  <td className="px-2.5 py-2 border-b border-border text-sm text-muted">{i18nT('pages.artifactDeployPage.0_00_mo')}</td>
                  {/* eslint-disable-next-line jsx-a11y/control-has-associated-label -- a cell of a plain data <table> has role `cell`, which is named by its contents and needs no name of its own (the rule reads every `td` as a grid's `gridcell` widget). Both controls inside carry their own visible text; the flex wrapper only pushes that text past the rule's 2-level scan. */}
                  <td className="px-2.5 py-2 border-b border-border text-sm">
                    <span style={{ display: 'flex', gap: 5 }}>
                      <Btn onClick={() => recall(s)}><Undo2 size={11} /> {i18nT('pages.artifactDeployPage.recall')}</Btn>
                      <Btn danger onClick={() => destroy(s)}><Trash2 size={11} /> {i18nT('pages.artifactDeployPage.destroy')}</Btn>
                    </span>
                  </td>
                </tr>
              ))}
              {/* Webapp rows */}
              {deployedWebapps.map((a) => {
                const m = a.webapp_metadata!
                const url = m.deploy_target?.public_url || ''
                const cost = webappCost(a)
                return (
                  <tr key={`webapp-${a.slug}`} className="hover:bg-bg-hover transition-colors">
                    <td className="px-2.5 py-2 border-b border-border text-sm font-semibold">{a.slug}</td>
                    <td className="px-2.5 py-2 border-b border-border text-sm"><span style={{ background: 'var(--accent-subtle)', color: 'var(--accent)', padding: '1px 6px', borderRadius: 9999, fontSize: 10, fontWeight: 500 }}>{i18nT('pages.artifactDeployPage.webapp_kind_badge')}</span></td>
                    <td className="px-2.5 py-2 border-b border-border text-sm"><Badge variant={m.lifecycle?.status === 'deployed' || m.lifecycle?.status === 'live' ? 'ok' : m.lifecycle?.status === 'error' ? 'err' : 'warn'}>{m.lifecycle?.status || i18nT('pages.artifactDeployPage.unknown')}</Badge></td>
                    <td className="px-2.5 py-2 border-b border-border text-sm">{m.deploy_target?.profile ? <span style={chip}>{m.deploy_target.profile}</span> : <span style={{ color: 'var(--muted)' }}>—</span>}</td>
                    <td className="px-2.5 py-2 border-b border-border text-sm" style={{ maxWidth: 200, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{url ? (safeHttpUrl(url) ? <a href={safeHttpUrl(url)!} target="_blank" rel="noreferrer" style={{ color: 'var(--accent)' }}>{url}</a> : <span style={{ color: 'var(--muted)' }}>{url}</span>) : '—'}</td>
                    <td className="px-2.5 py-2 border-b border-border text-sm text-muted">{cost > 0 ? `≤$${cost.toFixed(4)}` : '~$0.00'}</td>
                    <td className="px-2.5 py-2 border-b border-border text-sm">
                      <Link to={`/artifacts/${encodeURIComponent(a.slug)}`} style={linkBtn}>
                        <ExternalLink size={11} /> {i18nT('pages.artifactDeployPage.details')}
                      </Link>
                    </td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        )}
        {/* Account-level total */}
        {(sites.length + deployedWebapps.length > 0) && (
          <div style={{ display: 'flex', alignItems: 'center', gap: 8, paddingTop: 12, fontSize: 12.5, fontWeight: 600 }}>
            <span>
              <Trans
                i18nKey="pages.artifactDeployPage.estimated_total_line"
                values={{
                  sites: i18nT('pages.artifactDeployPage.static_site', { count: sites.length }),
                  webapps: i18nT('pages.artifactDeployPage.webapp', { count: deployedWebapps.length }),
                }}
                components={{ cost: <span style={{ color: 'var(--accent)' }}>~${totalWebappUsd.toFixed(4)}</span> }}
              />
            </span>
            <span style={{ color: 'var(--muted)', fontWeight: 400, fontSize: 11 }}>
              {i18nT('pages.artifactDeployPage.worst_case_tiers_over_each_ttl_window_estimate_n')}
            </span>
          </div>
        )}
      </Card>
      </div>
      {confirmDialog}
    </>
  )
}

// ── Ready-to-deploy row ─────────────────────────────────────────────────
//
// One row, one deploy state machine — which is why it is a component rather than
// inline JSX in a `.map()`: `useDirectDeploy` is a hook and cannot be called in a
// loop body.
//
// The primary button DEPLOYS, from here, behind the public-by-link
// acknowledgment. It only becomes the agent hand-off once the backend has said
// this app has no built static root to publish, and then it says so.
function DraftRow({
  artifact,
  cost,
  profiles,
  defaultProfile,
  chosenProfile,
  onProfileChange,
  onAgentDeploy,
}: {
  artifact: Artifact
  cost: number
  profiles: string[]
  defaultProfile: string
  chosenProfile: string
  onProfileChange: (v: string) => void
  onAgentDeploy: () => void
}) {
  const flow = useDirectDeploy(artifact.slug)
  const { phase, ttlHours, setTtlHours, start, busy, needsAgent } = flow
  const ttlLabel = (h: number) =>
    h === 0
      ? i18nT('components.directDeploy.ttl_permanent')
      : i18nT('components.directDeploy.ttl_expires_in_hours', { hours: h })

  return (
    <>
    <tr className="hover:bg-bg-hover transition-colors align-top">
      <td className="px-2.5 py-2 border-b border-border text-sm font-semibold">
        <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6 }}>
          <Rocket size={13} stroke={'var(--accent)'} /> {artifact.slug}
        </span>
      </td>
      {/* The row's own status, not the artifact record's: the server back-fill
          lands on a later refetch, so reading the record here shows "not
          deployed" beside this row's own "Deployed!" and leaves a reader with two
          contradictory answers. */}
      <td className="px-2.5 py-2 border-b border-border text-sm">
        {phase.kind === 'done' ? (
          <Badge variant="ok">{i18nT('components.directDeploy.deployed')}</Badge>
        ) : (
          <Badge variant="warn">{i18nT('pages.artifactDeployPage.not_deployed')}</Badge>
        )}
      </td>
      <td className="px-2.5 py-2 border-b border-border text-sm text-muted">
        {cost > 0 ? `≤ $${cost.toFixed(4)}` : '~$0.00'}
      </td>
      <td className="px-2.5 py-2 border-b border-border text-sm">
        {profiles.length > 0 && (
          <SimpleSelect
            options={profiles}
            value={chosenProfile}
            onChange={onProfileChange}
            clearLabel={defaultProfile ? `${defaultProfile} (default)` : i18nT('pages.artifactDeployPage.default')}
            aria-label={i18nT('pages.artifactDeployPage.deploy_profile_for_slug', { slug: artifact.slug })}
            style={{ minWidth: 100 }}
          />
        )}
      </td>
      {/* Permanent leads deliberately: it is the only choice that needs no
          auto-cleanup infrastructure, so it is the one that cannot fail on a
          fresh account. Defaulting to 72 is what put every first deploy into the
          reaper precondition. */}
      <td className="px-2.5 py-2 border-b border-border text-sm">
        <SimpleSelect
          options={TTL_CHOICES.map(String)}
          optionLabels={TTL_CHOICES.map(ttlLabel)}
          value={String(ttlHours)}
          onChange={(v) => setTtlHours(Number(v))}
          aria-label={i18nT('components.publishHub.ttl_time_to_live')}
          style={{ minWidth: 130 }}
        />
      </td>
      <td className="px-2.5 py-2 border-b border-border text-sm">
        <span style={{ display: 'flex', gap: 6, justifyContent: 'flex-end' }}>
          {needsAgent ? (
            <Btn onClick={onAgentDeploy} aria-label={i18nT('components.directDeploy.deploy_via_agent')}>
              <Rocket size={11} /> {i18nT('components.directDeploy.deploy_via_agent')}
            </Btn>
          ) : (
            <Btn
              primary
              /* A finished deploy and a standing scan block are both states
                 where pressing Deploy again does nothing useful: the first is
                 already published, the second refuses until the findings are
                 dealt with. Leaving the primary bright there is what made a
                 reader ask what a second press would do. */
              disabled={busy || phase.kind === 'done' || phase.kind === 'scan-blocked'}
              onClick={() => void start(chosenProfile)}
              aria-label={i18nT('pages.artifactDeployPage.deploy_artifact', { name: artifact.slug })}
            >
              <Rocket size={11} />{' '}
              {phase.kind === 'checking'
                ? i18nT('components.publishHub.checking')
                : phase.kind === 'deploying'
                  ? i18nT('components.webAppArtifactCard.deploying')
                  : i18nT('pages.artifactDeployPage.deploy')}
            </Btn>
          )}
          <Link to={`/artifacts/${encodeURIComponent(artifact.slug)}`} style={linkBtn}>
            <ExternalLink size={11} /> {i18nT('pages.artifactDeployPage.details')}
          </Link>
        </span>
      </td>
    </tr>
    {/* A refusal banner is as wide as a sentence and the actions cell is the
        table's narrowest column, so the flow spans its own full-width row.
        Inside that cell it reaches past the viewport's right edge, which cuts
        off the Details text and the buttons beside it. */}
    {phase.kind !== 'idle' && (
      <tr className="align-top">
        <td className="px-2.5 pb-2 border-b border-border text-sm" colSpan={6}>
          <DirectDeployFlow slug={artifact.slug} flow={flow} profile={chosenProfile} />
        </td>
      </tr>
    )}
    </>
  )
}

// ── Pending confirmations component ─────────────────────────────────────

interface PendingEntry {
  id: string
  site_id: string
  artifact_slug: string
  local_dir: string
  profile: string
  region: string
  ttl_hours: number
  scan_summary: string
  override_scan_required?: boolean
  created_at_epoch: number
  expires_at_epoch: number
}

// `askAgent` is decided by the page: the new-profile form lives on the same
// page, and a hand-off from this card unmounts it along with everything else.
function PendingConfirmations({ qc, askAgent }: { qc: ReturnType<typeof useQueryClient>; askAgent: boolean }) {
  const pendingQ = useQuery<{ pending: PendingEntry[] }>({
    queryKey: ['deploy-web', 'pending'],
    queryFn: async () => {
      const r = await fetch(BASE + '/pending', { headers: { 'X-Session-Key': 'dashboard:ui' } })
      if (!r.ok) throw await toApiError(r)
      return (await r.json()) as { pending: PendingEntry[] }
    },
    refetchInterval: 10000,
  })
  const pending = pendingQ.data?.pending || []
  // Age and time left are read against the moment the list was fetched: every
  // poll moves dataUpdatedAt, so both re-render even when the entries are unchanged.
  const listedAtMs = pendingQ.dataUpdatedAt
  // The pending entry awaiting the blocking public-exposure acknowledgment.
  // Confirming a pending entry deploys immediately, so it goes through the same
  // gate as a Publish-panel confirm rather than firing straight from the row.
  const [ackEntry, setAckEntry] = useState<PendingEntry | null>(null)

  const confirmMut = useMutation({
    mutationFn: async ({ id, overrideScan }: { id: string; overrideScan?: boolean }) => {
      // Entries flagged override_scan_required are blocked by
      // overridable (non-credential) findings — the human's explicit
      // "Deploy anyway" sends override_scan so the backend clears them.
      const res = await apiTransport.request(BASE + `/pending/${id}/confirm`, { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Session-Key': 'dashboard:ui' }, body: JSON.stringify(overrideScan ? { override_scan: true } : {}) })
      if (!res.ok) {
        // Carry the two technical fields alongside the message so the banner can
        // stay the plain sentence and the stack names go behind Details. A
        // confirm here is exactly where the reaper precondition lands.
        const err = (await pendingActionError(res, 'pages.artifactDeployPage.pending_deploy_failed_status')) as ApiError & {
          details?: string; remediation?: string; code?: string
        }
        const data = jsonBodyFields(err.body)
        err.details = typeof data.details === 'string' ? data.details : undefined
        err.remediation = typeof data.remediation === 'string' ? data.remediation : undefined
        err.code = typeof data.code === 'string' ? data.code : undefined
        throw err
      }
      return res.json()
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ['deploy-web', 'pending'] })
      qc.invalidateQueries({ queryKey: ['deploy-web', 'sites'] })
    },
    // A failed confirm has already CLAIMED the entry (atomically, to stop a
    // double deploy) and the handler re-adds it. Without this refetch the list
    // keeps showing the claimed-and-gone state, so the row vanishes and the user
    // is left with no entry to retry and no sign anything happened. Refetching
    // brings the re-added row back beside the error.
    onError: () => {
      qc.invalidateQueries({ queryKey: ['deploy-web', 'pending'] })
      qc.invalidateQueries({ queryKey: ['deploy-web', 'sites'] })
    },
  })

  const dismissMut = useMutation({
    mutationFn: async (id: string) => {
      const res = await apiTransport.request(BASE + `/pending/${id}/dismiss`, { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Session-Key': 'dashboard:ui' } })
      if (!res.ok) throw await pendingActionError(res, 'pages.artifactDeployPage.dismiss_failed_status')
      return res.json()
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ['deploy-web', 'pending'] })
    },
  })

  // A row that expires on the next poll empties the list; the card stays while it
  // still shows that row's failed confirm/dismiss or its open acknowledgment.
  // Starting either action clears the other's settled error, so a stale one
  // cannot; a running one is left alone, since reset() would detach it.
  if (!pending.length && !pendingQ.isError && !confirmMut.isError && !dismissMut.isError && !ackEntry) return null

  return (
    <Card>
      <CardTitle>
        <Rocket size={15} /> {i18nT('pages.artifactDeployPage.pending_confirmations_count', { count: pending.length })}
      </CardTitle>
      {pendingQ.isError && (
        <div className="flex items-start gap-2 mb-3">
          <ErrorNotice message={(errMessage(pendingQ.error) || i18nT('components.errorBoundary.something_went_wrong'))} askAgent={askAgent} className="flex-1" />
          <Btn onClick={() => pendingQ.refetch()}><RefreshCw size={12} /> {i18nT('pages.artifactDeployPage.retry')}</Btn>
        </div>
      )}
      <div style={{ display: 'flex', flexDirection: 'column', gap: 10, fontSize: 13 }}>
        {pending.map((e) => {
          // created_at_epoch is stamped by the gateway's clock; one running ahead
          // of the browser's would otherwise render a negative age.
          const age = Math.max(0, Math.round((listedAtMs / 1000 - e.created_at_epoch) / 60))
          const source = e.artifact_slug || e.local_dir || i18nT('pages.artifactDeployPage.unknown_2')
          return (
            <div key={e.id} style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
              <div style={{ display: 'flex', alignItems: 'center', gap: 10, padding: '8px 10px', borderRadius: 6, border: '1px solid var(--border)', background: 'var(--bg)' }}>
                <div style={{ flex: 1 }}>
                  <div style={{ fontWeight: 500 }}>{e.site_id}</div>
                  <div style={{ color: 'var(--muted)', fontSize: 11 }}>
                    {i18nT('pages.artifactDeployPage.pending_site_line', {
                      source,
                      profile: e.profile || i18nT('pages.artifactDeployPage.default'),
                      ttl: e.ttl_hours,
                      scan: e.scan_summary,
                      age,
                    })}
                  </div>
                  {/* Clamped like the age above: a gateway clock behind the
                      browser's must read "now", never a deadline "ago". */}
                  <div style={{ color: 'var(--muted)', fontSize: 11 }}>
                    {i18nT('pages.artifactDeployPage.pending_expires_unless_confirmed', {
                      when: fmtRelative(Math.max(e.expires_at_epoch * 1000, listedAtMs), { now: listedAtMs, style: 'long' }),
                    })}
                  </div>
                  {/* Confirming commits a public publish — the warning sits inside
                      each entry so it stays beside its own confirm button even
                      when many entries make the list scroll. */}
                  <div style={{ display: 'flex', alignItems: 'flex-start', gap: 5, color: 'var(--warn-text)', fontSize: 11, marginTop: 2 }}>
                    <AlertTriangle size={12} style={{ flexShrink: 0, marginTop: 1 }} />
                    <span>{i18nT('components.publishHub.public_exposure_warning')}</span>
                  </div>
                  {e.override_scan_required && (
                    <div style={{ color: 'var(--warn-text)', fontSize: 11, marginTop: 2 }}>
                      {i18nT('pages.artifactDeployPage.blocked_by_non_credential_scan_findings_review_a')}
                    </div>
                  )}
                </div>
                <Btn danger onClick={() => setAckEntry(e)} disabled={confirmMut.isPending}>
                  {e.override_scan_required ? i18nT('pages.artifactDeployPage.deploy_anyway') : i18nT('pages.artifactDeployPage.confirm_deploy')}
                </Btn>
                <Btn onClick={() => { if (confirmMut.isError) confirmMut.reset(); dismissMut.mutate(e.id) }} disabled={dismissMut.isPending}>
                  {i18nT('pages.artifactDeployPage.dismiss')}
                </Btn>
              </div>
            </div>
          )
        })}
        {/* Pending entries are server-persisted, so a failed confirm/dismiss
            loses nothing here; the page decides `askAgent` for its own draft.
            The banner holds the plain sentence and the stack/parameter names sit
            behind Details — a confirm is exactly where the auto-cleanup
            precondition lands, and that message used to be four product nouns. */}
        <ErrorNotice
          message={confirmMut.isError ? (errMessage(confirmMut.error) || i18nT('components.errorBoundary.something_went_wrong')) : dismissMut.isError ? (errMessage(dismissMut.error) || i18nT('components.errorBoundary.something_went_wrong')) : null}
          onDismiss={() => { if (confirmMut.isError) confirmMut.reset(); if (dismissMut.isError) dismissMut.reset() }}
          askAgent={askAgent}
        />
        {confirmMut.isError && (
          <ErrorDetails
            details={(confirmMut.error as { details?: string } | null)?.details}
            remediation={(confirmMut.error as { remediation?: string } | null)?.remediation}
          />
        )}
      </div>
      {/* Same blocking acknowledgment the Publish panel uses — confirming here
          creates the public resource, so it cannot be a one-click row action. */}
      <PublicPublishAckModal
        open={!!ackEntry}
        target={ackEntry?.site_id || ''}
        ttlHours={ackEntry?.ttl_hours ?? 0}
        busy={confirmMut.isPending}
        onCancel={() => setAckEntry(null)}
        onConfirm={() => {
          const entry = ackEntry
          setAckEntry(null)
          if (entry) {
            if (dismissMut.isError) dismissMut.reset()
            confirmMut.mutate({ id: entry.id, overrideScan: !!entry.override_scan_required })
          }
        }}
      />
    </Card>
  )
}
