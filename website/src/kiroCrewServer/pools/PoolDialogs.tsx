/**
 * Adding runners to a pool that enrolls its own: mint a token for a machine (an
 * enrollment command) or for an autoscaler that reads the pool's demand.
 * `TokenResult`, a minted token's one showing, is also the last step of the pool
 * dialog (`PoolDialog`).
 */
import { useState } from 'react'
import { useMutation } from '@tanstack/react-query'
import { CopyCommand } from '../../components/agentHarness/CopyCommand'
import ErrorNotice from '../../components/ErrorNotice'
import StatusNotice from '../../components/StatusNotice'
import Modal from '../../components/Modal'
import SegmentedControl from '../../components/SegmentedControl'
import { SettingsField } from '../../components/settings'
import { Btn } from '../../components/ui'
import { i18nT } from '../../i18n/t'
import { portalApi } from '../api'
import { errorText } from '../queries'
import { when } from '../time'
import type { NewPoolToken, Pool, PoolTokenKind } from '../types'
import { sourceLabel } from './poolForm'

/** How to start a runner: in Docker (the runner image), or with the CLI on a machine. */
export function RunnerCommands({ docker, cli }: { docker?: string; cli: string }) {
  return (
    <>
      {docker && (
        <SettingsField /* no-config-key: a Kiro Crew Server record, not a gateway config path */ label={i18nT('kiroCrewServer.runners.docker_command')} hint={i18nT('kiroCrewServer.runners.docker_command_hint')}>
          <CopyCommand><code className="whitespace-pre" data-testid="runner-docker-command">{docker}</code></CopyCommand>
        </SettingsField>
      )}
      <SettingsField /* no-config-key: a Kiro Crew Server record, not a gateway config path */ label={i18nT('kiroCrewServer.runners.cli_command')} hint={i18nT('kiroCrewServer.runners.cli_command_hint')}>
        <CopyCommand><code data-testid="runner-cli-command">{cli}</code></CopyCommand>
      </SettingsField>
    </>
  )
}

/** A token just minted, with the commands that use it: its secret shows this once. */
export function TokenResult({ created }: { created: NewPoolToken }) {
  return (
    <div className="flex flex-col gap-3" data-testid="pool-token-created">
      {created.command ? (
        <RunnerCommands docker={created.docker_command} cli={created.command} />
      ) : (
        <>
          <SettingsField /* no-config-key: a Kiro Crew Server record, not a gateway config path */ label={i18nT('kiroCrewServer.pools.scale_url')} hint={i18nT('kiroCrewServer.pools.scale_url_hint')}>
            <CopyCommand><code>{created.scale_url ?? ''}</code></CopyCommand>
          </SettingsField>
          <SettingsField /* no-config-key: a Kiro Crew Server record, not a gateway config path */ label={i18nT('kiroCrewServer.pools.secret')}>
            <CopyCommand><code>{created.secret}</code></CopyCommand>
          </SettingsField>
          {created.scaler_commands ? (
            <>
              <SettingsField /* no-config-key: a Kiro Crew Server record, not a gateway config path */ label={i18nT('kiroCrewServer.pools.scaler_ecs')}>
                <CopyCommand><code>{created.scaler_commands.ecs}</code></CopyCommand>
              </SettingsField>
              <SettingsField /* no-config-key: a Kiro Crew Server record, not a gateway config path */ label={i18nT('kiroCrewServer.pools.scaler_ec2')}>
                <CopyCommand><code>{created.scaler_commands.ec2}</code></CopyCommand>
              </SettingsField>
            </>
          ) : created.scaler_command && (
            <SettingsField /* no-config-key: a Kiro Crew Server record, not a gateway config path */ label={i18nT('kiroCrewServer.pools.scaler_command')}>
              <CopyCommand><code>{created.scaler_command}</code></CopyCommand>
            </SettingsField>
          )}
        </>
      )}
      <StatusNotice message={i18nT('kiroCrewServer.pools.secret_once', { when: when(created.token.expires_at) })} />
    </div>
  )
}

/** Mint an enrollment or scale token for `pool`; its secret shows once. */
export function TokenDialog({ pool, onClose, onCreated }: { pool: Pool | null; onClose: () => void; onCreated: () => void }) {
  const [kind, setKind] = useState<PoolTokenKind>('enroll')
  const [created, setCreated] = useState<NewPoolToken | null>(null)
  const mint = useMutation({
    mutationFn: () => portalApi.createPoolToken(pool!.id, { kind }),
    onSuccess: answer => { setCreated(answer); onCreated() },
  })
  const close = () => { setCreated(null); setKind('enroll'); mint.reset(); onClose() }

  return (
    <Modal
      open={pool !== null}
      onClose={close}
      title={pool ? i18nT('kiroCrewServer.pools.token_title', { name: pool.name }) : ''}
      maxWidth={600}
      footer={created
        ? <Btn primary onClick={close}>{i18nT('kiroCrewServer.common.done')}</Btn>
        : (
          <>
            <Btn onClick={close}>{i18nT('kiroCrewServer.common.cancel')}</Btn>
            <Btn primary busy={mint.isPending} onClick={() => mint.mutate()} data-testid="pool-token-create">{i18nT('kiroCrewServer.pools.token_create')}</Btn>
          </>
        )}
    >
      {created ? (
        <TokenResult created={created} />
      ) : (
        <div className="flex flex-col gap-3">
          <ErrorNotice message={mint.isError ? errorText(mint.error, i18nT('kiroCrewServer.pools.token_failed')) : null} noHandoffReason="the portal runs no agent" />
          <SettingsField /* no-config-key: a Kiro Crew Server record, not a gateway config path */ label={i18nT('kiroCrewServer.pools.source')} description={kind === 'enroll' ? i18nT('kiroCrewServer.pools.kind_enroll_hint') : i18nT('kiroCrewServer.pools.kind_scale_hint')}>
            <div className="flex">
              <SegmentedControl<PoolTokenKind>
                layoutId="pcs-pool-token-kind"
                collapse={false}
                value={kind}
                onChange={setKind}
                ariaLabel={i18nT('kiroCrewServer.pools.source')}
                segments={[
                  { key: 'enroll', label: sourceLabel('own') },
                  { key: 'scale', label: sourceLabel('scaler') },
                ]}
              />
            </div>
          </SettingsField>
        </div>
      )}
    </Modal>
  )
}
