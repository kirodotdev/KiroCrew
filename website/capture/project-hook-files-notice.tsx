/**
 * Isolated capture entry for the folder hooks notice over a folder's own
 * `.kiro/hooks/*.json` files (PR evidence).
 *
 * The real `ProjectHooksNotice` for two folders: one with only `.kiro/hooks`
 * files and one with a folder agent's file and `.kiro/hooks` files, each off, on,
 * and started by kiro-cli's trust. The copy is the gateway's own text
 * (`turn_spec_hooks._project_hooks_notice_text`). `?theme=light` for light.
 */
import { createRoot } from 'react-dom/client'

// The consent route, answered from a per-folder record: `crew` is the owner's
// Crew choice, `trust` whether kiro-cli trusts the folder.
const record: Record<string, { crew: boolean; trust: boolean; blocked?: boolean; recordBlocked?: boolean }> = {
  '/work/record-blocked': { crew: false, trust: false, blocked: true, recordBlocked: true },
  '/work/files-blocked': { crew: true, trust: false, blocked: true },
  '/work/both-blocked': { crew: false, trust: true, blocked: true },
  '/work/files-off': { crew: false, trust: false },
  '/work/files-on': { crew: true, trust: false },
  '/work/files-trusted': { crew: false, trust: true },
  '/work/both-off': { crew: false, trust: false },
  '/work/both-on': { crew: true, trust: false },
  '/work/both-trusted': { crew: false, trust: true },
}
const realFetch = window.fetch.bind(window)
window.fetch = async (input: RequestInfo | URL, init?: RequestInit) => {
  const url = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url
  if (!url.includes('/api/project-hooks/consent')) return realFetch(input, init)
  const json = (body: unknown) =>
    new Response(JSON.stringify(body), { status: 200, headers: { 'Content-Type': 'application/json' } })
  if ((init?.method ?? 'GET').toUpperCase() === 'GET') {
    const r = record[new URL(url, location.href).searchParams.get('folder') ?? '']
    return json({
      state: r?.crew ? 'on' : 'unset',
      enabled: Boolean((r?.crew || r?.trust) && !r?.blocked),
      blocked: Boolean(r?.blocked),
      record_blocked: Boolean(r?.recordBlocked),
    })
  }
  const { folder, enabled } = JSON.parse(String(init?.body ?? '{}'))
  record[folder] = { ...record[folder], crew: Boolean(enabled), trust: enabled ? record[folder]?.trust : false, blocked: false }
  return json({ ok: true, enabled: Boolean(enabled) })
}
import { initI18n } from '../src/i18n/all'
import ProjectHooksNotice from '../src/pages/chat/ProjectHooksNotice'
import type { ChatMessage } from '../src/types'
import '../src/index.css'

const theme = new URLSearchParams(location.search).get('theme') === 'light' ? 'light' : 'dark'
document.documentElement.setAttribute('data-theme', theme)

const AGENT_FILE = '/work/aidlc/.kiro/agents/aidlc.json'
const source = (path: string) =>
  `This repo's ${path} ${path.endsWith(' and .kiro/hooks') ? 'give' : 'gives'} agent aidlc checks that run as commands on this computer before and after its tool calls and around your messages.`
const off = (path: string) => `ℹ Project hooks are off for this folder. ${source(path)} Open Show commands to read them first.`
const on = (path: string) => `ℹ Project hooks are running because you turned them on for this folder. ${source(path)}`
const blockedText = (path: string, reason = '') =>
  `ℹ Kiro Crew can't read ${path}${reason ? `: ${reason}` : ''}. Tool calls here are blocked until it can. kiro-cli is not affected.`
const kiroCli = (path: string) =>
  `ℹ Project hooks are running because you trusted this folder in kiro-cli. ${source(path)} Turn off stops them in Kiro Crew only; kiro-cli's trust is unchanged.`

const FILE_COMMANDS = [
  { event: 'AgentSpawn', when: 'when the agent starts', command: 'aidlc engine adapter kiro-ide session-start' },
  { event: 'UserPromptSubmit', when: 'when you send a message', command: 'aidlc engine adapter kiro-ide person-message' },
  { event: 'Stop', when: 'when a turn ends', command: 'aidlc engine adapter kiro-ide continue-workflow' },
]
const AGENT_COMMANDS = [{ event: 'PreToolUse', when: 'before a tool runs', command: './scripts/guard.sh' }]

type Row = {
  label: string; state: string; folder: string; text: string; saved: string; commands: typeof FILE_COMMANDS
  /** Absent = the chat's newest row for its folder (live). */
  live?: boolean
  recordText?: string
}
const RECORD_TEXT =
  "ℹ Blocked: Kiro Crew can't read its record of your hook choices. Delete /home/user/.kiro/crew/project_hooks_consent.json to start over. Each folder asks again, and a folder you trusted in kiro-cli runs its hooks again."

const BOTH = `${AGENT_FILE} and .kiro/hooks`
const ROWS: Row[] = [
  { label: 'Blocked by the record of choices (no link)', state: 'blocked', folder: '/work/record-blocked', text: RECORD_TEXT, saved: off('.kiro/hooks'), commands: FILE_COMMANDS, recordText: RECORD_TEXT },
  { label: 'History: an older blocked row of a chat that has a newer one', state: 'blocked', folder: '/work/files-blocked', text: blockedText('.kiro/hooks/aidlc-guard-tool-call.json', 'Permission denied'), saved: off('.kiro/hooks'), commands: FILE_COMMANDS, live: false },
  { label: 'History: an older off row', state: 'off', folder: '/work/files-off', text: off('.kiro/hooks'), saved: on('.kiro/hooks'), commands: FILE_COMMANDS, live: false },
  { label: 'Blocked: only .kiro/hooks, one file unreadable', state: 'blocked', folder: '/work/files-blocked', text: blockedText('.kiro/hooks/aidlc-guard-tool-call.json', 'Permission denied'), saved: off('.kiro/hooks'), commands: FILE_COMMANDS },
  { label: 'Blocked: agent file and .kiro/hooks, kiro-cli trust, hooks path not a directory', state: 'blocked', folder: '/work/both-blocked', text: blockedText('.kiro/hooks', 'Not a directory'), saved: off(BOTH), commands: AGENT_COMMANDS },
  { label: 'Only .kiro/hooks: off', state: 'off', folder: '/work/files-off', text: off('.kiro/hooks'), saved: on('.kiro/hooks'), commands: FILE_COMMANDS },
  { label: 'Only .kiro/hooks: on', state: 'on', folder: '/work/files-on', text: on('.kiro/hooks'), saved: off('.kiro/hooks'), commands: FILE_COMMANDS },
  { label: 'Only .kiro/hooks: kiro-cli trusts the folder', state: 'kiro_cli', folder: '/work/files-trusted', text: kiroCli('.kiro/hooks'), saved: off('.kiro/hooks'), commands: FILE_COMMANDS },
  { label: 'Agent file and .kiro/hooks: off', state: 'off', folder: '/work/both-off', text: off(BOTH), saved: on(BOTH), commands: [...AGENT_COMMANDS, ...FILE_COMMANDS] },
  { label: 'Agent file and .kiro/hooks: on', state: 'on', folder: '/work/both-on', text: on(BOTH), saved: off(BOTH), commands: [...AGENT_COMMANDS, ...FILE_COMMANDS] },
  { label: 'Agent file and .kiro/hooks: kiro-cli trusts the folder', state: 'kiro_cli', folder: '/work/both-trusted', text: kiroCli(BOTH), saved: off(BOTH), commands: [...AGENT_COMMANDS, ...FILE_COMMANDS] },
]

const message = (r: Row): ChatMessage =>
  ({
    role: 'notice',
    content: r.text,
    meta: {
      kind: 'spec_hooks',
      project_hooks: r.state,
      project_hooks_folder: r.folder,
      project_hooks_saved_text: r.saved,
      project_hooks_commands: r.commands,
      ...(r.recordText ? { project_hooks_record_blocked: true, project_hooks_record_text: r.recordText } : {}),
    },
  }) as unknown as ChatMessage

initI18n()
createRoot(document.getElementById('root')!).render(
  <div style={{ padding: 12, maxWidth: 760, display: 'flex', flexDirection: 'column', gap: 10 }}>
    {ROWS.map((r) => (
      <div key={r.label} data-row={r.label}>
        <div style={{ fontSize: 11, opacity: 0.6, marginBottom: 4 }}>{r.label}</div>
        <ProjectHooksNotice message={message(r)} askAgent={r.state === 'blocked'} live={r.live ?? true} />
      </div>
    ))}
  </div>,
)
