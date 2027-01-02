import SimpleSelect from './SimpleSelect'
import { APPROVAL_SEGMENTS } from './ApprovalModePicker'
import { useAppSelector } from '../store'
import { i18nT } from '../i18n/t'
import { GuideTrustRootRegion } from '../guide/trustRoot'
import { OwnerOnlyNotice } from './OwnerOnly'
import RoutineStart from './RoutineStart'

/** A job's approval modes, as the chat picker names them, in its order.
 *
 *  `value` is the job's STORED `approval_mode`: `''` is Normal (what every job
 *  without a mode always ran as), `trust_reads` is Reads and `auto` is Trust (the
 *  stored spelling of a job's Trust), so a job saved before keeps its mode.
 *  Approve for me is listed and never pickable: KAS approves on a person's behalf
 *  only while that person is at the dashboard, and a scheduled run has nobody
 *  there. YOLO is not a job mode. */
const JOB_MODES = [
  // Listed as `normal` so the closed field draws it like the others; stored as ''.
  { value: 'normal', segment: 'normal', policy: 'normal' },
  { value: 'trust_reads', segment: 'trust_reads', policy: 'trust_reads' },
  { value: 'approve_for_me', segment: 'approve_for_me', policy: 'approve_for_me' },
  { value: 'auto', segment: 'trust', policy: 'trust' },
] as const

function modeLabel(segment: (typeof JOB_MODES)[number]['segment']): string {
  switch (segment) {
    case 'trust_reads': return i18nT('components.approvalModePicker.reads_label')
    case 'approve_for_me': return i18nT('components.approvalModePicker.approve_for_me_label')
    case 'trust': return i18nT('components.approvalModePicker.trust_label')
    case 'normal':
    default: return i18nT('components.approvalModePicker.normal_label')
  }
}

function modeDesc(segment: (typeof JOB_MODES)[number]['segment'], botTrust?: boolean, botName = 'Bot'): string {
  switch (segment) {
    case 'trust_reads': return i18nT('components.jobForm.approval_reads_desc')
    case 'approve_for_me': return i18nT('components.jobForm.approval_afm_unavailable')
    case 'trust': return i18nT('components.jobForm.approval_trust_desc')
    case 'normal':
    default:
      // An older gateway does not say: the text that covers both.
      if (botTrust === undefined) return i18nT('components.jobForm.approval_normal_desc')
      return botTrust
        ? i18nT('components.jobForm.approval_normal_bot_trust_desc', { bot: botName })
        : i18nT('components.jobForm.approval_normal_asks_desc')
  }
}

/** The chat picker's icon for *segment*, in the chat picker's colour. */
function segmentIcon(segment: (typeof JOB_MODES)[number]['segment']) {
  const found = APPROVAL_SEGMENTS.find(s => s.key === segment)
  return found ? <span className={found.color || undefined}>{found.icon}</span> : undefined
}

interface Props {
  value: string
  /** The job works in the owner's apps: it cannot be saved on Reads, and only the owner
   *  sets it on Trust. */
  routine?: boolean
  /** On Normal the job runs unasked on its Bot's Trust (`CronJob.bot_trust`). */
  botTrust?: boolean
  /** That Bot's name, where the page knows it. */
  botName?: string
  onChange: (value: string) => void
  style?: React.CSSProperties
}

export default function JobApprovalSelect(props: Props) {
  return (
    <RoutineStart job={{ works_in_apps: props.routine }}>
      {held => <>{held && <OwnerOnlyNotice />}<Select {...props} trustHeld={held} /></>}
    </RoutineStart>
  )
}

function Select({ value, onChange, routine, botTrust, botName, style, trustHeld = false }: Props & { trustHeld?: boolean }) {
  // The modes the `approval_modes` policy refuses, read as the chat picker reads
  // them, and treated the same way: hidden, except the job's own current mode,
  // which stays as a disabled row saying why. The server refuses a new pick of a
  // refused mode and withholds a stored one at run time.
  const policyDisabled = useAppSelector(s => s.dashboard.status?.disabled_approval_modes) ?? []
  const refused = (m: (typeof JOB_MODES)[number]) =>
    m.value !== 'normal' && m.value !== 'approve_for_me' && policyDisabled.includes(m.policy)
  const shown = value === '' ? 'normal' : value
  const rows = JOB_MODES.filter(m => (!refused(m) || m.value === shown) && !(routine && m.value === 'trust_reads'))
  const selected = rows.find(m => m.value === shown)
  // A trust root, as the chat picker is: no guide resolves or points at a grant.
  return (
    <GuideTrustRootRegion>
      <SimpleSelect
        aria-label={i18nT('components.jobForm.approval')}
        options={rows.map(m => m.value)}
        optionLabels={rows.map(m => modeLabel(m.segment))}
        optionIcons={rows.map(m => segmentIcon(m.segment))}
        optionSublines={rows.map(m =>
          refused(m) ? i18nT('components.approvalModePicker.mode_disabled_by_policy') : modeDesc(m.segment, botTrust, botName))}
        optionDisabled={rows.map(m => m.value === 'approve_for_me' || refused(m) || (trustHeld && m.value === 'auto'))}
        wrapSublines
        // The closed field names the mode on one line; the list carries the descriptions.
        triggerContent={selected && (
          <span className="flex min-w-0 items-center gap-2">
            <span aria-hidden="true" className="shrink-0">{segmentIcon(selected.segment)}</span>
            <span className="truncate">{modeLabel(selected.segment)}</span>
          </span>
        )}
        value={shown}
        onChange={v => onChange(v === 'normal' ? '' : v)}
        style={style}
      />
    </GuideTrustRootRegion>
  )
}
