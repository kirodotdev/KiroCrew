/**
 * Home, where a signed-in person lands: whether their desktop is connected,
 * what runs for them on this server's runners, the sign-ins their agents run
 * with, the shared sessions and folders they are in, and the machines they can use. An
 * administrator also sees one line on the server, and the setup checklist on
 * a new server.
 */
import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { AnimatePresence } from 'framer-motion'
import { Check, Copy } from 'lucide-react'
import { Btn } from '../../components/ui'
import { i18nT } from '../../i18n/t'
import { safeGetItem, safeRemoveItem, safeSetItem } from '../../utils/safeStorage'
import { ART, PortalPageHeader } from '../art'
import { portalApi } from '../api'
import { QK, useServerInfo } from '../queries'
import type { Member } from '../types'
import { CapacityStrip } from '../home/CapacityStrip'
import { ConnectPanel, useCopy } from '../home/ConnectPanel'
import { DesktopsSection, isDesktop } from '../home/DesktopsSection'
import { SharedSections } from '../home/SharedSections'
import { RunningSection } from '../home/RunningSection'
import { ServerLine } from '../home/ServerLine'
import { FIRST_RUN_KEY } from './SetupPage'
import { SETUP_DISMISSED_KEY, SetupChecklist, useSetupSteps } from './SetupChecklist'

/** The setup checklist an administrator sees until every step is done or they dismiss it. */
function AdminSetup({ member }: { member: Member }) {
  const admin = member.role === 'admin'
  const [welcome, setWelcome] = useState(() => safeGetItem(FIRST_RUN_KEY) === '1')
  const [dismissed, setDismissed] = useState(() => safeGetItem(SETUP_DISMISSED_KEY) === '1')
  const steps = useSetupSteps(admin && !dismissed)
  const show = admin && !dismissed && steps !== null && steps.some(s => !s.done)
  const dismiss = () => {
    safeRemoveItem(FIRST_RUN_KEY)
    safeSetItem(SETUP_DISMISSED_KEY, '1')
    setWelcome(false)
    setDismissed(true)
  }
  return (
    <AnimatePresence>
      {show && steps && <SetupChecklist key="setup" steps={steps} celebrate={welcome} onDismiss={dismiss} />}
    </AnimatePresence>
  )
}

/** The server's address in the header, with a copy button. */
function AddressChip({ address }: { address: string }) {
  const { state, copy } = useCopy(address)
  const shown = address.replace(/^https?:\/\//, '')
  return (
    <Btn onClick={() => { void copy() }} className="mc-touch-hit max-w-[16rem] font-mono" title={address}
      aria-label={state === 'copied' ? i18nT('kiroCrewServer.home.copied') : i18nT('kiroCrewServer.home.copy_address')} data-testid="address-chip">
      <span className="min-w-0 truncate">{shown}</span>
      {state === 'copied' ? <Check className="lucide-inline shrink-0" aria-hidden="true" /> : <Copy className="lucide-inline shrink-0" aria-hidden="true" />}
    </Btn>
  )
}

export function HomePage({ member }: { member: Member }) {
  const info = useServerInfo()
  const pools = useQuery({ queryKey: QK.myPools, queryFn: portalApi.listCompute, refetchInterval: 15_000 })
  const leases = useQuery({ queryKey: QK.leases, queryFn: portalApi.listLeases, refetchInterval: 5_000 })
  const tokens = useQuery({ queryKey: QK.tokens, queryFn: portalApi.listTokens })
  const folders = useQuery({ queryKey: QK.folders, queryFn: portalApi.listFolders, refetchInterval: 15_000 })
  const [connectOpen, setConnectOpen] = useState(false)

  const address = info.data?.public_url || window.location.origin
  const desktops = (tokens.data ?? []).filter(isDesktop)
  const noDesktop = tokens.isSuccess && desktops.length === 0
  const poolNames = new Map((pools.data ?? []).map(p => [p.id, p.name]))
  const sharedByLease = new Map((folders.data ?? []).flatMap(f => (f.lease_id ? [[f.lease_id, f] as const] : [])))
  const now = Date.now() / 1000

  return (
    <div className="min-h-0 flex-1 overflow-y-auto pb-8" data-testid="home-page">
      <PortalPageHeader art={ART.machines} title={i18nT('kiroCrewServer.home.title')} actions={<AddressChip address={address} />} />
      <div className="px-4 md:px-6">
        <AdminSetup member={member} />
        {member.role === 'admin' && <ServerLine />}
        <AnimatePresence initial={false}>
          {(noDesktop || connectOpen) && (
            <ConnectPanel key="connect" address={address} onClose={noDesktop ? undefined : () => setConnectOpen(false)} />
          )}
        </AnimatePresence>
        <div className={noDesktop || connectOpen ? 'mt-6' : undefined}>
          <RunningSection leases={leases} poolNames={poolNames} sharedByLease={sharedByLease} />
        </div>
        <SharedSections shared={folders} />
        {desktops.length > 0 && <DesktopsSection desktops={desktops} now={now} onConnectAnother={() => setConnectOpen(true)} />}
        <CapacityStrip pools={pools} />
      </div>
    </div>
  )
}
