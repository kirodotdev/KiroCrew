/**
 * Dashboard sentences that wrap inline `<code>`, `<b>` or `<strong>` as one message (#33069).
 *
 * Each line used to be catalog pieces placed around the marked-up element, so
 * Japanese, Korean, Hindi and Bengali read in English word order. Each is now one
 * catalog message that carries the element as `<Trans>` markup, so every language
 * places it.
 */
import fs from 'node:fs'
import path from 'node:path'
import { describe, expect, it } from 'vitest'

// `/all` registers every authored catalog; `../i18n` registers English only.
import { i18next } from '../i18n/all'

const SRC = path.resolve(__dirname, '..')
const LANGS = ['de', 'es', 'fr', 'it', 'pt', 'ru', 'ja', 'ko', 'zh-CN', 'hi', 'bn']

/** Artifact and project page sentences once glued around their bold text (#48987). */
const BOLD_SENTENCES: Array<[string, string, string[]]> = [
  ['pages.artifactDeployPage.authenticate_to_aws_in_your_terminal', 'pages/ArtifactDeployPage.tsx', ['<b>', '</b>']],
  ['pages.artifactDeployPage.enter_profile_then_save_and_verify', 'pages/ArtifactDeployPage.tsx', ['<b>', '</b>']],
  ['pages.artifactDeployPage.confirm_gate_audit_detail', 'pages/ArtifactDeployPage.tsx', ['<b>', '</b>', '<recall/>', '<destroy/>']],
  ['pages.artifactDetailPage.forked_from_owner_artifact', 'pages/ArtifactDetailPage.tsx', ['<owner/>']],
  ['pages.artifactDetailPage.forked_from_owner_artifact_on', 'pages/ArtifactDetailPage.tsx', ['<owner/>', '<date/>']],
  ['pages.artifactDetailPage.cron_regenerates_this_artifact', 'pages/ArtifactDetailPageBody.tsx', ['<strong>', '</strong>']],
  ['pages.artifactDetailPage.tip_anchor_or_use_comments_panel', 'pages/ArtifactDetailPageBody.tsx', ['<strong>', '</strong>']],
  ['pages.artifactDetailPage.tip_use_comments_panel_or_agent_chat', 'pages/ArtifactDetailPageBody.tsx', ['<strong>', '</strong>']],
  ['pages.projectDetailPage.approval_required_task_waiting', 'pages/ProjectDetailPage.tsx', ['<strong>', '</strong>', '<taskTitle/>']],
]

/** Each new message, its source file, and the elements it must carry. */
const MESSAGES: Array<[string, string, string[]]> = [
  ['components.mcpCustomServerModal.paste_config_hint', 'components/McpCustomServerModal.tsx', ['<servers/>', '<map/>', '<command/>', '<args/>', '<env/>', '<url/>', '<headers/>']],
  ['components.reportProblemModal.saved_to_path', 'components/ReportProblemModal.tsx', ['<path/>']],
  ['pages.artifactDeployPage.configure_profile_on_gateway_host', 'pages/ArtifactDeployPage.tsx', ['<b>', '</b>', '<aws/>']],
  ['pages.artifactDeployPage.sso_needs_cli_v2', 'pages/ArtifactDeployPage.tsx', ['<b>', '</b>', '<error/>', '<path/>']],
  ['pages.artifactDeployPage.apply_iam_policy_yourself', 'pages/ArtifactDeployPage.tsx', ['<action/>', '<iam/>']],
  ['pages.artifactDeployPage.only_profile_name_is_stored', 'pages/ArtifactDeployPage.tsx', ['<b>', '</b>', '<aws/>', '<profile/>']],
  ['pages.artifactDeployPage.bucket_created_private', 'pages/ArtifactDeployPage.tsx', ['<ownership/>', '<b>', '</b>', '<arn/>']],
  ['pages.artifactDeployPage.content_scanned_before_upload', 'pages/ArtifactDeployPage.tsx', ['<aws/>', '<ssh/>']],
  ['pages.artifactDeployPage.writes_only_region_via_command', 'pages/ArtifactDeployPage.tsx', ['<cmd/>']],
  ...BOLD_SENTENCES,
  ['pages.projectsPage.yaml_workflows_hard_dag', 'pages/ProjectsPage.tsx', ['<field/>']],
  ['pages.overview.promptsTab.invoke_prompts_in_chat', 'pages/overview/PromptsTab.tsx', ['<sop/>', '<get/>']],
  ['pages.settings.instancesPanel.disabled_restart_to_tear_down_tunnels', 'pages/settings/RemoteCrewPanel.tsx', ['<cmd/>']],
  ['pages.settings.securityPanel.strictest_boundary_on_host_surface', 'pages/settings/SecurityPanelGovernance.tsx', ['<strong>', '</strong>', '<file/>']],
  ['pages.settings.securityPanel.no_policy_author_ceiling', 'pages/settings/SecurityPanelGovernance.tsx', ['<policy/>', '<profiles/>']],
  ['pages.settings.teamsPanel.register_azure_bot_intro', 'pages/settings/TeamsPanel.tsx', ['<channel/>', '<path/>']],
  ['pages.settings.teamsPanel.messaging_endpoint_url', 'pages/settings/TeamsPanel.tsx', ['<url/>']],
  ['pages.settings.instancesPanel.disabled_restart_to_tear_down_tunnels', 'pages/settings/InstancesPanel.tsx', ['<cmd/>']],
  ['pages.settings.teamsPanel.public_host_required_detail', 'pages/settings/TeamsPanel.tsx', ['<strong>', '</strong>', '<localhost/>', '<host/>']],
  ['pages.settings.teamsPanel.side_load_app_with_bot_id', 'pages/settings/TeamsPanel.tsx', ['<field/>']],
  ['pages.settings.instancesPanel.only_needed_if_installed_non_standard', 'pages/settings/InstanceFormFields.tsx', ['<bin/>', '<cmd/>', '<path/>', '<tilde/>']],
]

/** Sentences once rendered as two catalog pieces joined by an English space, now one message. */
const JOINED: Array<[string, string, Record<string, unknown>]> = [
  ['pages.settings.chatPanel.refusal_fallback_desc', 'pages/settings/ChatPanel.tsx', {}],
  ['pages.mcpManagement.confirm_will_share', 'pages/settings/McpManagement.tsx', { count: 2 }],
]

const t = (lng: string, key: string) => i18next.getFixedT(lng)(key, { provider: 'GitHub' }) as string
const count = (s: string, part: string) => s.split(part).length - 1

describe('sentences around inline code are whole messages', () => {
  it('keeps the English text', () => {
    expect(t('en', 'components.reportProblemModal.saved_to_path')).toBe('Saved to <path/>')
    expect(t('en', 'pages.projectsPage.yaml_workflows_hard_dag')).toBe(
      'YAML workflows bypass the LLM decomposer — <field/> is enforced as a hard DAG constraint.',
    )
  })

  it('carries every element exactly as often as English in every shipped language', () => {
    for (const [key, , parts] of MESSAGES) {
      for (const lng of LANGS) {
        const value = t(lng, key)
        expect(value, `${lng} ${key}`).not.toBe(key)
        for (const part of new Set(parts)) {
          expect(count(value, part), `${lng} ${key} ${part}`).toBe(count(t('en', key), part))
        }
      }
    }
  })

  it('lets Japanese put the verb after the inline element', () => {
    expect(t('ja', 'pages.overview.promptsTab.invoke_prompts_in_chat')).toContain('<get/> を使って呼び出します')
    expect(t('ko', 'components.reportProblemModal.saved_to_path')).toContain('<path/>에 저장')
  })

  it('joins no full-width sentences with an ASCII space', () => {
    for (const [key, , opts] of [...JOINED, ['pages.settings.teamsPanel.public_host_required_detail', '', {}] as const]) {
      for (const lng of ['ja', 'zh-CN']) {
        const value = i18next.getFixedT(lng)(key, opts) as string
        expect(value, `${lng} ${key}`).not.toBe(key)
        expect(value, `${lng} ${key}`).not.toMatch(/[。）]\s|<\/strong>\s/)
      }
    }
    expect(t('ja', 'pages.settings.instancesPanel.only_needed_if_installed_non_standard')).toContain('<cmd/> を実行してください（通常は <path/>）。')
  })

  it('renders each joined sentence through one translator call in its file', () => {
    for (const [key, file] of JOINED) {
      const src = fs.readFileSync(path.join(SRC, file), 'utf8')
      expect(src, `${file} ${key}`).toContain(`'${key}'`)
    }
    for (const [piece, file] of [
      ['refusal_fallback_same_model_note', 'pages/settings/ChatPanel.tsx'],
      ['share_risk', 'pages/settings/McpManagement.tsx'],
      ['in_your_terminal_kirocrew_never_sees_your_keys_p', 'pages/ArtifactDeployPage.tsx'],
      ['deploy_recall_destroy_each_require_explicit_conf', 'pages/ArtifactDeployPage.tsx'],
      ['artifactDetailPage.s_artifact', 'pages/ArtifactDetailPage.tsx'],
      ['this_artifact_is_regenerated_by_a_cron_job_your', 'pages/ArtifactDetailPageBody.tsx'],
      ['panel_to_add_one', 'pages/ArtifactDetailPageBody.tsx'],
      ['to_chat_with_the_agent', 'pages/ArtifactDetailPageBody.tsx'],
      ['task_is_waiting_for_your_decision', 'pages/ProjectDetailPage.tsx'],
      ['requires_a_public_https_url', 'pages/settings/TeamsPanel.tsx'],
      ['to_fully_tear_down_any_tunnels_still_running_fro', 'pages/settings/InstancesPanel.tsx'],
      ['is_installed_somewhere_non_standard_on_the_remot', 'pages/settings/InstanceFormFields.tsx'],
    ]) {
      expect(fs.readFileSync(path.join(SRC, file), 'utf8'), `${file} ${piece}`).not.toContain(piece)
    }
  })

  it('renders each message through one Trans call in its file', () => {
    for (const [key, file] of MESSAGES) {
      const src = fs.readFileSync(path.join(SRC, file), 'utf8')
      expect(src, `${file} ${key}`).toContain(`i18nKey="${key}"`)
    }
  })

  it('puts no ASCII space between full-width text around the bold parts (#48987)', () => {
    // A tag between two full-width runs still renders them side by side.
    const spaced = /[^\x00-\x7f](<[^>]+>)*\s+(<[^>]+>)*[^\x00-\x7f]/
    for (const [key] of BOLD_SENTENCES) {
      for (const lng of ['ja', 'zh-CN']) expect(t(lng, key), `${lng} ${key}`).not.toMatch(spaced)
    }
  })
})
