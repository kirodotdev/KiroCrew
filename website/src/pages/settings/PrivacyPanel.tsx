import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { api, ApiError } from '../../api/client'
import { SettingsCard, SettingsSection, SettingsToggle } from '../../components/settings'
import ErrorNotice from '../../components/ErrorNotice'
import {
  PrivacyCommandList,
  PrivacyDisclosureSections,
  TelemetryToggle,
} from '../../components/PrivacyDisclosure'
import { isKiroTelemetryRow } from '../../components/privacyNotice'
import { i18nT } from '../../i18n/t'
import { fmtList } from '../../i18n/format'
import { useViewerIsNotOwner } from '../../hooks/sharedCrew/useSharedCrew'

/** GET /api/telemetry/collection */
interface CollectionStatus {
  /** EFFECTIVE state — `KIROCREW_TELEMETRY` can override the stored flag. */
  enabled: boolean
  env_pinned?: boolean
  env_var?: string
  /** A `config.local.json` entry would make a successful write snap back. */
  overlay_override?: boolean
  /** An OTLP destination is configured, so enabling here would also export. */
  otlp_configured?: boolean
  /** A configured destination is sent to only after an explicit opt-in to recording. */
  export_permitted?: boolean
  /** Turning recording on is refused (409): it would also export to an operator's destination. */
  enable_refused?: boolean
  /** Each of those destinations by name (never its URL), in export order. */
  otlp_destinations?: OtlpDestinationRow[]
  metrics_dir?: string
}

/** One row of `otlp_destinations`. `locked`: the build ships it and config cannot turn it off. */
interface OtlpDestinationRow {
  name: string
  source?: string
  locked?: boolean
}

/**
 * One destination's label. The legacy single-endpoint setting has no name of its
 * own (the server reports its config key), so it reads as the person's collector.
 * A locked one says the switch stops it only while recording is on: while it is
 * off, nothing is being sent to stop.
 */
function destinationLabel(row: OtlpDestinationRow, recording: boolean): string {
  const name = row.source === 'otlp_endpoint'
    ? i18nT('pages.settings.privacyPanel.recordMetricsEgressLegacyName')
    : row.name
  if (!row.locked) return name
  return recording
    ? i18nT('pages.settings.privacyPanel.recordMetricsEgressLockedName', { name })
    : i18nT('pages.settings.privacyPanel.recordMetricsEgressLockedNameOff', { name })
}

/** The destination names as one line. */
function destinationNames(rows: OtlpDestinationRow[], recording: boolean): string {
  return fmtList(rows.map(row => destinationLabel(row, recording)))
}

/**
 * The local metric-collection switch.
 *
 * Lives here rather than on the Telemetry panel it feeds for two reasons: this is
 * where the user already comes to decide what gets collected, and only settings
 * rendered in a `pages/settings/*` panel are picked up by the settings-registry
 * extractor — which is what lets `<SettingRef configKey="telemetry.enabled" />`
 * resolve to a deep link into this control instead of a copyable CLI command.
 *
 * The write takes effect immediately: the PATCH route drops the process's
 * memoized metrics recorder, so the next metric call site rebuilds one from the
 * value just written. When the env var or a config overlay is what decides, the
 * switch disables itself and says so rather than offering a write that cannot
 * hold.
 */
/** The note that the switches are the Crew owner's, shown to a teammate. */
const OWNER_ONLY_NOTE_ID = 'privacy-owner-only-note'

/** A 409 from the config route is the egress refusal, not a transient failure. */
function isEgressRefusal(err: unknown): boolean {
  return err instanceof ApiError && err.status === 409
}

function MetricRecordingToggle({ ownerOnly }: { ownerOnly: boolean }) {
  const qc = useQueryClient()
  const statusQ = useQuery<CollectionStatus>({
    queryKey: ['telemetryCollection'],
    queryFn: () => api.collectionStatus(),
  })
  const enabled = statusQ.data?.enabled ?? false
  // Three independent reasons the config file is not what decides. Each disables
  // the switch, because offering a write that cannot hold is worse than no switch.
  const envPinned = !!statusQ.data?.env_pinned
  const overlayPinned = !!statusQ.data?.overlay_override
  const otlpConfigured = !!statusQ.data?.otlp_configured
  // While recording is off, turning it on (in config.json, as the note says)
  // would start export, so describe it as exporting. While it is on, export
  // still waits for an explicit opt-in. Absent reads as permitted: a disclosure
  // errs toward "sent".
  const destinations = statusQ.data?.otlp_destinations ?? []
  // The build's Kiro telemetry destination needs no opt-in: recording on sends to
  // it. Every other destination still waits for one (`export_permitted`), so the
  // two are disclosed apart. An empty list (posture unknown) counts as other.
  const kiroListed = destinations.some(isKiroTelemetryRow)
  const otherListed = destinations.length === 0 || destinations.some(row => !isKiroTelemetryRow(row))
  const otherExporting = otherListed && (!enabled || statusQ.data?.export_permitted !== false)
  const otlpExporting = otlpConfigured && (otherExporting || kiroListed)
  // A configured egress endpoint pins the ENABLE direction only. Turning recording
  // OFF is exactly what a user on such a host most needs — the config route allows
  // it for that reason — so disabling the whole control here would strand them with
  // export running and no way to stop it.
  // The build's own Kiro telemetry destination does not pin it: the privacy
  // notice names it, so the server accepts the write (`enable_refused`).
  const enableRefused = statusQ.data?.enable_refused ?? otlpConfigured
  const pinned = envPinned || overlayPinned || (enableRefused && !enabled)
  // Two independent notes, not one priority chain: a pin reason and the egress
  // fact answer different questions ("why can't I change this" vs "where do my
  // metrics go"), and collapsing them let an env pin hide the fact that metrics
  // leave the machine. The switch points at both — a disabled control whose
  // explanation is not associated with it announces no reason at all.
  const PIN_NOTE_ID = 'record-metrics-pin-note'
  const EGRESS_NOTE_ID = 'record-metrics-egress-note'
  const showPinNote = envPinned || overlayPinned
  const describedBy =
    [
      ownerOnly ? OWNER_ONLY_NOTE_ID : '',
      showPinNote ? PIN_NOTE_ID : '',
      otlpConfigured ? EGRESS_NOTE_ID : '',
    ]
      .filter(Boolean)
      .join(' ') || undefined

  const mut = useMutation({
    mutationFn: (value: boolean) => api.patchConfig('telemetry.enabled', value),
    onMutate: async (value: boolean) => {
      await qc.cancelQueries({ queryKey: ['telemetryCollection'] })
      const prev = qc.getQueryData<CollectionStatus>(['telemetryCollection'])
      qc.setQueryData<CollectionStatus>(['telemetryCollection'], old => ({ ...(old ?? {}), enabled: value }))
      return { prev }
    },
    onError: (_err, _value, ctx) => {
      if (ctx?.prev) qc.setQueryData(['telemetryCollection'], ctx.prev)
    },
    // Refetch rather than trusting the optimistic value: the server owns the
    // effective verdict, and only it knows whether an overlay shadowed the write.
    onSettled: () => {
      qc.invalidateQueries({ queryKey: ['telemetryCollection'] })
      qc.invalidateQueries({ queryKey: ['kirocrewConfig'] })
    },
  })

  return (
    <div>
      <SettingsToggle
        label={i18nT('pages.settings.privacyPanel.recordMetricsLabel')}
        description={
          // Never claim locality on a host that exports: the description is the
          // full-weight line a skimming user reads before flipping the switch.
          otlpExporting
            ? i18nT('pages.settings.privacyPanel.recordMetricsDescriptionExporting')
            : i18nT('pages.settings.privacyPanel.recordMetricsDescription')
        }
        checked={enabled}
        onChange={v => mut.mutate(v)}
        // A failed status read must not offer a write against a value the
        // switch is only guessing at.
        disabled={statusQ.isLoading || statusQ.isError || mut.isPending || pinned || ownerOnly}
        configKey="telemetry.enabled"
        describedBy={describedBy}
      />
      {/* Load failure: nothing on this card is a draft, so the hand-off is on. */}
      {statusQ.isError && (
        <ErrorNotice
          variant="inline"
          className="mt-1"
          askAgent
          message={i18nT('pages.settings.privacyPanel.recordMetricsStatusUnavailable')}
        />
      )}
      {/* Nothing to lose: the switch rolls back to the server value on failure
          and this card holds no text draft, so the hand-off is on. */}
      {mut.isError && (
        <ErrorNotice
          variant="inline"
          className="mt-1"
          askAgent
          // A 409 is the egress refusal, and "try again" can never succeed against
          // it — name the actual reason instead.
          message={isEgressRefusal(mut.error)
            ? i18nT('pages.settings.privacyPanel.recordMetricsSaveRefusedEgress')
            : i18nT('pages.settings.privacyPanel.recordMetricsSaveFailed')}
        />
      )}
      {/* The egress fact carries body weight, not muted fine print: it contradicts
          the "on this machine" mental model and is a privacy decision. */}
      {otlpConfigured && (
        <p id={EGRESS_NOTE_ID} className="text-[13px] text-text mt-1">
          {/* Literal keys, one per state: a key assembled from a variable is what
              the dynamic-keys ratchet exists to stop, and it would make the string
              invisible to the key-reference gate. */}
          {enabled
            ? otherListed
              ? otherExporting
                ? i18nT('pages.settings.privacyPanel.recordMetricsEgressOn')
                : kiroListed
                  // Beside the Kiro line below: name only the user's own collectors.
                  ? i18nT('pages.settings.privacyPanel.recordMetricsEgressWaitingOwn')
                  : i18nT('pages.settings.privacyPanel.recordMetricsEgressWaiting')
              : i18nT('pages.settings.privacyPanel.recordMetricsEgressKiroOn')
            : enableRefused
              ? i18nT('pages.settings.privacyPanel.recordMetricsEgressOff')
              : i18nT('pages.settings.privacyPanel.recordMetricsEgressOffBuiltin')}
          {/* Beside a waiting collector of the user's own, the build's Kiro
              telemetry still gets metrics, so say that on its own line. */}
          {enabled && otherListed && !otherExporting && kiroListed && (
            <span className="block mt-1">
              {i18nT('pages.settings.privacyPanel.recordMetricsEgressKiroOn')}
            </span>
          )}
          {/* Every destination by name, so a build's own collector is named next
              to the operator's: the egress fact is incomplete without where. */}
          {destinations.length > 0 && (
            <span className="block mt-1">
              {i18nT('pages.settings.privacyPanel.recordMetricsEgressDestinations', {
                names: destinationNames(destinations, enabled),
              })}
            </span>
          )}
        </p>
      )}
      {/* The pin reason, strongest-first: the env var is resolved inside the
          collector, an overlay is merged before the collector ever reads it. */}
      {showPinNote && (
        <p id={PIN_NOTE_ID} className="text-[12px] text-muted mt-1">
          {envPinned
            ? i18nT('pages.settings.privacyPanel.recordMetricsEnvPinned', {
                envVar: statusQ.data?.env_var ?? 'KIROCREW_TELEMETRY',
              })
            : i18nT('pages.settings.privacyPanel.recordMetricsOverlayPinned')}
        </p>
      )}
    </div>
  )
}

/**
 * Settings > Privacy, laid out like Settings > Browser: the switches first, each
 * with one line saying what it does, then everything else under a collapsed
 * Details section (what is sent, what never is, what stays local, the command
 * line). No title of its own: the Settings shell renders the page title and
 * description (`privacyDisclosure.settingsLabel` / `settingsDescription`).
 *
 * The page explains the switches and offers the opt-out; it never asks for
 * consent or gates use of the application.
 */
export function PrivacyPanel() {
  // The same query the Record metrics switch reads (deduplicated by key), so the
  // Details section shows the Kiro telemetry row only on a build that lists it.
  const statusQ = useQuery<CollectionStatus>({
    queryKey: ['telemetryCollection'],
    queryFn: () => api.collectionStatus(),
  })
  const kiroTelemetry = (statusQ.data?.otlp_destinations ?? []).some(isKiroTelemetryRow)
  // The switches decide what the Crew's computer sends about its owner, so a
  // teammate reads them but changes neither (the config route refuses them too).
  const { notOwner } = useViewerIsNotOwner()
  return (
    <div aria-label={i18nT('privacyDisclosure.settingsLabel')}>
      <SettingsCard>
        {notOwner && (
          <p id={OWNER_ONLY_NOTE_ID} className="text-[13px] text-text m-0">
            {i18nT('pages.settings.privacyPanel.owner_only')}
          </p>
        )}
        <TelemetryToggle
          renderControl={({ checked, onChange, disabled }) => (
            <SettingsToggle
              label={i18nT('privacyDisclosure.toggleLabel')}
              description={i18nT('privacyDisclosure.toggleDescription')}
              checked={checked}
              onChange={onChange}
              disabled={disabled || notOwner}
              configKey="telemetry.beacon_enabled"
              describedBy={notOwner ? OWNER_ONLY_NOTE_ID : undefined}
            />
          )}
        />
        <MetricRecordingToggle ownerOnly={notOwner} />
      </SettingsCard>

      <SettingsSection title={i18nT('privacyDisclosure.detailsTitle')} collapsible>
        <SettingsCard>
          <PrivacyDisclosureSections shared={notOwner} kiroTelemetry={kiroTelemetry} />
          <PrivacyCommandList />
        </SettingsCard>
      </SettingsSection>
    </div>
  )
}
