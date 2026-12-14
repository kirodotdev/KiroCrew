/**
 * Catalog keys for "How approvals work". Full literal keys in flat records,
 * indexed inline at each `i18nT()` call, so `scripts/check-i18n-keys.mjs` can
 * resolve every one statically. Keys, not copy: a module-scope `i18nT()` would
 * freeze the boot language.
 */
import type { DecidedBy, Edition, Mode, Outcome, Part, Scope, StepMsg } from './model'

export const CASE_NAME_KEY: Record<string, string> = {
  'user-allow': 'pages.settings.securityPanel.approvalFlow.case.user_allow',
  hook: 'pages.settings.securityPanel.approvalFlow.case.hook',
  orgdeny: 'pages.settings.securityPanel.approvalFlow.case.orgdeny',
  'orgask-oss': 'pages.settings.securityPanel.approvalFlow.case.orgask_oss',
  'orgask-lts': 'pages.settings.securityPanel.approvalFlow.case.orgask_lts',
  'afm-safe': 'pages.settings.securityPanel.approvalFlow.case.afm_safe',
  'afm-unsafe': 'pages.settings.securityPanel.approvalFlow.case.afm_unsafe',
  normal: 'pages.settings.securityPanel.approvalFlow.case.normal',
}

export const CASE_BLURB_KEY: Record<string, string> = {
  'user-allow': 'pages.settings.securityPanel.approvalFlow.case.user_allow_blurb',
  hook: 'pages.settings.securityPanel.approvalFlow.case.hook_blurb',
  orgdeny: 'pages.settings.securityPanel.approvalFlow.case.orgdeny_blurb',
  'orgask-oss': 'pages.settings.securityPanel.approvalFlow.case.orgask_oss_blurb',
  'orgask-lts': 'pages.settings.securityPanel.approvalFlow.case.orgask_lts_blurb',
  'afm-safe': 'pages.settings.securityPanel.approvalFlow.case.afm_safe_blurb',
  'afm-unsafe': 'pages.settings.securityPanel.approvalFlow.case.afm_unsafe_blurb',
  normal: 'pages.settings.securityPanel.approvalFlow.case.normal_blurb',
}

export const TOOL_KEY: Record<string, string> = {
  write_app: 'pages.settings.securityPanel.approvalFlow.tool.write_app',
  npm_publish: 'pages.settings.securityPanel.approvalFlow.tool.npm_publish',
  npm_test: 'pages.settings.securityPanel.approvalFlow.tool.npm_test',
  web_script: 'pages.settings.securityPanel.approvalFlow.tool.web_script',
}

export const SCOPE_KEY: Record<Scope, string> = {
  kiro: 'pages.settings.securityPanel.approvalFlow.scope.kiro',
  organization: 'pages.settings.securityPanel.approvalFlow.scope.organization',
  administration: 'pages.settings.securityPanel.approvalFlow.scope.administration',
  user: 'pages.settings.securityPanel.approvalFlow.scope.user',
  workspace: 'pages.settings.securityPanel.approvalFlow.scope.workspace',
  agent: 'pages.settings.securityPanel.approvalFlow.scope.agent',
  session: 'pages.settings.securityPanel.approvalFlow.scope.session',
  afm: 'pages.settings.securityPanel.approvalFlow.scope.afm',
}

export const SCOPE_SHORT_KEY: Record<Scope, string> = {
  kiro: 'pages.settings.securityPanel.approvalFlow.scope_short.kiro',
  organization: 'pages.settings.securityPanel.approvalFlow.scope_short.organization',
  administration: 'pages.settings.securityPanel.approvalFlow.scope_short.administration',
  user: 'pages.settings.securityPanel.approvalFlow.scope_short.user',
  workspace: 'pages.settings.securityPanel.approvalFlow.scope_short.workspace',
  agent: 'pages.settings.securityPanel.approvalFlow.scope_short.agent',
  session: 'pages.settings.securityPanel.approvalFlow.scope_short.session',
  afm: 'pages.settings.securityPanel.approvalFlow.scope_short.afm',
}

export const MODE_KEY: Record<Mode, string> = {
  normal: 'pages.settings.securityPanel.approvalFlow.mode.normal',
  trust_reads: 'pages.settings.securityPanel.approvalFlow.mode.trust_reads',
  trust: 'pages.settings.securityPanel.approvalFlow.mode.trust',
  yolo: 'pages.settings.securityPanel.approvalFlow.mode.yolo',
  afm: 'pages.settings.securityPanel.approvalFlow.mode.afm',
}

export const MODE_SHORT_KEY: Record<Mode, string> = {
  normal: 'pages.settings.securityPanel.approvalFlow.mode_short.normal',
  trust_reads: 'pages.settings.securityPanel.approvalFlow.mode_short.trust_reads',
  trust: 'pages.settings.securityPanel.approvalFlow.mode_short.trust',
  yolo: 'pages.settings.securityPanel.approvalFlow.mode_short.yolo',
  afm: 'pages.settings.securityPanel.approvalFlow.mode_short.afm',
}

export const EDITION_KEY: Record<Edition, string> = {
  oss: 'pages.settings.securityPanel.approvalFlow.edition.oss',
  lts: 'pages.settings.securityPanel.approvalFlow.edition.lts',
}

export const OUTCOME_KEY: Record<Outcome, string> = {
  runs: 'pages.settings.securityPanel.approvalFlow.outcome.runs',
  refused: 'pages.settings.securityPanel.approvalFlow.outcome.refused',
  card: 'pages.settings.securityPanel.approvalFlow.outcome.card',
}

export const PART_KEY: Record<Part, string> = {
  hopper: 'pages.settings.securityPanel.approvalFlow.part.hopper',
  rack: 'pages.settings.securityPanel.approvalFlow.part.rack',
  afmpin: 'pages.settings.securityPanel.approvalFlow.part.afmpin',
  beam: 'pages.settings.securityPanel.approvalFlow.part.beam',
  diverter: 'pages.settings.securityPanel.approvalFlow.part.diverter',
  classifier: 'pages.settings.securityPanel.approvalFlow.part.classifier',
  cupKaRun: 'pages.settings.securityPanel.approvalFlow.part.cupKaRun',
  cupKaRefused: 'pages.settings.securityPanel.approvalFlow.part.cupKaRefused',
  chute: 'pages.settings.securityPanel.approvalFlow.part.chute',
  latch: 'pages.settings.securityPanel.approvalFlow.part.latch',
  comb: 'pages.settings.securityPanel.approvalFlow.part.comb',
  sorter: 'pages.settings.securityPanel.approvalFlow.part.sorter',
  press: 'pages.settings.securityPanel.approvalFlow.part.press',
  reject: 'pages.settings.securityPanel.approvalFlow.part.reject',
  selector: 'pages.settings.securityPanel.approvalFlow.part.selector',
  final: 'pages.settings.securityPanel.approvalFlow.part.final',
  cupCrewRun: 'pages.settings.securityPanel.approvalFlow.part.cupCrewRun',
  cupCrewRefused: 'pages.settings.securityPanel.approvalFlow.part.cupCrewRefused',
  card: 'pages.settings.securityPanel.approvalFlow.part.card',
}

export const DECIDED_KEY: Record<DecidedBy['kind'], string> = {
  scope: 'pages.settings.securityPanel.approvalFlow.decided.scope',
  classifier: 'pages.settings.securityPanel.approvalFlow.decided.classifier',
  crewDenyRows: 'pages.settings.securityPanel.approvalFlow.decided.crew_deny_rows',
  hook: 'pages.settings.securityPanel.approvalFlow.decided.hook',
  latch: 'pages.settings.securityPanel.approvalFlow.decided.latch',
  readOnly: 'pages.settings.securityPanel.approvalFlow.decided.read_only',
  afm: 'pages.settings.securityPanel.approvalFlow.decided.afm',
  mode: 'pages.settings.securityPanel.approvalFlow.decided.mode',
  hookAsk: 'pages.settings.securityPanel.approvalFlow.decided.hook_ask',
}

export const STEP_KEY: Record<StepMsg, string> = {
  call: 'pages.settings.securityPanel.approvalFlow.step.call',
  rules_some: 'pages.settings.securityPanel.approvalFlow.step.rules_some',
  rules_none: 'pages.settings.securityPanel.approvalFlow.step.rules_none',
  merge_none: 'pages.settings.securityPanel.approvalFlow.step.merge_none',
  merge_win: 'pages.settings.securityPanel.approvalFlow.step.merge_win',
  div_deny: 'pages.settings.securityPanel.approvalFlow.step.div_deny',
  div_allow: 'pages.settings.securityPanel.approvalFlow.step.div_allow',
  div_evaluate: 'pages.settings.securityPanel.approvalFlow.step.div_evaluate',
  div_ask: 'pages.settings.securityPanel.approvalFlow.step.div_ask',
  cls_unsafe: 'pages.settings.securityPanel.approvalFlow.step.cls_unsafe',
  cls_safe: 'pages.settings.securityPanel.approvalFlow.step.cls_safe',
  cls_unsure: 'pages.settings.securityPanel.approvalFlow.step.cls_unsure',
  handoff: 'pages.settings.securityPanel.approvalFlow.step.handoff',
  handoff_auto: 'pages.settings.securityPanel.approvalFlow.step.handoff_auto',
  handoff_consent: 'pages.settings.securityPanel.approvalFlow.step.handoff_consent',
  handoff_both: 'pages.settings.securityPanel.approvalFlow.step.handoff_both',
  latch_locked: 'pages.settings.securityPanel.approvalFlow.step.latch_locked',
  latch_ignored: 'pages.settings.securityPanel.approvalFlow.step.latch_ignored',
  latch_open: 'pages.settings.securityPanel.approvalFlow.step.latch_open',
  deny_match: 'pages.settings.securityPanel.approvalFlow.step.deny_match',
  deny_none: 'pages.settings.securityPanel.approvalFlow.step.deny_none',
  read_approve: 'pages.settings.securityPanel.approvalFlow.step.read_approve',
  read_locked: 'pages.settings.securityPanel.approvalFlow.step.read_locked',
  read_pass: 'pages.settings.securityPanel.approvalFlow.step.read_pass',
  hook_block: 'pages.settings.securityPanel.approvalFlow.step.hook_block',
  hook_pass: 'pages.settings.securityPanel.approvalFlow.step.hook_pass',
  hook_none: 'pages.settings.securityPanel.approvalFlow.step.hook_none',
  mode_locked: 'pages.settings.securityPanel.approvalFlow.step.mode_locked',
  mode_already: 'pages.settings.securityPanel.approvalFlow.step.mode_already',
  mode_runs: 'pages.settings.securityPanel.approvalFlow.step.mode_runs',
  mode_afm_untagged: 'pages.settings.securityPanel.approvalFlow.step.mode_afm_untagged',
  mode_card: 'pages.settings.securityPanel.approvalFlow.step.mode_card',
  end_ka_refused: 'pages.settings.securityPanel.approvalFlow.step.end_ka_refused',
  end_ka_blocked: 'pages.settings.securityPanel.approvalFlow.step.end_ka_blocked',
  end_ka_runs: 'pages.settings.securityPanel.approvalFlow.step.end_ka_runs',
  end_crew_deny: 'pages.settings.securityPanel.approvalFlow.step.end_crew_deny',
  end_crew_hook: 'pages.settings.securityPanel.approvalFlow.step.end_crew_hook',
  end_crew_runs: 'pages.settings.securityPanel.approvalFlow.step.end_crew_runs',
  end_card: 'pages.settings.securityPanel.approvalFlow.step.end_card',
}
