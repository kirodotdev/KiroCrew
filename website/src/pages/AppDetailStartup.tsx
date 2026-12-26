import { useQuery } from '@tanstack/react-query'
import { useTranslation } from 'react-i18next'
import { api } from '../api/client'
import { Badge, Btn, Card, CardTitle } from '../components/ui'
import ErrorNotice from '../components/ErrorNotice'
import { CopyCommand } from '../components/agentHarness/CopyCommand'

/** Display only: startup approval stays in the owner CLI, outside this document. */
export default function AppDetailStartup({ name }: { name: string }) {
  const { t } = useTranslation()
  const { data: apps, error, refetch, isFetching } = useQuery({
    queryKey: ['apps'],
    queryFn: () => api.listApps(),
  })
  const startup = apps?.find(app => app.name === name)?.startup
  if (!startup && !error) return null

  // Plain app slugs work unchanged in POSIX shells, PowerShell and cmd.exe.
  const safeName = /^[a-zA-Z0-9][a-zA-Z0-9_-]*$/.test(name)
  const admitted = startup?.state === 'admitted'
  return (
    <Card className="mb-4" data-testid="app-startup">
      <CardTitle>{t('pages.appDetailStartup.title')}</CardTitle>
      <ErrorNotice message={error instanceof Error ? error.message : error ? String(error) : undefined} askAgent />
      {startup && (
        <div className="space-y-3 text-sm">
          <div role="status" className="flex flex-wrap items-center gap-2">
            <Badge variant={admitted ? 'ok' : startup.state === 'needs-approval' ? 'warn' : 'muted'}>
              {admitted ? t('pages.appDetailStartup.on') : startup.state === 'needs-approval'
                ? t('pages.appDetailStartup.needs_approval') : t('pages.appDetailStartup.denied')}
            </Badge>
            <code className="break-all" translate="no">{startup.entry}</code>
          </div>
          {startup.state === 'denied' && startup.reason && <p className="break-words">{startup.reason}</p>}
          {startup.state === 'denied' && <p className="break-words">{t('pages.appDetailStartup.denied_hint')}</p>}
          {!safeName && (startup.state === 'needs-approval' || startup.state === 'denied') && <p>{t('pages.appDetailStartup.unsafe_name_hint')}</p>}
          {startup.state === 'needs-approval' && <p>{t('pages.appDetailStartup.update_note')}</p>}
          {safeName && startup.state !== 'denied' && (
            <details>
              <summary className="cursor-pointer focus-ring">{admitted
                ? t('pages.appDetailStartup.withdraw') : t('pages.appDetailStartup.approve')}</summary>
              <p className="my-2 text-muted">{t('pages.appDetailStartup.terminal_hint')}</p>
              <CopyCommand>
                <code translate="no">kirocrew app startup {name}{admitted ? ' --revoke' : ''}</code>
              </CopyCommand>
            </details>
          )}
        </div>
      )}
      <Btn className="mt-3" disabled={isFetching} onClick={() => { void refetch() }}>
        {t('pages.appDetailStartup.check_again')}
      </Btn>
    </Card>
  )
}
