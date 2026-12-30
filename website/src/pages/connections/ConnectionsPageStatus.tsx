/** The small pieces a card, the panel and the dialog share: the logo tile, the one
 *  status word with its dot, and what a connection may do at the provider. */
import type { ReactNode } from 'react'
import { useTranslation } from 'react-i18next'
import { Lock } from 'lucide-react'
import ProviderLogo, { PROVIDER_LOGO_SLUGS } from './ProviderLogo'
import type { StatusWord } from './connectionsPageView'

/** One name, one meaning. The meaning is the tooltip, so a card never explains
 *  itself. The keys are literal so the static tools find them. */
const STATUS: Record<StatusWord, { label: string; means: string; dot: string; tone: string }> = {
  ok: { label: 'pages.connectionsPage.status_ok', means: 'pages.connectionsPage.status_ok_means', dot: 'bg-ok', tone: 'text-ok-text' },
  signed: { label: 'pages.connectionsPage.status_signed', means: 'pages.connectionsPage.status_signed_means', dot: 'bg-ok', tone: 'text-ok-text' },
  signin: { label: 'pages.connectionsPage.status_signin', means: 'pages.connectionsPage.status_signin_means', dot: 'bg-warn', tone: 'text-warn-text' },
  noconn: { label: 'pages.connectionsPage.status_noconn', means: 'pages.connectionsPage.status_noconn_means', dot: 'bg-danger', tone: 'text-danger-text' },
  unchecked: { label: 'pages.connectionsPage.status_unchecked', means: 'pages.connectionsPage.status_unchecked_means', dot: 'border border-border-strong', tone: 'text-muted' },
  blocked: { label: 'pages.connectionsPage.status_blocked', means: 'pages.connectionsPage.status_blocked_means', dot: '', tone: 'text-muted' },
  off: { label: 'pages.connectionsPage.status_off', means: 'pages.connectionsPage.status_off_means', dot: 'bg-border-strong', tone: 'text-muted' },
  checking: { label: 'pages.connectionsPage.status_checking', means: 'pages.connectionsPage.status_checking_means', dot: 'bg-info animate-pulse motion-reduce:animate-none', tone: 'text-muted' },
}

/** The word carries the state, so the colour is never the only thing that tells
 *  two states apart. */
export function ConnectionStatusWord({ word }: { word: StatusWord }) {
  const { t } = useTranslation()
  const { label, means, dot, tone } = STATUS[word]
  return (
    <span data-testid="connection-status" data-status={word} title={t(means)} className={`inline-flex items-center gap-1.5 whitespace-nowrap text-[13px] ${tone}`}>
      {word === 'blocked'
        ? <Lock size={11} className="shrink-0" aria-hidden="true" />
        : <span aria-hidden="true" className={`h-2 w-2 shrink-0 rounded-full ${dot}`} />}
      {t(label)}
    </span>
  )
}

/** The brand mark in its tile, or the brand's first letter where we ship no mark.
 *  Asked of the module, not of the element: `<ProviderLogo/>` is a truthy element
 *  even for a slug it renders nothing for. */
export function ConnectionTile({ slug, name }: { slug: string; name: string }) {
  let mark: ReactNode
  if (PROVIDER_LOGO_SLUGS.includes(slug)) mark = <ProviderLogo slug={slug} size={18} />
  else {
    // A brand's initial, not prose: kept out of the render-time i18n scan.
    mark = <span className="text-[15px] font-bold" data-i18n-opaque="">{name.slice(0, 1)}</span>
  }
  return (
    <span aria-hidden="true" className="grid h-9 w-9 shrink-0 place-items-center rounded-lg border border-border bg-bg-elevated text-text-strong">
      {mark}
    </span>
  )
}
