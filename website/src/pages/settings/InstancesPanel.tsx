/**
 * InstancesPanel — legacy control plane for remote Kiro Crew instances
 * reachable over SSH tunnels (add / edit / connect / disconnect / diagnose).
 * No longer routed as a settings tab: Settings → Remote Crew renders
 * RemoteCrewPanel, which reuses AddInstanceForm and StatusBadge from this
 * file. This panel is the *control plane* only — it does not
 * embed remote dashboards. Once an instance is connected here, switch into it
 * from the tab strip in the top header (see InstanceTabBar).
 *
 * Self-contained on purpose: `connect` is idempotent server-side (re-connecting
 * an already-connected instance returns its live status + token), so the header
 * tab strip can obtain the iframe token independently without sharing in-memory
 * state with this panel.
 */
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  Server,
  Plus,
  Plug,
  Unplug,
  Trash2,
  RefreshCw,
  Stethoscope,
  AlertTriangle,
  X,
  Power,
} from 'lucide-react'
import { api, ApiError, type InstanceView, type InstanceTunnelStatus } from '../../api/client'
import { isInstancesDisabledError } from '../../utils/instancesDisabled'
import { WARM_SET_CAP_AUTO_CEILING, usesSsmTransport } from '../../utils/remoteCrew'
import { Card, Btn } from '../../components/ui'
import { useAppDispatch, useAppSelector, useAppStore } from '../../store'
import { useGatewayPlatform } from '../../hooks/useGatewayPlatform'
import { useConnected } from '../../hooks/useConnected'
import { offlineProps } from '../../utils/offline'
import { removeWarm, setCrewAddForm } from '../../store/instancesSlice'

import { i18nT } from '../../i18n/t'
import { fmtDuration, fmtUnit } from '../../i18n/format'
import ErrorNotice from '../../components/ErrorNotice'
import { reportForError, type ErrorReport } from '../../utils/errorReport'
import { clearConnectBackoff } from '../../lib/connectBackoff'
import { Trans } from 'react-i18next'

import { SettingRef } from '../../components/settingRef/SettingRef'
import {
  InstanceFormFields,
  useInstanceFormState,
  isBlankInstanceForm,
  instanceFormFromLink,
  EMPTY_INSTANCE_FORM,
  newInstanceForm,
} from './InstanceFormFields'
const STATE_DOT: Record<InstanceTunnelStatus['state'], string> = {
  connected: 'bg-ok',
  connecting: 'bg-warn',
  error: 'bg-danger',
  stopped: 'bg-muted',
  disconnected: 'bg-muted',
}

/** Catalog keys for the tunnel state. The wire value was printed raw and
 *  CSS-capitalized: untranslated in every locale and invisible to the i18n
 *  added-lines gate. Fully typed by the state union (no fallback needed) and
 *  indexed inline so the key gate resolves the map, like STATE_DOT above. */
const STATE_LABEL_KEY: Record<InstanceTunnelStatus['state'], string> = {
  connected: 'pages.settings.instancesPanel.state_connected',
  connecting: 'pages.settings.instancesPanel.state_connecting',
  error: 'pages.settings.instancesPanel.state_error',
  stopped: 'pages.settings.instancesPanel.state_stopped',
  disconnected: 'pages.settings.instancesPanel.state_disconnected',
}

/** Human-friendly duration ("3h 12m", "45m", "30s"). */
export function humanizeSecs(secs: number): string {
  if (secs <= 0) return fmtUnit(0, 'second', { maximumFractionDigits: 0 })
  const h = Math.floor(secs / 3600)
  const m = Math.floor((secs % 3600) / 60)
  if (h > 0) return fmtDuration([[h, 'hour'], [m, 'minute']], { dropZero: true })
  if (m > 0) return fmtUnit(m, 'minute', { maximumFractionDigits: 0 })
  return fmtUnit(secs, 'second', { maximumFractionDigits: 0 })
}

/** `pending` names a teardown in flight (Deleting…, Stopping…): it replaces the
 *  tunnel's state, which reads Connected until the machine is gone. */
export function StatusBadge({ status, pending }: { status: InstanceTunnelStatus; pending?: string }) {
  const dot = pending ? 'bg-warn' : STATE_DOT[status.state] ?? 'bg-muted'
  return (
    <span className="inline-flex items-center gap-1.5 text-[13px] text-muted">
      <span className={`inline-block w-2 h-2 rounded-full ${dot}`} aria-hidden />
      <span>{pending ?? i18nT(STATE_LABEL_KEY[status.state])}</span>
      {/* The tunnel's own error from the backend. `askAgent` is safe: the crew
          record is already persisted, and every draft either host holds (the
          add form here, the add/edit forms in RemoteCrewPanel) lives in the
          store, so the hand-off's navigation loses nothing. */}
      <ErrorNotice variant="inline" className="max-w-[240px]" message={status.error} askAgent />
    </span>
  )
}

/** The "enabled, but not active yet" banner text, shared by this panel and
 *  Remote Crew. One catalog sentence with the command as a tag, so it says
 *  where to run the restart (a terminal on the gateway's computer) and what
 *  works afterwards, in every word order. */
export function RestartToActivateText() {
  return (
    <span>
      <Trans
        i18nKey="pages.settings.instancesPanel.restart_to_activate"
        components={{
          restartCmd: <code className="text-text">{i18nT('pages.settings.instancesPanel.kirocrew_restart')}</code>,
        }}
      />
    </span>
  )
}

export function AddInstanceForm({ onAdded }: { onAdded: () => void }) {
  // Resume what the user typed before a hand-off navigated them away. Read once
  // per mount: a later read would fight the live form state.
  const dispatch = useAppDispatch()
  const stored = useAppSelector(s => s.instances.crewForms?.add ?? null)
  // A `kirocrew://remote-crew/add` link the values started from
  // (`prefillCrewAddForm`). Read live, so the line naming it goes once a
  // successful add or a cleared form drops it.
  const link = useAppSelector(s => s.instances.crewForms?.addLink ?? null)
  const [restored] = useState(() => stored ?? (link ? instanceFormFromLink(link) : null))
  const platform = useGatewayPlatform()
  // A link names an SSH host, so a form that mounts with one is measured against the SSH form.
  const [blank] = useState(() => (link ? EMPTY_INSTANCE_FORM : newInstanceForm(platform)))
  const form = useInstanceFormState(blank, restored)
  // The link opened this page for this form, which sits below the crew list, so
  // it comes into view once: on the mount that takes the link's values.
  const [openedByLink] = useState(() => stored === null && link !== null)
  const appStore = useAppStore()
  const [mountLinkSeq] = useState(() => appStore.getState().instances.crewForms?.addLinkSeq ?? 0)
  const linkNoticeRef = useRef<HTMLParagraphElement>(null)
  useEffect(() => {
    if (openedByLink) linkNoticeRef.current?.scrollIntoView?.({ block: 'start' })
  }, [openedByLink])

  // Hold the values on every change, not only when this card's own banner hands
  // off. The navigation unmounts the WHOLE panel, so the crew rows above carry
  // their own "Ask the agent" links that destroy this form just as thoroughly — as
  // does a sidebar click or the browser's back button. Making this a property of
  // the form rather than of one button covers every exit instead of the one wired.
  //
  // Undebounced deliberately: there is no write to batch. This is a store dispatch
  // rather than storage, so running per keystroke costs a reducer call — while any
  // debounce window is a window where a sibling row's button loses the fields.
  useEffect(() => {
    // Erasing the form erases the held values, or navigating away and back would
    // restore text the user deliberately cleared.
    dispatch(setCrewAddForm(isBlankInstanceForm(form.values, blank) ? null : { ...form.values }))
  }, [form.values, blank, dispatch])

  // Adding writes to the gateway, so it is refused while the dashboard is offline.
  const online = useConnected()
  const addMutation = useMutation({
    mutationFn: () => api.addInstance(form.body()),
    onSuccess: () => {
      // The values described a crew that now exists; keeping them would pre-fill
      // the next add with the one just created. A newer add link that remounted
      // the form while this request was in flight owns the draft now, so its
      // values and the line naming the link stay.
      if ((appStore.getState().instances.crewForms?.addLinkSeq ?? 0) === mountLinkSeq) {
        dispatch(setCrewAddForm(null))
        form.reset(blank)
      }
      onAdded()
    },
  })
  const err = addMutation.error
    ? addMutation.error instanceof ApiError
      ? addMutation.error.message
      : i18nT('pages.settings.instancesPanel.failed_to_add_remote_crew')
    : ''

  return (
    <Card>
      <div className="flex items-center gap-2 mb-3 text-text font-medium">
        <Plus className="lucide-inline" /> {i18nT('pages.settings.instancesPanel.add_instance')}
      </div>
      {link && (
        <p ref={linkNoticeRef} className="mb-3 flex items-start gap-1.5 text-[12px] text-warn">
          <AlertTriangle className="lucide-inline mt-0.5 shrink-0" aria-hidden />
          <span>{i18nT('pages.settings.instancesPanel.filled_in_from_a_link')}</span>
        </p>
      )}
      <InstanceFormFields idPrefix="add-instance" form={form} />
      {/* `askAgent` is safe here BECAUSE the typed values live above the route: the
          hand-off navigates away and unmounts this form, and a first-time user has
          just typed up to nine fields by hand. Nothing has to be persisted at click
          time, so there is no failure to veto — coming back re-seeds from the store. */}
      <ErrorNotice
        message={err}
        className="mt-3"
        askAgent
      />
      <div className="mt-3">
        <Btn primary onClick={() => addMutation.mutate()} disabled={addMutation.isPending || !form.valid || !online}
          {...offlineProps(online, i18nT('utils.offline.manage_crews'), i18nT('pages.settings.instancesPanel.add_remote_crew'))}>
          {addMutation.isPending ? i18nT('pages.settings.instancesPanel.adding') : i18nT('pages.settings.instancesPanel.add_remote_crew')}
        </Btn>
      </div>
      <p className="mt-2 text-[12px] text-muted">
        {form.isFargate
          ? i18nT('pages.settings.remoteCrewPanel.transport_hint_fargate')
          : i18nT('pages.settings.instancesPanel.the_gateway_opens_an_ssh_tunnel_and_mints_a_shor')}
      </p>
    </Card>
  )
}

function InstanceRow({
  inst,
  busy,
  onConnect,
  onDisconnect,
  onRemove,
  onDiagnose,
}: {
  inst: InstanceView
  busy: string
  onConnect: (id: string) => void
  onDisconnect: (id: string) => void
  onRemove: (id: string) => void
  onDiagnose: (id: string) => void
}) {
  const connected = inst.status.state === 'connected'
  const ttl = inst.status.token_ttl_remaining
  const diag = inst.status.diagnosis
  return (
    <div className="flex items-center justify-between gap-3 py-2.5 border-b border-border last:border-b-0">
      <div className="min-w-0">
        <div className="text-text text-sm font-medium truncate">{inst.name}</div>
        <div className="text-[12px] text-muted truncate">
          <span className="uppercase tracking-wide text-muted-strong">
            {inst.connection_method === 'fargate' ? 'FARGATE' : inst.connection_method === 'ssm' ? 'SSM' : 'SSH'}
          </span>{' '}
          {usesSsmTransport(inst) ? inst.ssm_target : inst.ssh_host}
          {usesSsmTransport(inst) && inst.aws_region ? ` (${inst.aws_region})` : ''}{' '}
          {i18nT('pages.settings.instancesPanel.remote_port_ttl', { port: inst.remote_port, ttl: inst.ttl })}
          {typeof ttl === 'number' ? ' ' + i18nT('pages.settings.instancesPanel.token_left', { time: humanizeSecs(ttl) }) : ''}
        </div>
        <div className="mt-1"><StatusBadge status={inst.status} /></div>
        {/* The backend's diagnosis of a failed tunnel — same family as
            `status.error` above, same reasoning for `askAgent`: nothing on this
            row is an unsaved draft. */}
        {diag && !diag.ok ? (
          <ErrorNotice variant="inline" className="mt-1" message={diag.reason} askAgent />
        ) : null}
      </div>
      <div className="flex items-center gap-2 shrink-0">
        <Btn onClick={() => onDiagnose(inst.id)} disabled={!!busy} aria-label={i18nT('pages.settings.instancesPanel.diagnose_2', { name: inst.name })}>
          <Stethoscope className="lucide-inline" /> {busy === `diagnose:${inst.id}` ? '…' : i18nT('pages.settings.instancesPanel.diagnose')}
        </Btn>
        {connected ? (
          <Btn onClick={() => onDisconnect(inst.id)} disabled={!!busy}>
            <Unplug className="lucide-inline" /> {i18nT('pages.settings.instancesPanel.disconnect')}
          </Btn>
        ) : (
          <Btn primary onClick={() => onConnect(inst.id)} disabled={!!busy}>
            <Plug className="lucide-inline" /> {busy === `connect:${inst.id}` ? i18nT('pages.settings.instancesPanel.connecting') : i18nT('pages.settings.instancesPanel.connect')}
          </Btn>
        )}
        <Btn danger onClick={() => onRemove(inst.id)} disabled={!!busy} aria-label={i18nT('pages.settings.instancesPanel.remove', { name: inst.name })}>
          <Trash2 className="lucide-inline" />
        </Btn>
      </div>
    </div>
  )
}

export function InstancesPanel() {
  const queryClient = useQueryClient()
  const dispatch = useAppDispatch()
  const [actionErrState, setActionErrState] = useState<{ message: string; report?: ErrorReport } | null>(null)
  // `cause` is the failed gateway call behind the message, when there is one.
  const setActionErr = useCallback((message: string | null, cause?: unknown) =>
    setActionErrState(message === null ? null : { message, report: cause === undefined ? undefined : reportForError(cause) }), [])
  const actionErr = actionErrState?.message ?? null
  const [diagNote, setDiagNote] = useState<{ kind: 'ok' | 'info' | 'warn'; text: string } | null>(null)
  const [connectedNote, setConnectedNote] = useState<string | null>(null)
  // True after the user toggles the feature flag but before a gateway restart —
  // drives the "restart required" hint (the flag only takes effect at startup).
  const [restartPending, setRestartPending] = useState(false)
  const errMsg = useCallback(
    (e: unknown, fallback: string) =>
      e instanceof ApiError ? e.message : e instanceof Error ? e.message : fallback,
    [],
  )
  const clearNotices = useCallback(() => {
    setActionErr(null)
    setDiagNote(null)
    setConnectedNote(null)
  }, [setActionErr])

  const instancesQuery = useQuery({ queryKey: ['instances'], queryFn: () => api.listInstances() })
  // Keyed on the gateway's `instances_disabled` code, not the message text, so
  // an owner-only or Slack-origin 403 shows as a load error, not as "turned off".
  const disabled = isInstancesDisabledError(instancesQuery.error)
  const error =
    instancesQuery.error && !disabled
      ? instancesQuery.error instanceof ApiError
        ? instancesQuery.error.message
        : i18nT('pages.settings.instancesPanel.failed_to_load_remote_crews')
      : ''
  const loading = instancesQuery.isLoading
  const instances = useMemo(() => instancesQuery.data?.instances ?? [], [instancesQuery.data])
  const warmCap = instancesQuery.data?.warm_set_cap || WARM_SET_CAP_AUTO_CEILING
  // Runtime usability: true only when the SSH manager is actually running.
  // enabled (data present, no 403) but !active => the flag was set after the
  // gateway started, so a restart is required to activate it.
  const active = instancesQuery.data?.active ?? false
  const reload = useCallback(() => {
    void queryClient.invalidateQueries({ queryKey: ['instances'] })
  }, [queryClient])

  const connectMutation = useMutation({
    mutationFn: (id: string) => api.connectInstance(id),
    onMutate: (id: string) => {
      clearNotices()
      // A person asked for this crew, so auto-connect's backoff starts over.
      clearConnectBackoff(id)
    },
    onSuccess: (st, id) => {
      if (st.state === 'connected') {
        const name = instances.find(i => i.id === id)?.name || id
        setConnectedNote(i18nT('pages.settings.instancesPanel.connected_switch_from_tab_strip', { name }))
      } else {
        setActionErr(st.error || i18nT('pages.settings.instancesPanel.connection_did_not_complete_try_diagnose_for_det'))
      }
    },
    onError: (e, id) => setActionErr(i18nT('pages.settings.instancesPanel.connect_failed', { id, error: errMsg(e, i18nT('pages.settings.instancesPanel.unknown_error')) }), e),
    onSettled: () => reload(),
  })
  const disconnectMutation = useMutation({
    mutationFn: (id: string) => api.disconnectInstance(id),
    onMutate: clearNotices,
    // Explicit disconnect is the ONLY action that removes a tab: dropping the
    // warm iframe here, together with the backend clearing was_connected, makes
    // the header tab disappear (the tab strip keys on was_connected || warm).
    onSuccess: (_r, id) => dispatch(removeWarm(id)),
    onError: (e, id) => setActionErr(i18nT('pages.settings.instancesPanel.disconnect_failed', { id, error: errMsg(e, i18nT('pages.settings.instancesPanel.unknown_error')) }), e),
    onSettled: () => reload(),
  })
  const removeMutation = useMutation({
    mutationFn: async (id: string) => {
      await api.disconnectInstance(id).catch(() => {})
      await api.removeInstance(id)
    },
    onMutate: clearNotices,
    onSuccess: (_r, id) => dispatch(removeWarm(id)),
    onError: (e, id) => setActionErr(i18nT('pages.settings.instancesPanel.remove_failed', { id, error: errMsg(e, i18nT('pages.settings.instancesPanel.unknown_error')) }), e),
    onSettled: () => reload(),
  })
  const diagnoseMutation = useMutation({
    mutationFn: (id: string) => api.instanceStatus(id, true),
    onMutate: clearNotices,
    onSuccess: (st, id) => {
      const code = st.diagnosis?.code
      const reason = st.diagnosis?.reason || st.error
      if (!reason) return
      const kind = code === 'ok' ? 'ok' : code === 'not_connected' ? 'info' : 'warn'
      setDiagNote({ kind, text: `${id}: ${reason}` })
    },
    onError: (e, id) => setActionErr(i18nT('pages.settings.instancesPanel.diagnose_failed', { id, error: errMsg(e, i18nT('pages.settings.instancesPanel.unknown_error')) }), e),
    onSettled: () => reload(),
  })
  // Toggle the instances.enabled config flag from the UI (no CLI). The change
  // only takes effect after a gateway restart (manager + CSP init at startup),
  // so we flag restartPending and the panel surfaces a "restart required" hint.
  const setEnabledMutation = useMutation({
    mutationFn: (next: boolean) => api.patchConfig('instances.enabled', next),
    onMutate: clearNotices,
    onSuccess: () => {
      setRestartPending(true)
      reload()
    },
    onError: e => setActionErr(i18nT('pages.settings.instancesPanel.update_setting_failed', { error: errMsg(e, i18nT('pages.settings.instancesPanel.unknown_error')) }), e),
  })

  const busy = connectMutation.isPending
    ? `connect:${connectMutation.variables}`
    : disconnectMutation.isPending
      ? `disconnect:${disconnectMutation.variables}`
      : removeMutation.isPending
        ? `remove:${removeMutation.variables}`
        : diagnoseMutation.isPending
          ? `diagnose:${diagnoseMutation.variables}`
          : ''

  const onConnect = useCallback((id: string) => connectMutation.mutate(id), [connectMutation])
  const onDisconnect = useCallback((id: string) => disconnectMutation.mutate(id), [disconnectMutation])
  const onRemove = useCallback((id: string) => removeMutation.mutate(id), [removeMutation])
  const onDiagnose = useCallback((id: string) => diagnoseMutation.mutate(id), [diagnoseMutation])

  if (disabled) {
    return (
      <Card>
        <div className="flex items-center gap-2 text-text font-medium mb-1">
          <Server className="lucide-inline" /> {i18nT('pages.settings.instancesPanel.multi_instance_management_is_off')}
        </div>
        <p className="text-[13px] text-muted mb-3">
          {i18nT('pages.settings.instancesPanel.enable_it_to_let_this_gateway_open_ssh_tunnels_t')}
        </p>
        {restartPending && (
          <div role="status" className="flex items-start gap-2 px-3 py-2 mb-3 text-[13px] rounded-md bg-warn/10 text-warn-text border border-warn/30">
            <AlertTriangle size={14} className="lucide-inline mt-0.5 shrink-0" />
            <span><Trans i18nKey="pages.settings.instancesPanel.disabled_restart_to_tear_down_tunnels" components={{ cmd: <code className="text-text">{i18nT('pages.settings.instancesPanel.kirocrew_restart')}</code> }} /></span>
          </div>
        )}
        <Btn primary onClick={() => setEnabledMutation.mutate(true)} disabled={setEnabledMutation.isPending}>
          <Power className="lucide-inline" /> {setEnabledMutation.isPending ? i18nT('pages.settings.instancesPanel.enabling') : i18nT('pages.settings.instancesPanel.enable_remote_crew_management')}
        </Btn>
        <ErrorNotice message={actionErr} report={actionErrState?.report} askAgent className="mt-2" />
        <p className="mt-2 text-[12px] text-muted">
          <Trans
            i18nKey="pages.settings.instancesPanel.enable_via_setting"
            components={{
              settingRef: <SettingRef configKey="instances.enabled" />,
              restartCmd: <code className="text-text">kirocrew restart</code>,
            }}
          />
        </p>
      </Card>
    )
  }

  return (
    <div className="space-y-4">
      {/* Enabled-state header: status dot + Disable toggle. The feature is on in
          config; `active` reflects whether the SSH manager is actually running. */}
      <div className="flex items-center justify-between gap-3">
        <div className="flex items-center gap-2 text-[13px]">
          <span className={`inline-block w-2 h-2 rounded-full ${active ? 'bg-ok' : 'bg-warn'}`} aria-hidden />
          <span className="text-muted">
            {i18nT('pages.settings.instancesPanel.multi_instance_management_is')} <span className="text-text font-medium">{i18nT('pages.settings.instancesPanel.enabled')}</span>
            {active ? '' : ` ${i18nT('pages.settings.instancesPanel.not_active_until_restart')}`}
          </span>
        </div>
        <Btn onClick={() => setEnabledMutation.mutate(false)} disabled={setEnabledMutation.isPending} aria-label={i18nT('pages.settings.instancesPanel.disable_multi_instance_management')}>
          <Power className="lucide-inline" /> {setEnabledMutation.isPending ? i18nT('pages.settings.instancesPanel.disabling') : i18nT('pages.settings.instancesPanel.disable')}
        </Btn>
      </div>
      {!active && (
        <div role="status" className="flex items-start gap-2 px-3 py-2 text-[13px] rounded-md bg-warn/10 text-warn-text border border-warn/30">
          <AlertTriangle size={14} className="lucide-inline mt-0.5 shrink-0" />
          <RestartToActivateText />
        </div>
      )}
      {connectedNote && (
        <div role="status" className="flex items-start gap-2 px-3 py-2 text-[13px] rounded-md bg-ok/10 text-ok-text border border-ok/30">
          <Plug size={14} className="lucide-inline mt-0.5 shrink-0" />
          <span className="flex-1 break-words">{connectedNote}</span>
          <button type="button" aria-label={i18nT('pages.settings.instancesPanel.dismiss')} className="shrink-0 opacity-70 hover:opacity-100" onClick={() => setConnectedNote(null)}><X size={12} /></button>
        </div>
      )}
      {/* Action failures (connect / disconnect / remove / diagnose / toggle).
          `askAgent` is safe: every input on this page is either persisted (the
          crew records) or store-backed (the add form's values). */}
      <ErrorNotice message={actionErr} report={actionErrState?.report} onDismiss={() => setActionErr(null)} askAgent />
      {/* A `warn` diagnosis is a failure report — its text is the backend's
          `diagnosis.reason` or the tunnel's `error` — so it goes through
          ErrorNotice. `ok` / `info` describe a state that has not gone wrong
          (healthy, or simply not connected) and stay a status note. */}
      {diagNote?.kind === 'warn' && (
        <ErrorNotice message={diagNote.text} onDismiss={() => setDiagNote(null)} askAgent />
      )}
      {diagNote && diagNote.kind !== 'warn' && (
        <div
          role="status"
          className={
            'flex items-start gap-2 px-3 py-2 text-[13px] rounded-md border ' +
            (diagNote.kind === 'ok'
              ? 'bg-ok/10 text-ok-text border-ok/30'
              : 'bg-accent/10 text-accent border-accent/30')
          }
        >
          <Stethoscope size={14} className="lucide-inline mt-0.5 shrink-0" />
          <span className="flex-1 break-words">{diagNote.text}</span>
          <button type="button" aria-label={i18nT('pages.settings.instancesPanel.dismiss_diagnosis')} className="shrink-0 opacity-70 hover:opacity-100" onClick={() => setDiagNote(null)}><X size={12} /></button>
        </div>
      )}

      {loading ? (
        <Card>
          <div className="flex items-center gap-2 text-muted text-sm">
            <RefreshCw className="lucide-inline animate-spin" /> {i18nT('pages.settings.instancesPanel.loading')}
          </div>
        </Card>
      ) : error ? (
        <Card>
          {/* Nothing to lose on a failed list load: the add form below is not
              mounted in this branch. Retry stays as a sibling — it covers a
              momentary drop, the hand-off covers everything else. */}
          <ErrorNotice message={error} askAgent />
          <div className="mt-2">
            <Btn onClick={() => reload()}>
              <RefreshCw className="lucide-inline" /> {i18nT('pages.settings.instancesPanel.retry')}
            </Btn>
          </div>
        </Card>
      ) : (
        <>
          {instances.length > 0 ? (
            <Card>
              <div className="flex items-center justify-between mb-1">
                <div className="flex items-center gap-2 text-text font-medium">
                  <Server className="lucide-inline" /> {i18nT('pages.settings.instancesPanel.configured_instances')}
                </div>
                <Btn onClick={() => reload()} aria-label={i18nT('pages.settings.instancesPanel.refresh')}>
                  <RefreshCw className="lucide-inline" />
                </Btn>
              </div>
              <div>
                {instances.map(inst => (
                  <InstanceRow
                    key={inst.id}
                    inst={inst}
                    busy={busy}
                    onConnect={onConnect}
                    onDisconnect={onDisconnect}
                    onRemove={onRemove}
                    onDiagnose={onDiagnose}
                  />
                ))}
              </div>
              <p className="mt-2 text-[12px] text-muted">
                <Trans
                  i18nKey="pages.settings.instancesPanel.warm_cap_tune_with"
                  count={warmCap}
                  components={{ setting: <SettingRef configKey="instances.warm_set_cap" /> }}
                />
              </p>
            </Card>
          ) : (
            <Card>
              <div className="text-[13px] text-muted">
                {i18nT('pages.settings.instancesPanel.no_instances_configured_yet_add_one_below_to_man')}
              </div>
            </Card>
          )}
          <AddInstanceForm onAdded={reload} />
        </>
      )}
    </div>
  )
}
