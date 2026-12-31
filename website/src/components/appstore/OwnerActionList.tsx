import { ShieldCheck } from 'lucide-react'
import { i18nT } from '../../i18n/t'
import type { DeclaredOwnerAction, OwnerActionRisk } from './ownerActions'

const RISK_KEYS: Record<OwnerActionRisk, string> = {
  low: 'components.appstore.ownerActions.risk_low',
  high: 'components.appstore.ownerActions.risk_high',
  owner_types: 'components.appstore.ownerActions.risk_owner_types',
  no_question: 'components.appstore.ownerActions.risk_no_question',
}

/** Plain words for each core kind; an app's own kind, or a core kind this build does not
 * know, shows its id. */
const CORE_KIND_KEYS: Record<string, string> = {
  'host.attach': 'components.appstore.ownerActions.kind.host_attach',
  'host.check': 'components.appstore.ownerActions.kind.host_check',
  'host.detach': 'components.appstore.ownerActions.kind.host_detach',
  'host.forget': 'components.appstore.ownerActions.kind.host_forget',
  'host.sign_in_code': 'components.appstore.ownerActions.kind.host_sign_in_code',
  'host.attached_for_others': 'components.appstore.ownerActions.kind.host_attached_for_others',
  'pod_sign_in.set_mode': 'components.appstore.ownerActions.kind.pod_sign_in_set_mode',
  'pod_sign_in.set_key': 'components.appstore.ownerActions.kind.pod_sign_in_set_key',
  'pod_sign_in.remove_key': 'components.appstore.ownerActions.kind.pod_sign_in_remove_key',
  'gateway.restart': 'components.appstore.ownerActions.kind.gateway_restart',
  'gateway.cutover': 'components.appstore.ownerActions.kind.gateway_cutover',
}

function coreKindLabel(action: DeclaredOwnerAction): string {
  const key = action.performer === 'core' ? CORE_KIND_KEYS[action.kind] : undefined
  return key ? i18nT(key) : ''
}

/**
 * The owner actions an app's tools may ask you for: the install card lists the ones
 * installing approves, the app's page the ones an update holds back. Each row is the
 * plain words for a core kind (the id for an app's own kind, with core's words), and
 * who may answer it for you.
 */
export function OwnerActionList({ actions, testId }: { actions: DeclaredOwnerAction[]; testId: string }) {
  if (!actions.length) return null
  return (
    <div className="flex flex-col gap-1.5 rounded-lg border border-border bg-[color-mix(in_srgb,var(--card)_88%,transparent)] px-3.5 py-3" data-testid={testId}>
      <div className="flex items-center gap-2 font-semibold text-text">
        <ShieldCheck size={14} className="shrink-0" />
        <span>{i18nT('components.appstore.ownerActions.heading')}</span>
      </div>
      <ul className="flex flex-col gap-1">
        {actions.map(action => (
          <li key={action.kind} className="text-text leading-relaxed" data-testid={`${testId}-${action.kind}`}>
            {coreKindLabel(action)
              ? <span>{coreKindLabel(action)}</span>
              : <code className="bg-bg-elevated border border-border px-1.5 py-0.5 rounded text-[11px] text-text break-all">{action.kind}</code>}
            {action.words && <span> {action.words}</span>}
            <span className="text-muted"> · {i18nT(RISK_KEYS[action.risk])}</span>
          </li>
        ))}
      </ul>
    </div>
  )
}
