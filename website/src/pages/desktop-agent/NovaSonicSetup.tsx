import { useId, useRef, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { ExternalLink, ShieldCheck } from 'lucide-react'
import AwsConsentGate from '../../components/AwsConsentGate'
import ErrorNotice from '../../components/ErrorNotice'
import { SettingsInput, SettingsSelect } from '../../components/settings'
import { Btn } from '../../components/ui'
import { api, type AwsConsentStatus } from '../../api/client'
import { useOwnerOnlyAction } from '../../hooks/sharedCrew/useOwnerOnlyAction'
import { i18nT } from '../../i18n/t'

/** Core's own duplex voice provider (`speech_providers.DUPLEX_BUILTIN`). */
export const NOVA_SONIC = 'amazon-nova-sonic'
const SERVICE = 'bedrock-voice'
/** The regions that have the model (`duplex_nova.REGIONS`); any other gives no answer. */
const REGIONS = ['us-east-1', 'us-west-2', 'eu-north-1', 'ap-northeast-1']
/** Where the guide says how to get a profile with the permission. */
const PROFILE_GUIDE = 'https://github.com/kirodotdev/KiroCrew/blob/main/src/kiro_crew/docs/computer-use.md#an-aws-profile-for-amazon-nova-sonic'

/** What the owner confirmed for it. With no target named, the gateway answers for the confirmed
 *  one, or for the profile to start from. */
export function useNovaConsent(enabled: boolean) {
  const queryClient = useQueryClient()
  return useQuery<AwsConsentStatus>({
    queryKey: ['awsConsent', SERVICE],
    queryFn: async () => {
      const status = await api.awsConsent(SERVICE)
      // There is one confirmation, so with none no profile that was looked up before has one.
      if (!status.granted) queryClient.setQueriesData<AwsConsentStatus>({ queryKey: ['awsConsent', SERVICE] }, old => old && { ...old, granted: false, grant: null })
      // The gate shows this very answer. That the account changed is said once, and stays until it is confirmed.
      queryClient.setQueryData<AwsConsentStatus>(['awsConsent', SERVICE, status.profile, status.region], old => (
        { ...status, revokedOnAccountChange: status.revokedOnAccountChange || (!status.granted && !!old?.revokedOnAccountChange && old.account === status.account) }))
      return status
    },
    enabled,
    // A start of a conversation can take the confirmation away, and that is in another window.
    staleTime: 0,
    refetchOnWindowFocus: true,
  })
}

/** The confirmed account in one word while it is on, and a way to forget it while it is off, beside
 *  the last four digits of its number: enough to tell which, also in a picture somebody shares. */
function Confirmed({ on, account }: { on: boolean; account: string }) {
  const which = useId()
  const queryClient = useQueryClient()
  const held = useOwnerOnlyAction('owner_credentials.consent')
  const forget = useMutation({
    mutationFn: () => api.revokeAwsConsent(SERVICE),
    // At once, before the reads that follow: each asks AWS, which takes seconds.
    onSuccess: () => queryClient.setQueriesData<AwsConsentStatus>({ queryKey: ['awsConsent', SERVICE] }, old => old && { ...old, granted: false, grant: null }),
    onSettled: () => queryClient.invalidateQueries({ queryKey: ['awsConsent', SERVICE] }),
  })
  if (on) {
    return (
      <div className="flex items-center gap-1.5 py-1 text-[12px]" data-testid="nova-sonic-ready">
        <ShieldCheck size={13} className="shrink-0 text-ok-text" aria-hidden="true" />
        <span className="text-muted">{i18nT('components.awsConsentGate.aws_account')}</span>
        <span className="text-ok-text">{i18nT('desktopAgent.card.live_voice_ready')}</span>
      </div>
    )
  }
  return (
    <div className="flex flex-wrap items-center gap-2 py-1">
      {account && (
        <span id={which} className="text-[12px] text-muted" data-testid="nova-sonic-account">
          {i18nT('components.awsConsentGate.aws_account')} <span className="font-mono">…{account.slice(-4)}</span>
        </span>
      )}
      <Btn onClick={() => forget.mutate()} disabled={held || forget.isPending} busy={forget.isPending} aria-describedby={account ? which : undefined} data-testid="nova-sonic-forget">
        {i18nT('desktopAgent.card.nova_sonic_forget')}
      </Btn>
      <ErrorNotice variant="inline" message={forget.isError ? i18nT('components.awsConsentGate.withdraw_failed') : null} testId="nova-sonic-forget-error" className="min-w-0" />
    </div>
  )
}

/** The AWS profile and region it runs in, and the owner's confirmation of that account, asked once
 *  when it is turned on. Both are kept in the confirmation alone, so there is nothing to save
 *  before it. The one press also turns it on (*onConfirmed*). After that the account shows only
 *  while something is to be repaired. */
export default function NovaSonicSetup({ status, on, onConfirm, onConfirmed }: { status: AwsConsentStatus; on: boolean; onConfirm: () => number; onConfirmed: (choice?: number) => void }) {
  const why = useId()
  const [draft, setDraft] = useState<string | null>(null)
  const [named, setNamed] = useState<string | null>(null)
  const [picked, setPicked] = useState<string | null>(null)
  // Once withdrawn, the fields keep what was confirmed, not what a new setup would start from.
  const last = useRef<AwsConsentStatus | null>(null)
  if (status.granted || status.revokedOnAccountChange) last.current = status
  const from = last.current ?? status
  const profile = named ?? from.profile
  const region = picked ?? from.region
  if (status.granted) {
    // AWS can not name the account now: the receipt says why, with the account and a Retry.
    const repair = !status.identityResolved && !!status.identityDetail
    return (
      <>
        {repair && <AwsConsentGate service={SERVICE} compact withdrawable={false} target={{ profile: status.profile, region: status.region }} />}
        {!(repair && on) && <Confirmed on={on} account={status.grant?.account ?? ''} />}
      </>
    )
  }
  const typed = draft ?? profile
  return (
    <div data-testid="nova-sonic-setup">
      {/* no-config-key: kept in the owner's AWS confirmation, not a config path */}
      <SettingsInput label={i18nT('pages.settings.instancesPanel.aws_profile')} value={typed} onChange={setDraft} onBlur={() => setNamed(typed.trim())} after={(
        // Under the field, not in a tip: who has no profile cannot go on without it.
        <div className="mt-1 text-[12px] text-muted">
          {i18nT('desktopAgent.card.nova_sonic_profile_hint')}{' '}
          <a href={PROFILE_GUIDE} target="_blank" rel="noopener noreferrer" className="inline-flex items-center gap-1 text-accent hover:underline">
            {i18nT('desktopAgent.card.nova_sonic_profile_guide')} <ExternalLink size={12} aria-hidden="true" />
          </a>
        </div>
      )} />
      <SettingsSelect label={i18nT('pages.settings.instancesPanel.aws_region')} value={region} options={REGIONS} onChange={setPicked} />
      {/* The one place that says where the voice goes: what the person confirms. */}
      <p className="m-0 pt-1 text-[12px] text-text" data-testid="nova-sonic-consent">{i18nT('desktopAgent.card.nova_sonic_consent')}</p>
      {typed.trim() ? (
        <AwsConsentGate service={SERVICE} compact target={{ profile, region }} targetPending={typed.trim() !== profile} onConfirm={onConfirm} onConfirmed={onConfirmed} />
      ) : (
        // No name, so there is no account to ask AWS about: only the next step, and what it waits for.
        <div className="flex flex-wrap items-center justify-end gap-x-3 gap-y-2 py-2.5">
          <span id={why} className="text-[12px] text-muted">{i18nT('desktopAgent.card.nova_sonic_profile_first')}</span>
          <Btn primary disabled aria-describedby={why}>{i18nT('components.awsConsentGate.confirm_button')}</Btn>
        </div>
      )}
    </div>
  )
}
