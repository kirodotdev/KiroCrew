import type { WatchSource, WatchSourceField } from '../../api/client/watches'
import type { WebhookTarget } from '../../api/client'
import { fmtUnit } from '../../i18n/format'
import { i18nT } from '../../i18n/t'
import { sessionDisplayTitle } from '../../utils/sessionDisplayTitle'
import { targetName } from '../webhooks/connectionText'

/** A source's name. GitHub, GitLab and an edition's own source keep the gateway's label. */
export function sourceText(source: Pick<WatchSource, 'kind' | 'label'>): string {
  switch (source.kind) {
    case 'mcp_tool': return i18nT('settings.secrets.usage_kind_mcp_server')
    case 'command': return i18nT('components.jobForm.command')
    case 'file': return i18nT('components.chatInput.file')
    default: return source.label
  }
}

/** A setting's name. A source this build has no text for keeps the gateway's label. */
export function fieldText(kind: string, field: WatchSourceField): string {
  switch (`${kind}.${field.name}`) {
    case 'github.repo': return i18nT('pages.settings.watchesSection.repository')
    case 'github.pull_request': return i18nT('pages.settings.watchesSection.pull_request_number')
    case 'gitlab.project': return i18nT('components.gitPanel.source_project')
    case 'gitlab.pull_request': return i18nT('pages.settings.watchesSection.merge_request_number')
    case 'github.events':
    case 'gitlab.events': return i18nT('pages.settings.watchesSection.events')
    case 'github.self':
    case 'gitlab.self': return i18nT('pages.settings.watchesSection.ignore_comments_by')
    case 'mcp_tool.server': return i18nT('pages.mcpGatewayCard.server')
    case 'mcp_tool.tool': return i18nT('pages.settings.watchesSection.read_only_tool')
    case 'mcp_tool.arguments': return i18nT('pages.settings.watchesSection.arguments')
    case 'mcp_tool.items': return i18nT('pages.settings.watchesSection.list_path')
    case 'mcp_tool.id': return i18nT('pages.settings.watchesSection.id_path')
    case 'mcp_tool.version': return i18nT('pages.settings.watchesSection.version_path')
    case 'mcp_tool.title': return i18nT('pages.settings.watchesSection.title_path')
    case 'mcp_tool.url': return i18nT('pages.settings.watchesSection.link_path')
    case 'mcp_tool.status': return i18nT('pages.settings.watchesSection.status_path')
    case 'mcp_tool.on': return i18nT('pages.settings.watchesSection.wake_for')
    case 'mcp_tool.match': return i18nT('pages.settings.watchesSection.only_where')
    case 'mcp_tool.skip': return i18nT('pages.settings.watchesSection.skip_where')
    case 'mcp_tool.actor': return i18nT('pages.settings.watchesSection.author_path')
    case 'mcp_tool.self': return i18nT('pages.settings.watchesSection.ignore_items_by')
    case 'command.command': return i18nT('components.jobForm.command')
    case 'command.folder': return i18nT('components.filePickerMenu.folder')
    case 'file.path': return i18nT('components.chatInput.file')
    default: return field.label
  }
}

export function choiceText(kind: string, choice: string): string {
  switch (choice) {
    case 'pull_requests': return kind === 'gitlab'
      ? i18nT('pages.settings.watchesSection.merge_requests')
      : i18nT('components.pullRequestPanel.pull_requests')
    case 'comments': return i18nT('components.commentsSidebar.comments')
    case 'failed_checks': return i18nT('pages.settings.watchesSection.failed_checks')
    case 'new and changed': return i18nT('pages.settings.watchesSection.new_and_changed')
    case 'new': return i18nT('pages.settings.watchesSection.new_only')
    default: return choice
  }
}

/** What a filled-in setting looks like. Values to type, so they are the same in every language. */
const EXAMPLES: Record<string, Record<string, string>> = {
  github: { repo: 'owner/name', self: 'my-account' },
  gitlab: { project: 'group/project', self: 'my-account' },
  command: { command: 'git ls-remote origin main', folder: '~/project' },
  file: { path: '~/notes/todo.txt' },
  mcp_tool: {
    arguments: JSON.stringify({ limit: 25 }),
    items: 'data.issues',
    id: 'key',
    version: 'updated',
    title: 'fields.summary',
    url: 'html_url',
    status: 'status.name',
    match: JSON.stringify([{ field: 'priority', in: ['P1', 'P2'] }]),
    skip: JSON.stringify([{ field: 'status', equals: 'closed' }]),
    actor: 'author.login',
    self: 'my-account',
  },
}

/** The settings most watches of a source leave alone, shown under More options. */
const RARE: Record<string, string[]> = {
  github: ['pull_request', 'self'],
  gitlab: ['pull_request', 'self'],
  command: ['folder'],
  mcp_tool: ['title', 'url', 'status', 'on', 'match', 'skip', 'actor', 'self'],
}

export function fieldExample(kind: string, name: string): string | undefined {
  return EXAMPLES[kind]?.[name]
}

export function isRareField(kind: string, name: string): boolean {
  return RARE[kind]?.includes(name) ?? false
}

export function targetText(target: WebhookTarget): string {
  if (target.kind === 'new') {
    return target.id
      ? i18nT('pages.settings.watchesSection.to_new_with', { agent: target.id })
      : i18nT('pages.settings.watchesSection.to_new')
  }
  const name = target.kind === 'chat'
    ? sessionDisplayTitle({ key: target.id, title: target.label })
    : targetName(target)
  return i18nT('pages.settings.watchesSection.to', { name })
}

export function intervalText(seconds: number): string {
  const style = { unitDisplay: 'long' } as const
  if (seconds % 86400 === 0) return fmtUnit(seconds / 86400, 'day', style)
  if (seconds % 3600 === 0) return fmtUnit(seconds / 3600, 'hour', style)
  if (seconds % 60 === 0) return fmtUnit(seconds / 60, 'minute', style)
  return fmtUnit(seconds, 'second', style)
}

/** What is wrong with a watch, by its code. The gateway's own words, in English, go below. */
export function failureText(code: string): string {
  switch (code) {
    case 'auth': return i18nT('pages.settings.watchesSection.paused_needs_access')
    case 'setup': return i18nT('pages.settings.watchesSection.paused_program_missing')
    case 'target_unavailable': return i18nT('pages.settings.watchesSection.paused_target_gone')
    case 'not_found': return i18nT('pages.settings.watchesSection.failed_not_found')
    case 'invalid': return i18nT('pages.settings.watchesSection.failed_invalid')
    case 'rate_limited': return i18nT('pages.settings.watchesSection.failed_rate_limited')
    case 'webhooks_off': return i18nT('pages.settings.watchesSection.switched_off')
    default: return i18nT('pages.settings.watchesSection.last_check_failed')
  }
}

/** Who turned a watch off: a person, or the watch after its checks failed. */
export function pausedText(reason: string): string {
  return pausedByHand(reason)
    ? i18nT('pages.settings.watchesSection.paused_by_hand')
    : i18nT('pages.settings.watchesSection.paused_after_failures')
}

export function pausedByHand(reason: string): boolean {
  return reason === '' || reason === 'owner'
}
