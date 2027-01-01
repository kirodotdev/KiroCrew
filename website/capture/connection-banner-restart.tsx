/** Capture: the banner of a lost connection, after a restart that this tab asked for. */
import { createRoot } from 'react-dom/client'
import ConnectionBanner from '../src/components/ConnectionBanner'
import '../src/api/client'
import { noteTransportRejection } from '../src/api/transportHealth'
import { noteGatewayRestart } from '../src/lib/gatewayRestart'
import { initI18n } from '../src/i18n/all'
import '../src/index.css'

window.fetch = () => Promise.reject(new TypeError('Failed to fetch'))
initI18n('en')
noteGatewayRestart()
noteTransportRejection('/api/sessions', new TypeError('Failed to fetch'), Date.now())
createRoot(document.getElementById('root')!).render(
  <div data-capture-root className="min-h-screen bg-bg p-4 text-text"><ConnectionBanner covered={false} /></div>,
)
