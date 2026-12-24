/**
 * Connect your desktop: how a person points their Kiro Crew at this server,
 * with the server's address to copy. Shown while the person has no connected
 * desktop, or when they ask to connect another.
 */
import { useState } from 'react'
import { motion } from 'framer-motion'
import { Check, Copy, X } from 'lucide-react'
import ErrorNotice from '../../components/ErrorNotice'
import { Btn, IconButton } from '../../components/ui'
import { i18nT } from '../../i18n/t'
import { copyToClipboard } from '../../utils/clipboard'

export function useCopy(text: string) {
  const [state, setState] = useState<'idle' | 'copied' | 'failed'>('idle')
  const copy = async () => {
    const ok = await copyToClipboard(text)
    setState(ok ? 'copied' : 'failed')
    if (ok) window.setTimeout(() => setState('idle'), 1500)
  }
  return { state, copy }
}

export function ConnectPanel({ address, onClose }: { address: string; onClose?: () => void }) {
  const { state, copy } = useCopy(address)
  const steps = [
    i18nT('kiroCrewServer.home.connect_step_open'),
    i18nT('kiroCrewServer.home.connect_step_add', {
      settings: i18nT('kiroCrewServer.nav.settings'),
      section: `${i18nT('sessionEnvironments.title')} › ${i18nT('sessionEnvironments.kiroCrewServer')}`,
      button: i18nT('components.connectedServers.connect_button'),
    }),
    i18nT('kiroCrewServer.home.connect_step_allow'),
  ]
  return (
    <motion.section
      layout
      initial={{ opacity: 0, y: -6 }}
      animate={{ opacity: 1, y: 0 }}
      exit={{ opacity: 0, y: -6 }}
      className="relative mb-2 grid gap-6 rounded-xl border border-border bg-card p-5 md:grid-cols-[minmax(0,1.2fr)_minmax(0,1fr)] md:items-center md:p-6"
      aria-labelledby="connect-title"
      data-testid="home-connect"
    >
      {onClose && (
        <IconButton aria-label={i18nT('kiroCrewServer.common.dismiss')} onClick={onClose} className="absolute right-2 top-2 mc-touch-hit" data-testid="connect-close">
          <X size={14} />
        </IconButton>
      )}
      <div className="min-w-0">
        <h2 id="connect-title" className="m-0 text-[17px] font-semibold text-text-strong">{i18nT('kiroCrewServer.home.connect_title')}</h2>
        <ol className="m-0 mt-3 flex list-none flex-col gap-2 p-0">
          {steps.map((step, i) => (
            <li key={step} className="flex items-start gap-2.5 text-[13px] text-text">
              <span aria-hidden="true" className="inline-flex h-5 w-5 shrink-0 items-center justify-center rounded-full bg-accent-subtle text-[11px] font-bold text-accent">{i + 1}</span>
              <span>{step}</span>
            </li>
          ))}
        </ol>
        <div className="mt-4 flex flex-wrap gap-2">
          <Btn primary onClick={() => { void copy() }} className="mc-touch-hit" data-testid="connect-copy">
            {state === 'copied' ? <Check className="lucide-inline" aria-hidden="true" /> : <Copy className="lucide-inline" aria-hidden="true" />}
            {state === 'copied' ? i18nT('kiroCrewServer.home.copied') : i18nT('kiroCrewServer.home.copy_address')}
          </Btn>
        </div>
        {state === 'failed' && <ErrorNotice variant="inline" className="mt-2" message={i18nT('kiroCrewServer.home.copy_failed')} noHandoffReason="the portal runs no agent" />}
      </div>
      {/* What the desktop's connect dialog asks for, with this server's address in it. */}
      <div aria-hidden="true" className="hidden rounded-lg border border-border bg-bg p-4 md:block" data-testid="connect-preview">
        <div className="mb-3 flex gap-1.5">
          <span className="h-2 w-2 rounded-full bg-border" /><span className="h-2 w-2 rounded-full bg-border" /><span className="h-2 w-2 rounded-full bg-border" />
        </div>
        <div className="text-[12px] text-muted">{i18nT('components.connectedServers.address_label')}</div>
        <div className="mt-1.5 truncate rounded-md border border-accent px-2.5 py-1.5 font-mono text-[12px] text-text-strong">{address}</div>
        <div className="mt-3 flex justify-end">
          <span className="rounded-md bg-accent px-3 py-1 text-[12px] font-semibold text-accent-fg">{i18nT('components.connectedServers.connect')}</span>
        </div>
      </div>
    </motion.section>
  )
}
