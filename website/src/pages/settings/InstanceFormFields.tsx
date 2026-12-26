/**
 * InstanceFormFields — the remote-crew field set, shared by the "add a crew"
 * form and the per-crew "edit" form.
 *
 * Both forms write the same record through the same validation, so the fields,
 * their hints, and the transport-conditional layout live here once. `idPrefix`
 * keeps DOM ids unique when an edit form is open on a row while the add form is
 * mounted further down the same page.
 */
import { useCallback, useEffect, useRef, useState } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { Pencil } from 'lucide-react'
import { api, ApiError, type AddInstanceBody, type InstanceView } from '../../api/client'
import SimpleSelect from '../../components/SimpleSelect'
import { Btn } from '../../components/ui'
import ErrorNotice from '../../components/ErrorNotice'
import InfoTip from '../../components/InfoTip'
import { fmtList } from '../../i18n/format'
import { i18nT } from '../../i18n/t'
import { Trans } from 'react-i18next'
import { useGatewayPlatform, type GatewayPlatform } from '../../hooks/useGatewayPlatform'
import { useConnected, useGatewayConnecting } from '../../hooks/useConnected'
import { offlineProps } from '../../utils/offline'

// Re-exported so the form's existing consumers keep one import site, while the
// shapes themselves live in a neutral module the store can read without
// depending on a page — `instancesSlice` holds an unsaved form while the route
// that renders it is unmounted.
export type { InstanceFormValues, InstanceDraft } from '../../types/instanceForm'
import type { InstanceFormValues, InstanceDraft } from '../../types/instanceForm'
import type { RemoteCrewAddLink } from '../../lib/remoteCrewAddLink'

// Defaults for a brand-new crew. The port and TTL mirror the backend's own
// defaults so an untouched form round-trips to the same record the API would
// have created on its own.
export const DEFAULT_REMOTE_PORT = '5476'
export const DEFAULT_TTL = '20h'
// The backend's own default for the remote account an SSM session runs as. A
// cleared field falls back to it rather than to the empty string, which the
// registry rejects for an SSM crew.
export const DEFAULT_SSM_RUN_AS = 'ec2-user'
// The port a Fargate crew's front proxy listens on. Mirrors FRONT_PORT in
// src/kiro_crew/cloud/fargate/taskdef.py; a fargate record forwards to it
// rather than to a dashboard port.
export const DEFAULT_FARGATE_REMOTE_PORT = '8080'
// Example SSM target shown as the field's placeholder: a typical EC2 instance
// id. The fargate field shows the ECS shape below; its hint spells that shape
// too and the backend's own message names it verbatim when a value is refused.
export const SSM_TARGET_EXAMPLE = 'i-0123456789abcdef0'
// Example ECS task target for the fargate field's placeholder: the shape ECS Exec uses for a task target.
export const ECS_TARGET_EXAMPLE = 'ecs:my-cluster_taskid_runtimeid'

// A tunnel forwards ONE TCP port and mints a token with a bounded lifetime, so
// neither field has a sane fallback: coercing an unparseable value would persist
// a port the user never chose, or a TTL the token minter cannot read.
const PORT_MIN = 1
const PORT_MAX = 65535
/**
 * `<positive int><h|m>` with at most four digits — the exact shape the token
 * minters accept (`_TTL_RE` in `instances/token_mint.py` and
 * `instances/ssm_token_mint.py`). A looser rule here would let a value like
 * `99999h` save and then fail at mint time, i.e. at the next connect rather
 * than at the edit that caused it.
 */
const TTL_RE = /^[1-9][0-9]{0,3}[hm]$/

export const EMPTY_INSTANCE_FORM: InstanceFormValues = {
  name: '',
  method: 'ssh',
  sshHost: '',
  ssmTarget: '',
  awsProfile: '',
  awsRegion: '',
  ssmRunAs: '',
  remotePort: DEFAULT_REMOTE_PORT,
  remotePortAuto: true,
  ttl: DEFAULT_TTL,
  remoteBin: '',
}

// SSH tunnel is not supported on a Windows gateway, so a new form starts on SSM there.
export function newInstanceForm(platform: GatewayPlatform): InstanceFormValues {
  return platform === 'windows' ? { ...EMPTY_INSTANCE_FORM, method: 'ssm' } : EMPTY_INSTANCE_FORM
}

/** Whether the form holds nothing worth keeping. Compared against `blank`, the caller's
 *  baseline (what a reset restores), not against emptiness: `method` and `remotePort`
 *  ship with values, so a never-touched form is not all-blank. */
export function isBlankInstanceForm(values: InstanceFormValues, blank: InstanceFormValues): boolean {
  return (Object.keys(blank) as (keyof InstanceFormValues)[]).every(
    key => values[key] === blank[key],
  )
}

/** Seed the form from an existing crew, so editing starts from what is stored. */
export function instanceFormFromView(inst: InstanceView): InstanceFormValues {
  return {
    name: inst.name,
    method:
      inst.connection_method === 'fargate' ? 'fargate' : inst.connection_method === 'ssm' ? 'ssm' : 'ssh',
    sshHost: inst.ssh_host || '',
    ssmTarget: inst.ssm_target || '',
    awsProfile: inst.aws_profile || '',
    awsRegion: inst.aws_region || '',
    ssmRunAs: inst.ssm_run_as || '',
    remotePort: String(inst.remote_port || DEFAULT_REMOTE_PORT),
    remotePortAuto: false,
    ttl: inst.ttl || DEFAULT_TTL,
    remoteBin: inst.remote_bin || '',
  }
}

/**
 * Seed the add form from a `kirocrew://remote-crew/add` link: an SSH crew at the
 * link's host, with its port and label when the link carries them. A port the
 * link names stops following the transport default, as one typed by hand does.
 */
export function instanceFormFromLink(link: RemoteCrewAddLink): InstanceFormValues {
  return {
    ...EMPTY_INSTANCE_FORM,
    name: link.name,
    sshHost: link.host,
    ...(link.port ? { remotePort: link.port, remotePortAuto: false } : {}),
  }
}

/**
 * Form state plus everything derived from it that both forms need to gate their
 * submit button.
 *
 * There is deliberately no "this port is already used by another crew" guard.
 * Crews may share a remote port: the local forward port is allocated
 * independently of it, so two stock installs — which necessarily report the same
 * default port — are a supported configuration, not a conflict (#1972).
 */
export function useInstanceFormState(
  initial: InstanceFormValues,
  /**
   * Values to START from, when the caller is restoring an edit the user already
   * typed. `initial` stays the record snapshot, so `dirty` keeps measuring
   * against what is PERSISTED — a restored draft is still unsaved work, not a
   * clean form.
   */
  seed?: InstanceFormValues | null,
) {
  const [values, setValues] = useState<InstanceFormValues>(seed ?? initial)
  const set = useCallback(
    <K extends keyof InstanceFormValues>(key: K, value: InstanceFormValues[K]) => {
      setValues(prev => ({ ...prev, [key]: value }))
    },
    [],
  )
  // Whether the user has typed anything yet — the panel refuses to swap an open
  // form out from under unsaved work.
  const dirty = JSON.stringify(values) !== JSON.stringify(initial)
  const isSsm = values.method === 'ssm'
  const isFargate = values.method === 'fargate'
  // Both SSM-forwarded transports address the machine by ssm_target + AWS
  // coordinates; only 'ssm' also names a remote user and mints a token.
  const ssmFields = isSsm || isFargate
  // Parsed strictly: `Number('')` is 0 and `Number('80abc')` is NaN, but
  // `parseInt` would accept "80abc" as 80 and quietly forward the wrong port.
  const portRaw = values.remotePort.trim()
  const portNum = /^[0-9]+$/.test(portRaw) ? Number(portRaw) : NaN
  const portValid = Number.isInteger(portNum) && portNum >= PORT_MIN && portNum <= PORT_MAX
  const ttlValid = TTL_RE.test(values.ttl.trim())
  // The transport-specific required field: ssh_host for SSH, ssm_target for
  // SSM and fargate (an ECS task target there; the backend checks its shape).
  const targetFilled = ssmFields ? !!values.ssmTarget.trim() : !!values.sshHost.trim()
  // A fargate form hides the TTL field (the forward mints no token), so a TTL left
  // invalid by another transport must not hold Save disabled behind it.
  const valid = !!values.name.trim() && targetFilled && portValid && (isFargate || ttlValid)
  /**
   * The request payload. Fields belonging to the transport that is NOT selected
   * are omitted rather than blanked: the backend validates them only for their
   * own transport, so leaving them intact means switching SSH → SSM → SSH does
   * not silently erase what the user typed earlier.
   *
   * `explicitClears` is what an EDIT needs. A create can omit an empty optional
   * and let the backend apply its default, but an update is a partial one: an
   * omitted key means "leave as-is", so emptying a field the user wants gone
   * would silently keep the old value — the crew would go on connecting through
   * an AWS profile that no longer appears anywhere in the form. Sending the
   * empty value makes the clear real, and makes it visible to the
   * transport-change check that decides whether to reopen the tunnel.
   *
   * `baseline` narrows the request to what the user actually CHANGED. A form is
   * seeded once and can be minutes old, so sending every field would make the
   * later of two saves revert the earlier one's corrections — a partial update
   * that carries the whole record is a full overwrite in disguise. A field
   * emptied by the user still differs from its baseline, so an explicit clear
   * survives the narrowing.
   */
  const body = useCallback(
    ({
      explicitClears = false,
      omitIdentity = false,
    }: {
      explicitClears?: boolean
      omitIdentity?: boolean
    } = {}): AddInstanceBody => {
      const v = values
      const ssm = v.method === 'ssm'
      const fargate = v.method === 'fargate'
      const opt = (raw: string, cleared?: string) =>
        raw.trim() || (explicitClears ? cleared ?? '' : undefined)
      // The profile and region are lifecycle COORDINATES, not preferences:
      // stop/start/delete address the machine by {profile, region,
      // instanceId}, so an edit here would point those calls at a different
      // AWS account and leave the real instance running, unmanaged and billing.
      const coordinates = omitIdentity
        ? {}
        : {
            ssm_target: v.ssmTarget.trim(),
            aws_profile: opt(v.awsProfile),
            aws_region: opt(v.awsRegion),
          }
      const full: AddInstanceBody = {
        name: v.name.trim(),
        // Omitted for a locked crew so a partial update cannot rewrite the
        // identity its cloud correlation depends on.
        ...(omitIdentity ? {} : { connection_method: v.method }),
        ...(ssm
          ? {
              ...coordinates,
              // An SSM crew must always name a remote user, so a cleared field
              // returns to the default rather than to the empty string.
              ssm_run_as: opt(v.ssmRunAs, DEFAULT_SSM_RUN_AS),
            }
          : fargate
            ? // A task has no remote user to run as and no kirocrew binary to
              // name: the forward reaches its front port and nothing else.
              coordinates
            : { ssh_host: v.sshHost.trim() }),
        // The port is gated by `valid`, so no fallback coercion here. The TTL is
        // too, except on fargate, where `valid` ignores it: a hidden TTL the
        // backend would refuse is left out, so create takes its default and an
        // edit leaves the stored value as is.
        remote_port: Number(v.remotePort.trim()),
        ...(fargate && !ttlValid ? {} : { ttl: v.ttl.trim() }),
        ...(fargate ? {} : { remote_bin: opt(v.remoteBin) }),
      }
      return full
    },
    [values, ttlValid],
  )

  /**
   * The narrowed payload an EDIT sends: only what differs from the record the
   * form was seeded with. A form is seeded once and can be minutes old, so
   * sending every field would make the later of two concurrent saves revert the
   * earlier one's corrections — a partial update carrying the whole record is a
   * full overwrite in disguise. A field the user emptied still differs from its
   * baseline, so an explicit clear survives the narrowing.
   */
  const patch = useCallback(
    (baseline: InstanceView, opts: { omitIdentity?: boolean } = {}): Partial<AddInstanceBody> => {
      const full = body({
        explicitClears: true,
        omitIdentity: opts.omitIdentity,
      }) as unknown as Record<string, unknown>
      const before = baseline as unknown as Record<string, unknown>
      const changed: Record<string, unknown> = {}
      for (const [key, value] of Object.entries(full)) {
        if (value !== undefined && value !== before[key]) changed[key] = value
      }
      return changed as Partial<AddInstanceBody>
    },
    [body],
  )
  return {
    values,
    set,
    dirty,
    patch,
    reset: setValues,
    isSsm,
    isFargate,
    ssmFields,
    portValid,
    ttlValid,
    targetFilled,
    valid,
    body,
  }
}

export type InstanceFormState = ReturnType<typeof useInstanceFormState>

/**
 * Edit an already-configured crew in place. Editing preserves the crew's
 * identity; the only alternative is delete-and-re-add, which discards the record
 * along with the typo.
 *
 * Saving a transport change closes the tunnel and does NOT reopen it. Any
 * automatic reconnect races the user's own Disconnect — whatever moment the
 * intent is sampled, a disconnect can land after it and be undone by a
 * reconnection nobody asked for. The teardown preserves connect intent, so the
 * crew keeps its switcher entry and its row offers Connect; one explicit click
 * is cheaper than a save that fights the user.
 */
export function EditInstanceForm({
  inst,
  onSaved,
  onCancel,
  draft,
  externallyChanged,
  onDraftChange,
  onRebase,
  lockTransport = false,
}: {
  inst: InstanceView
  /**
   * Receives the SAVED record. Its status says whether the tunnel survived the
   * edit, which the caller needs: a warm pane holds the OLD local port and token,
   * so if the save tore the tunnel down that pane is already dead.
   */
  onSaved: (updated: InstanceView) => void
  onCancel: () => void
  /**
   * Unsaved work to restore, when this form is being remounted after the panel
   * swapped it out (a tab switch unmounts the whole crew list). Carries the
   * BASELINE as well as the values: the baseline is the record the draft was
   * typed against, and re-deriving it from the current `inst` on remount would
   * rebase the stale draft onto a newer poll — turning a field the user never
   * touched into a difference, and sending it.
   */
  draft?: InstanceDraft | null
  /**
   * Fields whose PERSISTED value no longer matches the baseline this draft was
   * typed against — the crew was edited (or removed and recreated under the same
   * id) outside this form. The two cases are indistinguishable from here, and they
   * want opposite outcomes: a concurrent edit should keep the user's typing, a
   * replacement must not receive it. So the form refuses to guess and refuses to
   * save blind — it names what moved and makes the user look.
   */
  externallyChanged?: string[]
  /**
   * Reports unsaved work up so it OUTLIVES this component. Called with the typed
   * values and their baseline while the form is dirty, and with `null` once it
   * matches that baseline — deliberately NOT called on unmount, because unmount
   * is exactly the moment the draft has to survive.
   */
  onDraftChange?: (draft: InstanceDraft | null) => void
  /**
   * Adopt the CURRENT record as this draft's baseline, keeping the typed values.
   * The subsequent save is then a partial update against the record that actually
   * exists, so it cannot carry a stale field back.
   */
  onRebase?: () => void
  /**
   * Freeze the fields that ADDRESS the machine: connection method, SSM target,
   * AWS profile and region.
   * A cloud crew is matched to its EC2 stack THROUGH that identity, so editing
   * it away would leave the dashboard unable to stop or delete a machine that
   * keeps billing — and Remove would then unregister it silently.
   */
  lockTransport?: boolean
}) {
  // Everything the form measures itself against comes from ONE snapshot: the
  // record it was opened on, restored with the draft when it remounts. Seeding
  // `initial` from the live `inst` instead would make `dirty` and the request body
  // disagree about what "unchanged" means.
  // Initialised from the live record because that IS the baseline when no draft
  // was restored. A restored draft carries its own, and the rebase below is the ONE
  // place that applies it — deliberately not a second `draft?.baseline ??` here,
  // which would leave each spelling masking a defect in the other.
  const queryClient = useQueryClient()
  const [stoppedSave, setStoppedSave] = useState(false)
  const baselineRef = useRef(inst)
  // The baseline is normally fixed for the form's lifetime, but a REBASE replaces it
  // deliberately: the user has been shown that the record moved and chose to apply
  // their edits to the record as it now is. Following it here is what makes both
  // `dirty` and the request body measure against that same choice.
  if (draft?.baseline !== undefined && draft.baseline !== baselineRef.current) {
    baselineRef.current = draft.baseline
  }
  const form = useInstanceFormState(
    instanceFormFromView(baselineRef.current),
    draft?.values,
  )
  // The record as it was when this form opened, held immutably. `inst` is a prop
  // fed by the 60-second instances poll, so diffing against it would compare the
  // user's stale field values with someone else's newer ones: a change made from
  // the CLI mid-edit would then read as a difference and be overwritten by a
  // field the user never touched. The form's own values are seeded from this
  // same snapshot, so the two cannot drift apart.
  // Held in a ref so the effect below depends only on the FORM's state. A caller
  // passing an inline arrow (the panel does, one per row) would otherwise change
  // the callback's identity on every render and re-fire the report each time.
  const reportRef = useRef(onDraftChange)
  reportRef.current = onDraftChange
  useEffect(() => {
    reportRef.current?.(
      form.dirty ? { values: form.values, baseline: baselineRef.current } : null,
    )
  }, [form.dirty, form.values])
  const saveAbortRef = useRef<AbortController | null>(null)
  useEffect(() => () => {
    saveAbortRef.current?.abort()
    saveAbortRef.current = null
  }, [])
  const saveMutation = useMutation({
    mutationFn: () => {
      const controller = new AbortController()
      saveAbortRef.current = controller
      return api.updateInstance(
        inst.id,
        form.patch(baselineRef.current, { omitIdentity: lockTransport }),
        { signal: controller.signal },
      )
    },
    onSuccess: onSaved,
  })
  const savePending = saveMutation.isPending
  // Saving writes to the gateway, so it is refused while the dashboard is offline.
  // Cancel, Stop waiting and "Use my edits anyway" write nothing and stay live.
  const online = useConnected()
  const connecting = useGatewayConnecting()
  const stale = !!externallyChanged?.length && form.dirty
  // An abort is never an API rejection: it is either this form unmounting or the
  // user choosing Stop waiting on a hung save. The latter keeps the draft open and
  // reports its outcome separately, so an error banner would misstate the user's click.
  const err = saveMutation.error && saveMutation.error.name !== 'AbortError'
    ? saveMutation.error instanceof ApiError
      ? saveMutation.error.message
      : i18nT('pages.settings.remoteCrewPanel.failed_to_save_crew')
    : ''
  const formLabel = i18nT('pages.settings.remoteCrewPanel.edit_crew', { name: inst.name })
  return (
    <div
      className="mt-3 rounded-md border border-border bg-bg-elevated p-3"
      role="group"
      aria-label={formLabel}
    >
      <div className="flex items-center gap-2 mb-3 text-text font-medium text-sm">
        <Pencil className="lucide-inline" />{' '}
        {formLabel}
      </div>
      <fieldset disabled={savePending} className="contents min-w-0 border-0 p-0 m-0">
        <InstanceFormFields
          idPrefix={`edit-instance-${inst.id}`}
          form={form}
          lockTransport={lockTransport}
        />
      </fieldset>
      {lockTransport && (
        <p className="mt-2 text-[12px] text-warn">
          {i18nT('pages.settings.remoteCrewPanel.transport_locked_note')}
        </p>
      )}
      {/* Only meaningful while a tunnel is actually up: for a disconnected crew
          this is prose about a consequence that cannot occur. Warn-weighted, not
          muted: it is the one consequence of this form the user cannot undo by
          editing again, and muted type is what made it discoverable only after
          the save had already closed the tunnel. */}
      {inst.status?.state === 'connected' ? (
        <p className="mt-2 text-[12px] text-warn">
          {i18nT('pages.settings.remoteCrewPanel.edit_reconnect_note')}
        </p>
      ) : null}
      {stale ? (
        <p role="alert" className="mt-2 text-[12px] text-warn">
          {i18nT('pages.settings.remoteCrewPanel.changed_outside_this_form', {
            fields: fmtList(externallyChanged, { style: 'narrow' }),
          })}
        </p>
      ) : null}
      {/* `askAgent` is safe here for the same reason as AddInstanceForm: the typed
          values live above the route. `onDraftChange` reports them (with their
          baseline) on every keystroke while the form is dirty, and the one mount
          (RemoteCrewPanel) writes that report to redux via setCrewEditForm — the
          hand-off unmounts this form, and coming back re-seeds it from `draft`. */}
      <ErrorNotice message={err} className="mt-3" askAgent />
      {stoppedSave && (
        <p
          role="status"
          className="mt-3 rounded-lg border border-border bg-bg-hover px-3 py-2 text-[13px] text-text"
        >
          {i18nT('pages.settings.remoteCrewPanel.save_stopped_note')}
        </p>
      )}
      <div className="mt-3 flex items-center gap-2">
        {/* Save is withheld while the record is stale, rather than the edit being
            discarded: throwing the typing away would punish the far more common
            case (someone edited this same crew from the CLI) to guard the rarer
            one (the crew was replaced under its id). */}
        {stale ? (
          <Btn primary onClick={onRebase} disabled={savePending}>
            {i18nT('pages.settings.remoteCrewPanel.use_my_edits_anyway')}
          </Btn>
        ) : (
        <Btn
          primary
          onClick={() => {
            setStoppedSave(false)
            saveMutation.mutate()
          }}
          disabled={savePending || !form.valid || !online}
          {...offlineProps(online, i18nT('utils.offline.manage_crews'), i18nT('pages.settings.remoteCrewPanel.save_changes'), connecting)}
        >
          {savePending
            ? i18nT('pages.settings.remoteCrewPanel.saving')
            : i18nT('pages.settings.remoteCrewPanel.save_changes')}
        </Btn>
        )}
        {/* Stop waiting stays enabled for a hung save. The abort is client-side
            only; refreshing the list shows a save the server already applied. The
            form stays open with its draft so the outcome is visible and editable.
            A write the server commits AFTER this refetch is not lost either: the
            shared ['instances'] cache is re-read by InstancesViewport every 60s
            and by useAutoConnectInstances on window focus, so the list converges
            on the server's record without a second mechanism here. */}
        <Btn
          onClick={() => {
            if (savePending) {
              saveAbortRef.current?.abort()
              saveAbortRef.current = null
              void queryClient.invalidateQueries({ queryKey: ['instances'] })
              setStoppedSave(true)
              return
            }
            setStoppedSave(false)
            onCancel()
          }}
        >
          {savePending
            ? i18nT('pages.settings.remoteCrewPanel.stop_waiting')
            : i18nT('pages.settings.remoteCrewPanel.cancel')}
        </Btn>
      </div>
    </div>
  )
}

const inputCls =
  // `disabled:` variants, not a conditional class: the pending-save freeze is
  // applied by the ancestor <fieldset disabled>, which the class string never
  // sees — only the native :disabled pseudo-class observes it. The cue is a
  // different fill plus a dashed border, not opacity: 60% opacity on
  // bg-elevated over --bg is nearly invisible in the dark theme, and the
  // dashed border reads even where the two fills are close.
  'bg-bg-elevated border border-border rounded-md px-3 py-2 text-text text-sm outline-hidden focus-ring disabled:bg-bg-hover disabled:text-muted disabled:border-dashed disabled:cursor-not-allowed'
// A frozen field must LOOK frozen: identical styling invites the user to click in,
// type, and discover only from the note below the grid that nothing landed.
const readOnlyCls = `${inputCls} opacity-60 cursor-not-allowed`

export function InstanceFormFields({
  idPrefix,
  form,
  lockTransport = false,
}: {
  idPrefix: string
  form: InstanceFormState
  /** Render the machine-identity fields read-only (see EditInstanceForm). */
  lockTransport?: boolean
}) {
  const { values, set, isSsm, isFargate, ssmFields, portValid, ttlValid } = form
  // Machine-identity fields freeze when the caller locks the transport.
  const identityFrozen = lockTransport
  // The ssh transport needs the OpenSSH client on PATH when the gateway runs on
  // native Windows (docs/guides/windows-install.md). It stays selectable, because
  // a host whose OpenSSH client is on PATH can connect, but the list and the hint
  // say so up front instead of only after a failed connect.
  const sshUnsupported = useGatewayPlatform() === 'windows'
  const sshUnsupportedLabel = i18nT('pages.settings.instancesPanel.ssh_tunnel_not_supported_windows')
  const onMethodChange = (v: string) => {
    const method = v as InstanceFormValues['method']
    set('method', method)
    // A port still following the transport default follows the new transport;
    // a port the user typed stays put.
    if (values.remotePortAuto) {
      set(
        'remotePort',
        method === 'fargate' ? DEFAULT_FARGATE_REMOTE_PORT : DEFAULT_REMOTE_PORT,
      )
    }
  }
  return (
    <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
      <label htmlFor={`${idPrefix}-name`} className="flex flex-col gap-1 text-[13px] text-muted">
        {i18nT('pages.settings.instancesPanel.name')}
        <input id={`${idPrefix}-name`} aria-label={i18nT('pages.settings.instancesPanel.name')} className={inputCls} value={values.name} onChange={e => set('name', e.target.value)} placeholder={i18nT('pages.settings.instancesPanel.remote_host_1')} required aria-required="true" aria-describedby={values.name.trim() ? undefined : `${idPrefix}-name-hint`} />
        {/* The placeholder looks like a value, so an empty Name has to say it is
            why the submit button stays disabled. */}
        {!values.name.trim() && (
          <span id={`${idPrefix}-name-hint`} className="text-[12px] text-muted leading-snug">
            {i18nT('pages.settings.instancesPanel.name_required_hint')}
          </span>
        )}
      </label>
      {/* Not a <label>: SimpleSelect renders a button, so `htmlFor` would point
          at no form control. The caption text stays put and the accessible name
          moves to the trigger's aria-label (same key). */}
      <div className="flex flex-col gap-1 text-[13px] text-muted">
        <span className="inline-flex items-center gap-1.5">
          {i18nT('pages.settings.instancesPanel.connection_method')}
          <InfoTip
            placement="top"
            text={isFargate
              ? i18nT('pages.settings.instancesPanel.fargate_method_hint')
              : isSsm
                ? i18nT('pages.settings.instancesPanel.tunnels_via_aws_ssm_start_session_no_inbound_ssh')
                : i18nT('pages.settings.instancesPanel.opens_ssh_n_l_to_the_host_requires_non_interacti')}
          />
        </span>
        <SimpleSelect
          options={['ssh', 'ssm', 'fargate']}
          optionLabels={[
            i18nT('pages.settings.instancesPanel.ssh_tunnel'),
            i18nT('pages.settings.instancesPanel.aws_ssm_session_manager'),
            i18nT('pages.settings.instancesPanel.aws_fargate_task'),
          ]}
          optionBadges={sshUnsupported ? [{ label: sshUnsupportedLabel, source: 'warning' }, undefined, undefined] : undefined}
          value={values.method}
          onChange={onMethodChange}
          aria-label={i18nT('pages.settings.instancesPanel.connection_method')}
          disabled={identityFrozen}
        />
        {/* A warning, so it stays on the page: the tip beside the caption says how the method works. */}
        {!isFargate && !isSsm && sshUnsupported && (
          <span className="text-[12px] text-muted leading-snug">
            {i18nT('pages.settings.instancesPanel.ssh_tunnel_not_supported_windows_hint')}
          </span>
        )}
      </div>
      {ssmFields ? (
        <>
          {/* A div, not a <label>: the tip's button must not sit inside the label. */}
          <div className="flex flex-col gap-1 text-[13px] text-muted">
            <span className="inline-flex items-center gap-1.5">
              <label htmlFor={`${idPrefix}-ssm-target`}>
                {isFargate
                  ? i18nT('pages.settings.instancesPanel.ecs_task_target')
                  : i18nT('pages.settings.instancesPanel.ssm_target_instance_id')}
              </label>
              <InfoTip
                placement="top"
                text={isFargate
                  ? i18nT('pages.settings.instancesPanel.ecs_task_target_hint')
                  : i18nT('pages.settings.instancesPanel.ec2_instance_id_i_or_ssm_managed_instance_id_mi')}
              />
            </span>
            <input
              id={`${idPrefix}-ssm-target`}
              aria-label={
                isFargate
                  ? i18nT('pages.settings.instancesPanel.ecs_task_target')
                  : i18nT('pages.settings.instancesPanel.ssm_target_instance_id')
              }
              className={identityFrozen ? readOnlyCls : inputCls}
              aria-readonly={identityFrozen || undefined}
              value={values.ssmTarget}
              onChange={e => set('ssmTarget', e.target.value)}
              placeholder={isFargate ? ECS_TARGET_EXAMPLE : SSM_TARGET_EXAMPLE}
              readOnly={identityFrozen}
            />
          </div>
          <label htmlFor={`${idPrefix}-aws-profile`} className="flex flex-col gap-1 text-[13px] text-muted">
            {i18nT('pages.settings.instancesPanel.aws_profile')} <span className="text-muted-strong">{i18nT('pages.settings.instancesPanel.optional')}</span>
            <input id={`${idPrefix}-aws-profile`} aria-label={i18nT('pages.settings.instancesPanel.aws_profile')} className={identityFrozen ? readOnlyCls : inputCls} aria-readonly={identityFrozen || undefined} value={values.awsProfile} onChange={e => set('awsProfile', e.target.value)} placeholder={i18nT('pages.settings.instancesPanel.default_credential_chain')} readOnly={identityFrozen} />
          </label>
          <label htmlFor={`${idPrefix}-aws-region`} className="flex flex-col gap-1 text-[13px] text-muted">
            {i18nT('pages.settings.instancesPanel.aws_region')} <span className="text-muted-strong">{i18nT('pages.settings.instancesPanel.optional')}</span>
            <input id={`${idPrefix}-aws-region`} aria-label={i18nT('pages.settings.instancesPanel.aws_region')} className={identityFrozen ? readOnlyCls : inputCls} aria-readonly={identityFrozen || undefined} value={values.awsRegion} onChange={e => set('awsRegion', e.target.value)} placeholder={i18nT('pages.settings.remoteCrewPanel.region_placeholder')} readOnly={identityFrozen} />
          </label>
          {isSsm ? (
            <div className="flex flex-col gap-1 text-[13px] text-muted">
              <span className="inline-flex items-center gap-1.5">
                <label htmlFor={`${idPrefix}-ssm-run-as`}>{i18nT('pages.settings.instancesPanel.remote_user')} <span className="text-muted-strong">{i18nT('pages.settings.instancesPanel.optional')}</span></label>
                <InfoTip placement="top" text={i18nT('pages.settings.instancesPanel.the_user_the_remote_gateway_runs_as_sudo_u_for_s')} />
              </span>
              <input id={`${idPrefix}-ssm-run-as`} aria-label={i18nT('pages.settings.instancesPanel.remote_user')} className={inputCls} value={values.ssmRunAs} onChange={e => set('ssmRunAs', e.target.value)} placeholder="ec2-user" />
            </div>
          ) : null}
        </>
      ) : (
        <div className="flex flex-col gap-1 text-[13px] text-muted">
          <span className="inline-flex items-center gap-1.5">
            <label htmlFor={`${idPrefix}-ssh-host`}>{i18nT('pages.settings.instancesPanel.ssh_host_alias')}</label>
            <InfoTip placement="top" text={i18nT('pages.settings.instancesPanel.ssh_host_alias_hint')} />
          </span>
          <input id={`${idPrefix}-ssh-host`} aria-label={i18nT('pages.settings.instancesPanel.ssh_host_alias')} className={inputCls} value={values.sshHost} onChange={e => set('sshHost', e.target.value)} placeholder={i18nT('pages.settings.instancesPanel.host_1_alias')} />
        </div>
      )}
      <div className="flex flex-col gap-1 text-[13px] text-muted">
        <span className="inline-flex items-center gap-1.5">
          <label htmlFor={`${idPrefix}-remote-port`}>{i18nT('pages.settings.instancesPanel.remote_port')}</label>
          <InfoTip
            placement="top"
            text={isFargate
              ? i18nT('pages.settings.instancesPanel.front_port_hint', { port: DEFAULT_FARGATE_REMOTE_PORT })
              : i18nT('pages.settings.instancesPanel.must_match_the_port_the_remote_gateway_serves_on')}
          />
        </span>
        <input
          id={`${idPrefix}-remote-port`}
          aria-label={i18nT('pages.settings.instancesPanel.remote_port')}
          className={inputCls}
          value={values.remotePort}
          onChange={e => {
            set('remotePort', e.target.value)
            set('remotePortAuto', false)
          }}
          placeholder={isFargate ? DEFAULT_FARGATE_REMOTE_PORT : DEFAULT_REMOTE_PORT}
          inputMode="numeric"
        />
        {!portValid ? (
          <span className="text-[12px] text-danger leading-snug">
            {i18nT('pages.settings.remoteCrewPanel.port_must_be_in_range')}
          </span>
        ) : null}
      </div>
      {/* A fargate forward mints no token and runs no kirocrew binary, so the
          token TTL and the remote path have nothing to configure there. */}
      {isFargate ? null : (
      <label htmlFor={`${idPrefix}-ttl`} className="flex flex-col gap-1 text-[13px] text-muted">
        {i18nT('pages.settings.instancesPanel.token_ttl')}
        {/* The placeholder is DEFAULT_TTL, a machine value the field parses, so it
            is data to the render-time i18n scan rather than untranslated prose. */}
        <input id={`${idPrefix}-ttl`} aria-label={i18nT('pages.settings.instancesPanel.token_ttl')} className={inputCls} value={values.ttl} onChange={e => set('ttl', e.target.value)} placeholder={DEFAULT_TTL} data-i18n-opaque="" />
        {!ttlValid ? (
          <span className="text-[12px] text-danger leading-snug">
            {i18nT('pages.settings.remoteCrewPanel.ttl_must_be_hours_or_minutes')}
          </span>
        ) : null}
      </label>
      )}
      {isFargate ? null : (
      <label htmlFor={`${idPrefix}-remote-bin`} className="flex flex-col gap-1 text-[13px] text-muted sm:col-span-2">
        {i18nT('pages.settings.instancesPanel.remote_kirocrew_path')} <span className="text-muted-strong">{i18nT('pages.settings.instancesPanel.optional')}</span>
        <input
          id={`${idPrefix}-remote-bin`}
          aria-label={i18nT('pages.settings.instancesPanel.remote_kirocrew_path')}
          className={inputCls}
          value={values.remoteBin}
          onChange={e => set('remoteBin', e.target.value)}
          placeholder={i18nT('pages.settings.instancesPanel.home_you_local_bin_kirocrew_leave_blank_for_stan')}
        />
        <span className="text-[12px] text-muted leading-snug">
          <Trans
            i18nKey="pages.settings.instancesPanel.only_needed_if_installed_non_standard"
            components={{
              bin: <code className="text-text">{i18nT('pages.settings.instancesPanel.kirocrew')}</code>,
              cmd: <code className="text-text">{i18nT('pages.settings.instancesPanel.command_v_kirocrew')}</code>,
              path: <code className="text-text">{i18nT('pages.settings.instancesPanel.local_bin_kirocrew')}</code>,
              tilde: <code className="text-text">~</code>,
            }}
          />
        </span>
      </label>
      )}
    </div>
  )
}
