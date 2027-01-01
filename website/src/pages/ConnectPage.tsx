/**
 * `/connect/<provider>?n=<nonce>`: one provider's connect page.
 *
 * Opened by a `kirocrew://connect/...` link (website/electron/deep-link.js) or
 * typed into a browser. A typed address never went through the desktop
 * resolver, so the provider and the nonce are checked again here against the
 * same grammar. The nonce is taken from each link that arrives (a second link
 * can land while this page is mounted) and then dropped from the address bar,
 * so it does not stay in history or ride a same-origin Referer; the page body
 * gets it as a prop.
 *
 * The body is the provider's registered renderer (`connectRenderers.tsx`). With
 * no renderer the page says so; a registered provider whose link has no valid
 * nonce (a refresh after the nonce was dropped, or a malformed link) says the
 * link was used or is incomplete. A navigable route never renders blank.
 */
import { useEffect, useState } from 'react'
import { useLocation, useNavigate, useParams } from 'react-router-dom'
import { AlertTriangle } from 'lucide-react'
import { useTranslation } from 'react-i18next'
import { getConnectRenderer, isConnectNonce, isConnectProvider } from '../components/connectRenderers'

export default function ConnectPage() {
  const { t } = useTranslation()
  const { provider = '' } = useParams()
  const location = useLocation()
  const navigate = useNavigate()
  // The nonce in the address, or null once it has been dropped. Exactly one `n`.
  const fromAddress = location.search ? readNonce(location.search) : null
  const [kept, setKept] = useState({ provider, nonce: fromAddress ?? '' })
  if (fromAddress !== null && (kept.provider !== provider || kept.nonce !== fromAddress)) {
    setKept({ provider, nonce: fromAddress })
  }
  const nonce = fromAddress ?? (kept.provider === provider ? kept.nonce : '')

  useEffect(() => {
    if (location.search) navigate(location.pathname, { replace: true })
  }, [location.pathname, location.search, navigate])

  const renderer = isConnectProvider(provider) ? getConnectRenderer(provider) : undefined
  if (renderer && isConnectNonce(nonce)) {
    const Body = renderer.component
    return <Body key={`${provider}:${nonce}`} nonce={nonce} />
  }
  return (
    <div className="flex flex-col items-center justify-center h-full gap-4 text-center p-8">
      <div className="text-4xl"><AlertTriangle className="lucide-inline" /></div>
      <div className="text-sm text-muted max-w-md">{t(renderer ? 'pages.connectPage.link_used' : 'pages.connectPage.no_handler')}</div>
    </div>
  )
}

function readNonce(search: string): string {
  const values = new URLSearchParams(search).getAll('n')
  return values.length === 1 ? values[0] : ''
}
