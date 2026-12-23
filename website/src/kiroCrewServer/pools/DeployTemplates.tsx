/**
 * The Runners page's deploy templates: copyable examples that add runners.
 *
 * `RegisterRunner` sits under the static runners: Docker, Compose, an EC2 launch
 * template in CloudFormation or Terraform, or the Kiro Crew command line, each
 * taking a registration token it mints in place. `DeployPool` sits under the
 * pools: a pool on ECS or EC2 in CloudFormation or Terraform, or on Kubernetes
 * with Helm, taking the chosen pool's enrollment and scale tokens.
 *
 * The server fills its own address, runner image and the pool's id into the
 * files (`GET /admin/deploy-templates`). Tokens never go into a file: each
 * template takes them as parameters, and only its deploy command carries them,
 * as placeholders until a token is minted here.
 */
import { useState, type ReactNode } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Download, FileArchive } from 'lucide-react'
import { CopyCommand } from '../../components/agentHarness/CopyCommand'
import { CopyCommandButton } from '../../components/settingRef/CopyCommandButton'
import ErrorNotice from '../../components/ErrorNotice'
import SegmentedControl from '../../components/SegmentedControl'
import SimpleSelect from '../../components/SimpleSelect'
import StatusNotice from '../../components/StatusNotice'
import { SettingsField } from '../../components/settings'
import { Btn } from '../../components/ui'
import { i18nT } from '../../i18n/t'
import { portalApi } from '../api'
import { QK, errorText } from '../queries'
import { when } from '../time'
import type { DeployTarget, DeployTemplates, DeployTokenKind, Pool } from '../types'
import { zipFiles } from './zip'

type Tokens = Partial<Record<DeployTokenKind, string>>

/** `text` with every minted token where its placeholder stands. */
export function fillTokens(text: string, placeholders: DeployTemplates['placeholders'], tokens: Tokens): string {
  let out = text
  for (const [kind, secret] of Object.entries(tokens) as [DeployTokenKind, string][]) {
    if (secret) out = out.split(placeholders[kind]).join(secret)
  }
  return out
}

function save(name: string, data: BlobPart, type: string) {
  const url = URL.createObjectURL(new Blob([data], { type }))
  const link = document.createElement('a')
  link.href = url
  link.download = name
  link.click()
  setTimeout(() => URL.revokeObjectURL(url), 0)
}

const baseName = (path: string) => path.split('/').pop() ?? path

/** One target's deploy command and files, each with copy and download. */
export function TemplateView({ target, placeholders, tokens }: { target: DeployTarget; placeholders: DeployTemplates['placeholders']; tokens: Tokens }) {
  const [chosen, setChosen] = useState('')
  const files = target.files
  const file = files.find(f => f.path === chosen) ?? files[0]
  const command = fillTokens(target.command, placeholders, tokens)
  return (
    <div className="flex min-w-0 flex-col gap-3" data-testid="deploy-template" data-target={target.id}>
      <SettingsField /* no-config-key: a Kiro Crew Server deploy template, not a gateway config path */ label={i18nT('kiroCrewServer.deploy.command')}>
        <CopyCommand><code className="whitespace-pre" data-testid="deploy-command">{command}</code></CopyCommand>
      </SettingsField>
      {file && (
        <div className="flex min-w-0 flex-col gap-1.5">
          <div className="flex flex-wrap items-center gap-2">
            {files.length > 1 ? (
              <SimpleSelect
                aria-label={i18nT('kiroCrewServer.deploy.file')}
                options={files.map(f => f.path)}
                value={file.path}
                onChange={setChosen}
              />
            ) : (
              <code className="rounded bg-bg-elevated px-1.5 py-0.5 font-mono text-[12px] text-text-strong" data-testid="deploy-file-name">{file.path}</code>
            )}
            <div className="ml-auto flex items-center gap-1.5">
              <CopyCommandButton text={file.content} verbatim label={i18nT('kiroCrewServer.deploy.copy_file')} />
              <Btn onClick={() => save(baseName(file.path), file.content, 'text/plain')} data-testid="deploy-download">
                <Download className="lucide-inline" aria-hidden="true" />{i18nT('kiroCrewServer.deploy.download')}
              </Btn>
              {files.length > 1 && (
                <Btn onClick={() => save(`${target.id}.zip`, zipFiles(files) as BlobPart, 'application/zip')} data-testid="deploy-download-all">
                  <FileArchive className="lucide-inline" aria-hidden="true" />{i18nT('kiroCrewServer.deploy.download_all')}
                </Btn>
              )}
            </div>
          </div>
          <pre className="m-0 max-h-80 overflow-auto rounded-lg bg-bg-elevated p-3 font-mono text-[12px] leading-relaxed text-text-strong" data-testid="deploy-file">
            <code>{file.content}</code>
          </pre>
        </div>
      )}
    </div>
  )
}

function useTemplates(poolId = '') {
  return useQuery({ queryKey: QK.deployTemplates(poolId), queryFn: () => portalApi.deployTemplates(poolId || undefined), staleTime: 60_000 })
}

function Panel({ title, testId, children, actions }: { title: string; testId: string; children: ReactNode; actions?: ReactNode }) {
  return (
    <section aria-label={title} className="flex min-w-0 flex-col gap-3 rounded-xl border border-border bg-card p-4" data-testid={testId}>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="m-0 text-[14px] font-semibold text-text-strong">{title}</h3>
        {actions}
      </div>
      {children}
    </section>
  )
}

/** Each static target's tab label (a catalog key), in the order the tabs show. */
const STATIC_TABS: { id: string; labelKey: string }[] = [
  { id: 'static-docker', labelKey: 'kiroCrewServer.deploy.tab_docker' },
  { id: 'static-compose', labelKey: 'kiroCrewServer.deploy.tab_compose' },
  { id: 'static-ec2-cloudformation', labelKey: 'kiroCrewServer.deploy.tab_ec2_cloudformation' },
  { id: 'static-ec2-terraform', labelKey: 'kiroCrewServer.deploy.tab_ec2_terraform' },
  { id: 'static-cli', labelKey: 'kiroCrewServer.runners.cli_command' },
]

/** Register a static runner: mint a registration token, then copy any of the examples. */
export function RegisterRunner({ onRegistered }: { onRegistered: () => void }) {
  const templates = useTemplates()
  const [tab, setTab] = useState(STATIC_TABS[0].id)
  const mint = useMutation({
    mutationFn: () => portalApi.createRegistrationToken([]),
    onSuccess: onRegistered,
  })
  const target = templates.data?.targets.find(t => t.id === tab)
  return (
    <Panel title={i18nT('kiroCrewServer.deploy.register_title')} testId="register-runner">
      <div className="flex flex-wrap items-center gap-2">
        <Btn primary busy={mint.isPending} onClick={() => mint.mutate()} data-testid="create-registration">
          {mint.data ? i18nT('kiroCrewServer.deploy.new_token') : i18nT('kiroCrewServer.deploy.create_token')}
        </Btn>
      </div>
      <ErrorNotice message={mint.isError ? errorText(mint.error, i18nT('kiroCrewServer.runners.register_failed')) : null} noHandoffReason="the portal runs no agent" />
      {mint.data && <StatusNotice message={i18nT('kiroCrewServer.runners.command_once', { when: when(mint.data.expires_at) })} />}
      <div className="flex">
        <SegmentedControl
          layoutId="pcs-register-target"
          collapse={false}
          wrap
          value={tab}
          onChange={setTab}
          ariaLabel={i18nT('kiroCrewServer.deploy.how')}
          segments={STATIC_TABS.map(t => ({ key: t.id, label: i18nT(t.labelKey) }))}
        />
      </div>
      {templates.isError ? (
        <ErrorNotice message={errorText(templates.error, i18nT('kiroCrewServer.deploy.load_failed'))} noHandoffReason="the portal runs no agent" />
      ) : target && templates.data ? (
        <TemplateView target={target} placeholders={templates.data.placeholders} tokens={{ registration: mint.data?.token }} />
      ) : null}
    </Panel>
  )
}

type Platform = 'ecs' | 'ec2' | 'kubernetes'
type Tool = 'cloudformation' | 'terraform' | 'helm'

const TOOL_LABEL_KEY: Record<Tool, string> = {
  cloudformation: 'kiroCrewServer.deploy.tool_cloudformation',
  terraform: 'kiroCrewServer.deploy.tool_terraform',
  helm: 'kiroCrewServer.deploy.tool_helm',
}

const TOOLS: Record<Platform, Tool[]> = {
  ecs: ['cloudformation', 'terraform'],
  ec2: ['cloudformation', 'terraform'],
  kubernetes: ['helm'],
}

function platformHint(platform: Platform): string {
  switch (platform) {
    case 'ecs': return i18nT('kiroCrewServer.deploy.hint_ecs')
    case 'kubernetes': return i18nT('kiroCrewServer.deploy.hint_kubernetes')
    default: return i18nT('kiroCrewServer.deploy.hint_ec2')
  }
}

/** Deploy a pool's runners and scaler: pick the pool, the platform and the tool. */
export function DeployPool({ pools }: { pools: Pool[] }) {
  const client = useQueryClient()
  const [poolId, setPoolId] = useState('')
  const pool = pools.find(p => p.id === poolId) ?? pools[0] ?? null
  const [platform, setPlatform] = useState<Platform>('ecs')
  const [tool, setTool] = useState<Tool>('cloudformation')
  const [minted, setMinted] = useState<{ poolId: string; tokens: Tokens; expiresAt: number } | null>(null)
  const templates = useTemplates(pool?.id ?? '')
  const mint = useMutation({
    mutationFn: async (target: Pool) => {
      const enroll = await portalApi.createPoolToken(target.id, { kind: 'enroll' })
      const scale = await portalApi.createPoolToken(target.id, { kind: 'scale' })
      return { poolId: target.id, tokens: { enrollment: enroll.secret, scale: scale.secret }, expiresAt: Math.min(enroll.token.expires_at, scale.token.expires_at) }
    },
    onSuccess: answer => {
      setMinted(answer)
      void client.invalidateQueries({ queryKey: QK.poolTokens(answer.poolId) })
    },
  })
  const tools = TOOLS[platform]
  const shownTool = tools.includes(tool) ? tool : tools[0]
  const target = templates.data?.targets.find(t => t.kind === 'pool' && t.platform === platform && t.tool === shownTool)
  const tokens = minted && pool && minted.poolId === pool.id ? minted : null
  return (
    <Panel
      title={i18nT('kiroCrewServer.deploy.pool_title')}
      testId="deploy-pool"
      actions={(
        <SegmentedControl<Platform>
          layoutId="pcs-deploy-platform"
          collapse={false}
          value={platform}
          onChange={setPlatform}
          ariaLabel={i18nT('kiroCrewServer.deploy.platform')}
          segments={[
            { key: 'ecs', label: 'ECS' },
            { key: 'ec2', label: 'EC2' },
            { key: 'kubernetes', label: i18nT('kiroCrewServer.deploy.platform_kubernetes') },
          ]}
        />
      )}
    >
      <div className="flex flex-wrap items-end gap-2">
        {pools.length > 0 && pool && (
          <div className="min-w-[12rem] flex-1">
            <SettingsField /* no-config-key: a Kiro Crew Server record, not a gateway config path */ label={i18nT('kiroCrewServer.deploy.pool')} controlId="pcs-deploy-pool">
              <SimpleSelect
                id="pcs-deploy-pool"
                options={pools.map(p => p.id)}
                optionLabels={pools.map(p => p.name)}
                value={pool.id}
                onChange={setPoolId}
              />
            </SettingsField>
          </div>
        )}
        {tools.length > 1 && (
          <SegmentedControl<Tool>
            layoutId="pcs-deploy-tool"
            collapse={false}
            value={shownTool}
            onChange={setTool}
            ariaLabel={i18nT('kiroCrewServer.deploy.tool')}
            segments={tools.map(t => ({ key: t, label: i18nT(TOOL_LABEL_KEY[t]) }))}
          />
        )}
        <Btn primary disabled={!pool} busy={mint.isPending} onClick={() => { if (pool) mint.mutate(pool) }} data-testid="deploy-create-tokens">
          {tokens ? i18nT('kiroCrewServer.deploy.new_tokens') : i18nT('kiroCrewServer.deploy.create_tokens')}
        </Btn>
      </div>
      {pools.length === 0 && <StatusNotice tone="info" message={i18nT('kiroCrewServer.deploy.no_pool')} />}
      <ErrorNotice message={mint.isError ? errorText(mint.error, i18nT('kiroCrewServer.pools.token_failed')) : null} noHandoffReason="the portal runs no agent" />
      {tokens && <StatusNotice message={i18nT('kiroCrewServer.deploy.tokens_once', { when: when(tokens.expiresAt) })} />}
      <p className="m-0 text-[13px] text-muted" data-testid="deploy-hint">{platformHint(platform)}</p>
      {templates.isError ? (
        <ErrorNotice message={errorText(templates.error, i18nT('kiroCrewServer.deploy.load_failed'))} noHandoffReason="the portal runs no agent" />
      ) : target && templates.data ? (
        <TemplateView key={target.id} target={target} placeholders={templates.data.placeholders} tokens={tokens?.tokens ?? {}} />
      ) : null}
    </Panel>
  )
}
