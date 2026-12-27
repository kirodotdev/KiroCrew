import { useEffect, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { ExternalLink } from 'lucide-react'
import { ApiError } from '../../api/apiError'
import { api } from '../../api/client'
import AgentSpecNotRewrittenNotice, { agentSpecNotRewritten } from '../../components/AgentSpecNotRewrittenNotice'
import ErrorNotice from '../../components/ErrorNotice'
import Modal from '../../components/Modal'
import { stripMd } from '../../components/notifications/notifMeta'
import { Btn, ContentSkeleton, Input, Toggle } from '../../components/ui'
import { i18nT } from '../../i18n/t'
import { safeHttpUrl } from '../../lib/safeUrl'
import type { DiscoveredMcpServer } from '../../types'
import McpPolicyNote, { isBlockedByPolicy } from './McpPolicyNote'
import { isSecretName, joinCommand } from './mcpOwnServer'

const codeOf = (err: unknown): string => {
  if (!(err instanceof ApiError)) return ''
  try { return String(JSON.parse(err.body)?.code ?? '') } catch { return '' }
}

function Fact({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="flex gap-3 py-1.5 text-[13px]">
      <dt className="w-24 shrink-0 text-muted">{label}</dt>
      <dd className="m-0 min-w-0 flex-1 break-words text-text">{children}</dd>
    </div>
  )
}

/**
 * Adding a server from a source: what it is, what it will run or connect to, and
 * the keys it needs. Pressing Add is the consent to run it, so Add waits until
 * that launch is on screen and sends it along: an entry that changed in between
 * is refused and shown again. An edition's own package manager writes the launch
 * itself, so there is none to show and the dialog says who installs it.
 */
export default function McpAddServerDialog({ server, icon, askAgent = true, onClose, onAdded }: {
  server: DiscoveredMcpServer | null
  icon: React.ReactNode
  askAgent?: boolean
  onClose: () => void
  /** The name the server was saved under. */
  onAdded: (name: string) => void
}) {
  const queryClient = useQueryClient()
  // Kept through the closing animation, so the dialog does not empty first.
  const [shown, setShown] = useState(server)
  if (server && server !== shown) setShown(server)
  const s = server ?? shown
  const [env, setEnv] = useState<Record<string, string>>({})
  const [on, setOn] = useState(true)
  const [alsoKiro, setAlsoKiro] = useState(false)
  const [notApplied, setNotApplied] = useState(false)

  const detail = useQuery({
    queryKey: ['mcp-discover-detail', server?.provider, server?.id],
    queryFn: () => api.mcpDiscoverDetail(server!.provider, server!.id),
    enabled: !!server,
    // The launch shown is the one agreed to, so it is read when the dialog opens.
    staleTime: 0,
  })
  const plan = server ? detail.data?.install_plan : undefined
  const needs = detail.data?.required_env ?? []
  const missing = needs.some(k => !env[k]?.trim())
  // Settings its publisher filled in: part of what Add writes, so shown with it.
  const preset = Object.entries(plan?.spec.env ?? {}).filter(([, v]) => v)

  const add = useMutation({
    mutationFn: async (target: DiscoveredMcpServer) => {
      const r = await api.mcpDiscoverInstall(target.provider, target.id, {
        enable: on,
        ...(plan ? { expected: plan.spec } : {}),
        ...(needs.length > 0 ? { env: Object.fromEntries(needs.map(k => [k, env[k]?.trim() ?? '']).filter(([, v]) => v)) } : {}),
      })
      // A package manager always adds a server switched on.
      if (alsoKiro || (!on && r.enabled)) {
        const applied = await api.mcpApply([{ name: r.name, kirocrew: on, kiroGlobal: alsoKiro }])
        if (applied.error) throw new Error(applied.error)
      }
      return r
    },
    onSettled: () => {
      void queryClient.invalidateQueries({ queryKey: ['mcp-servers'] })
      void queryClient.invalidateQueries({ queryKey: ['mcp-discover'] })
      // Sharing reads its own list under staleTime: Infinity.
      void queryClient.invalidateQueries({ queryKey: ['mcpGatewayServers'] })
    },
    onSuccess: r => {
      if (agentSpecNotRewritten(r)) setNotApplied(true)
      else { onAdded(r.name); onClose() }
    },
    onError: err => { if (codeOf(err) === 'plan_changed') void detail.refetch() },
  })
  const { reset } = add
  useEffect(() => {
    if (server) { setEnv({}); setOn(true); setAlsoKiro(false); setNotApplied(false); reset() }
  }, [server, reset])

  const err = add.error
  const blockedReason = s?.blocked || ''
  const blocked = !!blockedReason || isBlockedByPolicy(err)
  const message = !err || isBlockedByPolicy(err) ? null
    : codeOf(err) === 'plan_changed' ? i18nT('pages.mcpServers.add_changed')
      : err instanceof ApiError && err.status === 409 && codeOf(err) !== 'mcp_server_builtin' ? i18nT('pages.mcpServers.add_name_taken', { name: s?.name ?? '' })
        : err instanceof Error ? err.message : String(err)
  const repo = safeHttpUrl(s?.repo_url ?? '')
  const ready = !!detail.data && !detail.isFetching && (plan != null || s?.provider === 'capability') && !(on && missing) && !blocked

  return (
    <Modal
      open={!!server}
      onClose={onClose}
      deferInitialFocus
      guardAccidentalDismiss={Object.values(env).some(Boolean) && !notApplied}
      dismissDisabled={add.isPending}
      title={i18nT('pages.mcpServers.add_title', { name: s?.title || s?.name || '' })}
      maxWidth={520}
      footer={
        <div className="flex justify-end gap-2">
          <Btn onClick={onClose} disabled={add.isPending}>{notApplied ? i18nT('app.close') : i18nT('pages.mcpServers.cancel')}</Btn>
          {!notApplied && <Btn primary busy={add.isPending} disabled={!ready || add.isPending} onClick={() => server && add.mutate(server)}>{i18nT('pages.mcpServers.add')}</Btn>}
        </div>
      }
    >
      {s && (
        <div data-testid="mcp-add-server">
          <div className="mb-3 flex items-center gap-3">
            {icon}
            <div className="min-w-0">
              <div className="truncate text-[14px] font-semibold text-text-strong">{s.title || s.name}</div>
              <div className="truncate text-[12px] text-muted" title={s.id}>{s.id}</div>
            </div>
            {repo && (
              <a href={repo} target="_blank" rel="noopener noreferrer" className="ml-auto inline-flex shrink-0 items-center gap-1 text-[13px] text-accent hover:underline">
                <ExternalLink size={13} aria-hidden="true" /> {i18nT('pages.mcpServers.add_code')}
              </a>
            )}
          </div>
          {s.description && <p className="mb-3 mt-0 line-clamp-4 text-[13px] text-text">{stripMd(s.description)}</p>}
          {s.deprecated && <p className="mb-3 mt-0 text-[13px] text-warn-text">{i18nT('pages.mcpServers.add_deprecated')}</p>}
          {detail.isLoading && <ContentSkeleton rows={2} />}
          {detail.error && <ErrorNotice className="mb-3" message={detail.error instanceof Error ? detail.error.message : i18nT('pages.mcpServers.add_load_failed')} askAgent={askAgent} testId="mcp-add-load-error" />}
          {detail.data && !plan && s.provider !== 'capability' && !detail.isFetching && <p className="mb-3 mt-0 text-[13px] text-warn-text" data-testid="mcp-add-no-plan">{i18nT('pages.mcpServers.add_no_plan')}</p>}
          {needs.map((k, i) => (
            <label key={k} className="mb-3 block text-[13px]">
              <code className="mb-1 block font-mono text-[12px] font-medium text-text-strong">{k}</code>
              <Input className="w-full" autoFocus={i === 0} autoComplete="off" type={isSecretName(k) ? 'password' : 'text'} value={env[k] ?? ''} onChange={e => setEnv(prev => ({ ...prev, [k]: e.target.value }))} />
            </label>
          ))}
          {detail.data && (
            <dl className="m-0">
              {plan && (
                <Fact label={i18nT(plan.spec.url ? 'pages.mcpServers.add_connects' : 'pages.mcpServers.fact_runs')}>
                  <code className="[overflow-wrap:anywhere] font-mono text-[12px]" data-testid="mcp-add-plan">{plan.spec.url || joinCommand([plan.spec.command ?? '', ...(plan.spec.args ?? [])])}</code>
                  {preset.map(([k, v]) => <code key={k} className="block [overflow-wrap:anywhere] font-mono text-[12px] text-muted" data-testid="mcp-add-preset">{k}={v}</code>)}
                </Fact>
              )}
              {!plan && s.provider === 'capability' && <Fact label={i18nT('pages.mcpServers.fact_runs')}>{i18nT('pages.mcpServers.add_managed', { source: s.display_provider })}</Fact>}
              <Fact label={i18nT('pages.mcpServers.add_on_in')}>
                <span className="flex flex-wrap gap-x-5 gap-y-2">
                  <span className="inline-flex items-center gap-2"><Toggle checked={on} onChange={setOn} label={i18nT('pages.overview.mcpTab.kirocrew')} /> {i18nT('pages.overview.mcpTab.kirocrew')}</span>
                  <span className="inline-flex items-center gap-2"><Toggle checked={alsoKiro} onChange={setAlsoKiro} label={i18nT('pages.mcpServers.scope_kiro')} /> {i18nT('pages.mcpServers.scope_kiro')}</span>
                </span>
              </Fact>
            </dl>
          )}
          {blocked && <McpPolicyNote className="mt-3" reason={blockedReason} />}
          <ErrorNotice className="mt-3" message={message} testId="mcp-add-error" />
          {notApplied && <AgentSpecNotRewrittenNotice className="mt-3" askAgent={askAgent} />}
        </div>
      )}
    </Modal>
  )
}
