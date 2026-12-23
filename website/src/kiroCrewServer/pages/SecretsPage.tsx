/** The person's own secrets: what their chats on this server's runners start with. */
import { ServerSecrets } from '../../components/serverSecrets/ServerSecrets'
import type { ServerSecretsApi } from '../../components/serverSecrets/model'
import { i18nT } from '../../i18n/t'
import { ART, PortalPageHeader } from '../art'
import { PortalApiError, portalApi } from '../api'
import { QK, errorText } from '../queries'

const calls: ServerSecretsApi = {
  list: () => portalApi.listSecrets(),
  create: secret => portalApi.createSecret(secret),
  update: (id, change) => portalApi.updateSecret(id, change),
  remove: id => portalApi.deleteSecret(id),
}

export function SecretsPage() {
  return (
    <div className="min-h-0 flex-1 overflow-y-auto pb-8" data-testid="secrets-page">
      <PortalPageHeader art={ART.secrets} title={i18nT('components.serverSecrets.title')} subtitle={i18nT('components.serverSecrets.subtitle')} />
      <div className="px-4 md:px-2">
        <ServerSecrets
          api={calls}
          queryKey={QK.secrets}
          heading={i18nT('components.serverSecrets.yours')}
          errorOf={err => ({
            code: err instanceof PortalApiError ? err.code : '',
            text: errorText(err, i18nT('components.serverSecrets.failed')),
          })}
        />
      </div>
    </div>
  )
}
