import test from 'node:test'
import {readAllUi} from './_ui_sources.mjs'
import assert from 'node:assert/strict'
import {readFileSync} from 'node:fs'
import {TASK_DECISION_MESSAGES, taskDecisionCopy} from '../ui/task_decision_locale.mjs'
import {workspaceCopy} from '../ui/ux_locale_fallback.mjs'
const src=readAllUi()
const trSource=src.slice(src.indexOf('function tr('),src.indexOf('function tOptional('))
const createTr=new Function('ACTIVE_UI_LOCALE','ACTIVE_MESSAGES','EN_MESSAGES','taskDecisionCopy','workspaceCopy',trSource+'\nreturn tr')
const required=["task_decision.title", "task_decision.description", "task_decision.model", "task_decision.local", "task_decision.method", "task_decision.cost", "task_decision.record_ai", "task_decision.record_fallback", "task_decision.record_local", "task_decision.record_skipped", "task_decision.reason", "task_decision.configured_model", "task_decision.fallback_reason", "task_decision.reason_manual_form", "task_decision.reason_manual_model", "task_decision.reason_manual_controls", "task_decision.reason_privacy", "task_decision.reason_host_options_pending", "task_decision.reason_background_or_delegated", "task_decision.reason_resume", "task_decision.reason_interrupted", "task_decision.reason_task_not_eligible", "task_decision.reason_decision_model_unavailable", "task_decision.reason_decision_model_unhealthy", "task_decision.reason_decision_transport_unavailable", "task_decision.reason_no_eligible_candidates", "task_decision.reason_decision_payload_unavailable", "task_decision.reason_invalid_decision", "task_decision.reason_route_not_admitted", "task_decision.reason_decision_invalid_output_budget", "task_decision.reason_decision_conflicting_output_budget", "task_decision.reason_no_eligible_decision", "task_decision.reason_ProviderError", "task_decision.reason_ValueError", "task_decision.reason_OSError", "task_decision.reason_TimeoutError", "task_decision.reason_RuntimeError", "task_decision.reason_TypeError", "task_decision.auto_default", "task_decision.fallback_badge"]
required.push(...["reason_decision_commercial_scope", "commercial_preflight", "background_scope_blocked", "background_admission_rejected", "background_missing_pin", "background_unavailable_pin", "dispatch", "dispatched", "not_dispatched", "queue_ms", "upstream_ms", "reason_queue_limit_reached", "reason_local_policy_invalid", "reason_local_state_unavailable", "reason_local_admission_failed", "reason_output_truncated", "reason_content_filtered", "reason_upstream_auth", "reason_upstream_request_rejected", "reason_upstream_rate_limit", "reason_upstream_timeout", "reason_upstream_overloaded", "reason_upstream_transport", "reason_XiaomiMiMoError", "reason_LocalAdmissionError"].map(k=>'task_decision.'+k))
for(const locale of ['zh-CN','zh-TW','en','ja','ko']){
  test(`Task decision uses translated text with complete and stale dictionaries: ${locale}`,()=>{
    const full=JSON.parse(readFileSync(new URL(`../src/kiro_byo/locales/${locale}.json`,import.meta.url),'utf8'))
    const en=TASK_DECISION_MESSAGES.en
    const stale={...full};delete stale['task_decision.description']
    assert.deepEqual(Object.keys(TASK_DECISION_MESSAGES[locale]).sort(),required.slice().sort())
    for(const key of required){
      assert.equal(TASK_DECISION_MESSAGES[locale][key],full[key])
      for(const dict of [full,stale,{}, {[key]:key},{[key]:'  '},{[key]:null}]){
        const tr=createTr(locale,dict,en,taskDecisionCopy,workspaceCopy)
        assert.equal(tr(key),full[key],key)
        assert.notEqual(tr(key),key)
        assert.equal(createTr(locale,dict,{},taskDecisionCopy,workspaceCopy)(key),full[key],key)
      }
      assert.equal(createTr(locale,{[key]:'custom translation'},en,taskDecisionCopy,workspaceCopy)(key),'custom translation')
    }
  })
}
test('Task page and routing records use the protected translation namespace',()=>{
  assert.match(src,/import \{taskDecisionCopy\} from '\.\/task_decision_locale\.mjs'/)
  assert.ok(src.includes("tr('task_decision.description')"))
  assert.ok(src.includes("tr(`task_decision.record_${status}`)"))
  assert.equal(taskDecisionCopy('task_decision.description','unknown',{},{}),TASK_DECISION_MESSAGES.en['task_decision.description'])
})
