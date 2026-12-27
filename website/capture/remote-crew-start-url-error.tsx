/**
 * Isolated capture entry for the Remote Crew launch form's sign-in section with
 * a company start URL Launch refuses: an http:// portal URL, said under the
 * field, beside the filled-in Identity Center region.
 *
 * Mounts the REAL LaunchFormCard against the real stylesheet, theme tokens and
 * English catalog, with stubbed props: no gateway is needed.
 *
 * Query string: ?theme=dark|light
 */
import { createRoot } from 'react-dom/client'
import { Provider } from 'react-redux'
import { QueryClient, QueryClientProvider, type UseQueryResult } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'

import { initI18n } from '../src/i18n'
import { store } from '../src/store'
import { LaunchFormCard } from '../src/pages/settings/RemoteCrewPanelSetupCards'
import type { CloudIdentity } from '../src/api/client/cloud'
import '../src/index.css'

initI18n('en')

const params = new URLSearchParams(location.search)
document.documentElement.setAttribute('data-theme', params.get('theme') === 'light' ? 'kiro-light' : 'kiro-dark')

const START_URL = 'http://example.awsapps.com/start'
const identityQuery = {
  data: {
    identity: { account_type: 'IamIdentityCenter', start_url: START_URL },
    suggested_target: { license: 'pro', start_url: START_URL, region: '' },
  },
  isPending: false,
  isError: false,
} as unknown as UseQueryResult<CloudIdentity>
const noop = () => undefined

createRoot(document.getElementById('root')!).render(
  <Provider store={store}>
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter initialEntries={['/settings/remote-crew']}>
        <div style={{ background: 'var(--bg)', color: 'var(--text)', padding: 24, minHeight: '100vh' }} data-capture-root>
          <div style={{ maxWidth: 860 }}>
            <LaunchFormCard
              profile="default" region="us-east-1" customType="" customTypeOffered={false} setCustomType={noop}
              sizeKey="balanced" setSizeKey={noop} showMoreSizes={false} setShowMoreSizes={noop}
              subnetId="" setSubnetId={noop} subnetErr={null} identityQuery={identityQuery} identityChosen
              identityUnknownCause={null} identityRadioShown identityMode="identity_center"
              identityStartUrl={START_URL} identityStartUrlProblem="not_https" identityRegion="us-east-1"
              identityRegionOk onIdentity={noop} launchBuiltin={noop} launchReady={false} alreadyLaunched={false}
              launching={false} setupRunning={false} launchFailed={false} launchFailedNothingCreated={false}
              launchFailedCrewListed={false} launchCancelled={false} identityResolving={false} identityUnknown={false}
              identityOk={false} regionOk blockingOk blockingCheck={undefined} signinOnLaunch setSigninOnLaunch={noop}
            />
          </div>
        </div>
      </MemoryRouter>
    </QueryClientProvider>
  </Provider>,
)
