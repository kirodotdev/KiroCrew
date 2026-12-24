// The Kiro Crew Server's portal: the dashboard's own providers,
// theme, i18n and components, mounted over the Kiro Crew Server's REST API
// instead of a gateway's. Built by Vite as the `kirocrew-server` entry
// (kirocrew-server.html) and served at `/` by `kiro_crew.kirocrew_server.portal`.
import { StrictMode, startTransition } from 'react'
import { createRoot } from 'react-dom/client'
import { Provider } from 'react-redux'
import { BrowserRouter } from 'react-router-dom'
import { QueryClientProvider } from '@tanstack/react-query'
import { store } from '../store'
import { ThemeProvider } from '../hooks/useTheme'
import { LanguageProvider } from '../i18n/LanguageProvider'
import { ensureCatalog, i18next, initI18n } from '../i18n/lazy'
import { loadEnglishRest } from '../i18n/enRest'
import { DEFAULT_LANGUAGE } from '../i18n/languages'
import { AppMotionConfig } from '../AppMotionConfig'
import ErrorBoundary from '../components/ErrorBoundary'
import { NavigationLeaveGuardProvider } from '../components/NavigationLeaveGuard'
import { installScrollReveal } from '../lib/scrollReveal'
import { newPortalQueryClient } from './queryClient'
import { PortalApp } from './PortalApp'
import '../index.css'

initI18n()
// A build keeps in the first-load English only the keys the dashboard's first
// screen names (scripts/lib/enCatalogSplit.mjs walks from src/main.tsx, not this
// entry), so the portal's own English, every language's fallback, is in the rest.
const catalogReady = Promise.all([
  ensureCatalog(i18next.language).then(async (loaded) => {
    if (!loaded && i18next.language !== DEFAULT_LANGUAGE) await i18next.changeLanguage(DEFAULT_LANGUAGE)
  }),
  loadEnglishRest(),
])

// The portal is a set of pages, not the chat app: pinch-zoom stays on (WCAG
// 1.4.4), so the dashboard's page-zoom suppression is not installed here.
installScrollReveal()

const queryClient = newPortalQueryClient()

void catalogReady.then(() => {
  const root = createRoot(document.getElementById('root')!)
  startTransition(() => {
    root.render(
      <AppMotionConfig>
        <StrictMode>
          <ErrorBoundary root scope="kirocrew-server-portal">
            <QueryClientProvider client={queryClient}>
              <Provider store={store}>
                <LanguageProvider>
                  <ThemeProvider>
                    <NavigationLeaveGuardProvider>
                      <BrowserRouter>
                        <PortalApp />
                      </BrowserRouter>
                    </NavigationLeaveGuardProvider>
                  </ThemeProvider>
                </LanguageProvider>
              </Provider>
            </QueryClientProvider>
          </ErrorBoundary>
        </StrictMode>
      </AppMotionConfig>,
    )
  })
})
