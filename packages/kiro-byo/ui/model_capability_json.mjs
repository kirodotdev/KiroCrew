import {modelDisplayName} from './model_display.mjs'
/** Single current JSON research exchange for the existing eight capability-drawer groups.
 * This module neither probes a model nor changes routing. Imports are unverified
 * user declarations; read-only identity/source/verification data is never written.
 */
// JSON array keys avoid ambiguous provider/model pairs containing slashes.
// Display names are intentionally excluded: two deployments can share a name.
export const modelSelectionKey = (providerId,modelId) => JSON.stringify([providerId,modelId])
// Export applies to the entire selection, even if the current filter hides a
// selected model. Never resolve by display name or positional list index.
export function resolveSelectedModelRows(providers,selectedKeys){
  const index=new Map()
  for(const provider of providers||[]){
    for(const model of provider.models||[]){
      if(model.hidden)continue
      const key=modelSelectionKey(provider.id,model.id)
      if(!index.has(key))index.set(key,{provider,model,key})
    }
  }
  return (selectedKeys||[]).map(key=>index.get(key)).filter(Boolean)
}
// No checked models means the complete non-hidden catalogue, not an empty
// research request. An explicit selection keeps its original provider/model IDs.
export function resolveExportModelRows(providers,selectedKeys){
  const keys=(selectedKeys||[]).length?selectedKeys:(providers||[]).flatMap(provider=>
    (provider.models||[]).filter(model=>!model.hidden)
      .map(model=>modelSelectionKey(provider.id,model.id)))
  return resolveSelectedModelRows(providers,keys)
}
const LEGACY_RESEARCH_VERSION = 'kiro-byo-model-capabilities/v2'
export const CAPABILITY_RESEARCH_VERSION = 'kiro-byo-model-capabilities/v3'
const RESEARCH_STATES = ['confirmed','unsupported','not_applicable','undisclosed','conditional','unverified']
const isObject = value => value !== null && typeof value === 'object' && !Array.isArray(value)
const own = (value,key) => Object.prototype.hasOwnProperty.call(value,key)
const same = (a,b) => JSON.stringify(a) === JSON.stringify(b)

// In-file, read-only instructions for AI-assisted research. This metadata is
// deliberately NOT a model capability declaration and is never persisted.
// Keep the vocabulary sourced from the same UI groups as the capability drawer.
const GUIDE_TEXT={
  'zh-CN':{
    purpose:'给 AI 查资料后填写的 BYO 模型能力模板（与能力抽屉的全部 8 组、38 个字段一致）。',
    steps:[
      '先从 available_models 找到本机已连接的 provider_id 和 model_id；复制到 models 中，不要根据官网名称猜测连接 ID。每个模型复制一份完整的 groups 结构。',
      '逐字段核对可信的官方文档或当前账户的 API 返回。只有明确证据支持时才写值；资料缺失、模糊或相互冲突时保留 null。',
      '列表必须填下方提供的英文 ID，不要填中文标签；布尔值用 true/false，不能用字符串。上下文和输出上限的单位是 Tokens。',
      'false 只表示有可靠证据明确不支持；不确定时写 null。空数组也不是“不知道”，未知应写 null。',
      'sources 是只读历史与证据快照；不要修改，不会被导入。导入的数据仅作为用户声明，不代表已完成真实 API 验证。',
      '请同时在聊天回复中列出每个非 null 字段的资料链接和查证日期，供用户核对；不要凭型号名称推断能力。',
          '为每个已填写字段把最多 3 个可信的 HTTPS 资料链接放入同一模型的 research_sources[field]。这些链接只出现在导入差异预览中，不等于验证通过。',
      '导入前先在 BYO 的差异预览逐条确认；不确定的字段不要强行填写。'
    ],
    model_ids:'以下仅是当前 BYO 的可用模型身份参考，不包含 API Key；如果模型不在列表里，请先在 BYO 里添加/发现该模型。',
    null_rule:'null = 未知/不填写，导入时保持已有值；不是不支持或清空。',
    scopes:{capability:'模型能力的显式用户声明；未经过验证时，不能单凭填写结果绕过路由能力门槛。',profile:'补充资料属于未验证声明。显式专业协议仅选择已实现的 Adapter，仍须核实部署和获得执行权限。'},
    types:{list:'JSON 字符串数组；只能使用 allowed_values 内的 ID，无重复；task_types 最多 32 项，其它最多 12 项。',
      boolean:'JSON true / false，未知为 null。',bool:'JSON true / false，未知为 null。',
      positive:'正整数 1–4294967295。',int:'正整数 1–4294967295。',
      decimal:'非负十进制数字的字符串，例如 "1.25"，最多 8 位小数；不是 JSON 数值。',
      currency:'三个大写字母的 ISO 4217 货币代码，例如 USD。',
      api:'只能填写 allowed_values 的 ID。',status:'只能填写 allowed_values 的 ID。',speech:'选择 allowed_values 中已实现的 TTS 协议，仍需核实部署。',asr:'选择 allowed_values 中已实现的 ASR 协议，仍需核实部署。',media:'仅选择部署实际支持的协议；byo_media_v1 是 BYO 网关契约，不代表原生厂商 API。',video:'选择 allowed_values 中已实现的视频协议，仍需核实部署。',
      date:'YYYY-MM-DD 格式的真实日期。',name:'非空短字符串（最多 160 字符）。',note:'非空备注（最多 1000 字符）。'},
    read_only:'sources 下的 catalog_source / capability_evidence / manual_field_status / profile_field_status / review_history / verification_history 不能通过导入伪造或覆盖。',
    units:{context_window:'Tokens',max_output_tokens:'Tokens',reasoning_budget_max:'Tokens',requests_per_minute:'RPM',tokens_per_minute:'TPM',input_price_per_million:'每百万 Tokens',output_price_per_million:'每百万 Tokens'}
  },
  'zh-TW':{
    purpose:'供 AI 查證後填寫的 BYO 模型能力範本；對應能力側欄的 8 組、38 個欄位。',
    steps:['從 available_models 複製現有 provider_id / model_id，不要猜測。','只填有可靠文件或 API 證據的欄位；不明確維持 null。','清單使用 allowed_values 的 ID，布林值使用 true/false，勿寫成字串。','false 代表有證據確認不支援；未知不是 false，也不是空陣列。','sources 僅供參考，不會匯入；匯入內容是未驗證的使用者宣告。','請在對話中附上非 null 欄位的來源連結及查證日期。',
    '可將每項欄位的最多 3 個 HTTPS 參考連結放入 research_sources[field]；僅作差異審查，不代表驗證。','匯入前請檢查每項差異。'],
    model_ids:'目前 BYO 的模型連線 ID，非憑證；找不到模型時，先在 BYO 新增。',null_rule:'null = 未知，匯入時保留現有資料。',
    scopes:{capability:'能力宣告未經驗證時，不能單憑填寫結果繞過路由驗證。',profile:'補充資料屬未驗證宣告。明確專業協定僅選擇已實作的 Adapter，仍須確認部署與執行權限。'},
    types:{list:'字串陣列，僅用 allowed_values 的 ID，無重複；task_types 最多 32，其餘最多 12。',boolean:'true/false 或 null。',bool:'true/false 或 null。',positive:'正整數 1–4294967295。',int:'正整數 1–4294967295。',decimal:'非負十進位數字字串，最多 8 位小數，如 "1.25"。',currency:'3 個大寫英文字母的貨幣代碼，如 USD。',api:'allowed_values 的 ID。',status:'allowed_values 的 ID。',speech:'從 allowed_values 選取已實作的 TTS 協定，仍須確認部署。',asr:'從 allowed_values 選取已實作的 ASR 協定，仍須確認部署。',media:'僅選擇部署實際支援的協定；byo_media_v1 是 BYO 閘道契約，不代表原生廠商 API。',video:'從 allowed_values 選取已實作的影片協定，仍須確認部署。',date:'有效日期 YYYY-MM-DD。',name:'非空文字，最多 160 字元。',note:'非空註記，最多 1000 字元。'},
    read_only:'sources 是唯讀來源與驗證資料，不會匯入。',units:{context_window:'Tokens',max_output_tokens:'Tokens',reasoning_budget_max:'Tokens',requests_per_minute:'RPM',tokens_per_minute:'TPM',input_price_per_million:'每百萬 Tokens',output_price_per_million:'每百萬 Tokens'}
  },
  en:{
    purpose:'AI research guide for all 8 groups and 38 editable fields in the BYO capability drawer.',
    steps:['Copy provider_id and model_id from available_models, never infer connection IDs from public model names. Clone the full groups structure for each model.','Use reliable provider documentation or a scoped API response. Only fill values supported by evidence; leave unsupported/unconfirmed claims as null.','Arrays must use IDs in allowed_values, not translated labels. Booleans must be JSON true/false, not strings. Token limits use Tokens.','Use false only for confirmed lack of support; unknown means null, not false or an empty array.','sources is a read-only provenance snapshot; do not edit it. Imported values are user declarations, not verification.','Provide citations and research dates for every non-null field in your accompanying explanation.',
    'Optionally add up to 3 HTTPS citations per field under research_sources[field]. They appear only in the import preview, not as verified provider facts.','Review the import diff in BYO before applying.'],
    model_ids:'Connection-scoped IDs from this BYO installation, without secrets. Add a missing model to BYO before importing.',null_rule:'null = unknown/no change; import does not clear an existing value.',
    scopes:{capability:'Unverified manual capability declaration; filling it does not bypass runtime evidence checks.',profile:'Supplemental unverified metadata. Explicit specialist protocol bindings select only implemented task adapters after review and permission checks; they do not prove API entitlement.'},
    types:{list:'Array of unique allowed_values IDs; up to 32 task_types or 12 other entries.',boolean:'JSON true/false (or null if unknown).',bool:'JSON true/false (or null if unknown).',positive:'Positive integer 1–4294967295.',int:'Positive integer 1–4294967295.',decimal:'Non-negative decimal STRING, e.g. "1.25", up to 8 decimal places.',currency:'Three uppercase ISO 4217 currency letters, e.g. USD.',api:'One allowed_values ID.',status:'One allowed_values ID.',speech:'Choose an implemented TTS protocol ID and verify the deployment.',asr:'Choose an implemented ASR protocol ID and verify the deployment.',media:'Choose only a verified deployment protocol; byo_media_v1 requires a compatible BYO gateway, not an ordinary vendor API.',video:'Choose an implemented video protocol ID and verify the deployment.',date:'Real date YYYY-MM-DD.',name:'Non-empty text, up to 160 characters.',note:'Non-empty note, up to 1000 characters.'},
    read_only:'sources contains read-only discovery, manual status and verification history; it is never imported.',units:{context_window:'Tokens',max_output_tokens:'Tokens',reasoning_budget_max:'Tokens',requests_per_minute:'RPM',tokens_per_minute:'TPM',input_price_per_million:'per million Tokens',output_price_per_million:'per million Tokens'}
  },
  ja:{
    purpose:'BYO 能力パネルの全 8 グループ・38 項目を AI が調査して記入するためのガイド。',
    steps:['available_models にある provider_id / model_id を使い、公開モデル名から接続 ID を推測しない。','公式資料または該当 API の証拠がある項目だけ記入し、不明なら null のままにする。','配列には allowed_values の ID を指定し、真偽値は文字列ではなく true/false を使用する。','false は非対応が確認できた場合のみ。不明は null とし、空配列で代用しない。','sources は参照専用で、インポートされない。記入内容は未検証のユーザー申告である。','非 null の各項目について参照 URL と調査日を回答にも記載する。',
    '各項目の HTTPS 出典 URL（最大 3 件）を research_sources[field] に記録できます。差分確認用であり、検証済みの意味ではありません。','BYO の差分プレビューを確認してから確定する。'],
    model_ids:'この BYO に登録されている接続 ID の一覧。認証情報は含まれない。',null_rule:'null = 不明・変更しない（既存値を保持）。',
    scopes:{capability:'未検証の能力申告だけでは実行時の証拠チェックを回避できない。',profile:'未検証の補足情報。明示された専門プロトコルは実装済み Adapter のみを選択し、接続先の確認と実行許可が必要。'},
    types:{list:'allowed_values の ID のみを使う重複なしの配列。task_types は最大 32 件、その他は 12 件。',boolean:'JSON の true/false。不明は null。',bool:'JSON の true/false。不明は null。',positive:'正の整数 1–4294967295。',int:'正の整数 1–4294967295。',decimal:'小数を表す文字列（例: "1.25"）、小数点以下最大 8 桁。',currency:'3 文字の大文字通貨コード（例: USD）。',api:'allowed_values の ID。',status:'allowed_values の ID。',speech:'TTS の実装済みプロトコル ID を選び、接続先で確認する。',asr:'ASR の実装済みプロトコル ID を選び、接続先で確認する。',media:'接続先で確認済みのプロトコルのみ選択。byo_media_v1 は対応ゲートウェイ専用です。',video:'動画の実装済みプロトコル ID を選び、接続先で確認する。',date:'有効な日付 YYYY-MM-DD。',name:'空でない文字列、最大 160 文字。',note:'空でない備考、最大 1000 文字。'},
    read_only:'sources は読み取り専用の証拠・履歴情報で、インポートされない。',units:{context_window:'Tokens',max_output_tokens:'Tokens',reasoning_budget_max:'Tokens',requests_per_minute:'RPM',tokens_per_minute:'TPM',input_price_per_million:'100万 Tokens 当たり',output_price_per_million:'100万 Tokens 当たり'}
  },
  ko:{
    purpose:'BYO 능력 패널의 8개 그룹, 38개 편집 가능 필드를 AI가 조사하여 작성하기 위한 안내.',
    steps:['available_models에서 provider_id와 model_id를 복사하고 공개 모델 이름만으로 연결 ID를 추측하지 마세요.','공식 문서나 해당 API의 명확한 근거가 있는 값만 입력하고 불명확하면 null로 남겨 두세요.','배열에는 allowed_values의 ID를 사용하고 불리언은 문자열이 아닌 true/false로 작성하세요.','false는 미지원이 확인된 경우에만 쓰고, 모르면 null을 사용하세요. 빈 배열도 미확인의 의미가 아닙니다.','sources는 읽기 전용이며 가져오지 않습니다. 작성 값은 검증되지 않은 사용자 선언입니다.','null이 아닌 각 값의 출처 URL과 확인 날짜를 답변에 명시하세요.',
    '필드별 HTTPS 출처 URL 최대 3개를 research_sources[field]에 넣을 수 있습니다. 가져오기 미리보기에서만 보이며 검증 증거는 아닙니다.','BYO의 변경 사항 미리보기를 확인한 후 가져오세요.'],
    model_ids:'현재 BYO에 등록된 연결 ID이며 비밀 키는 포함하지 않습니다.',null_rule:'null = 알 수 없음/변경하지 않음. 기존 값을 유지합니다.',
    scopes:{capability:'미검증 능력 선언만으로 실행 검증 단계를 우회하지 않습니다.',profile:'미검증 보충 정보. 명시적 전문 프로토콜은 구현된 Adapter만 선택하며 배포 확인과 실행 권한이 필요합니다.'},
    types:{list:'중복 없는 allowed_values ID 배열. task_types 최대 32개, 기타 최대 12개.',boolean:'JSON true/false, 모르면 null.',bool:'JSON true/false, 모르면 null.',positive:'양의 정수 1–4294967295.',int:'양의 정수 1–4294967295.',decimal:'음수가 아닌 소수 문자열(예: "1.25"), 소수점 아래 최대 8자리.',currency:'대문자 3자리 통화 코드(예: USD).',api:'allowed_values의 ID.',status:'allowed_values의 ID.',speech:'구현된 TTS 프로토콜 ID를 선택하고 배포 환경에서 검증하세요.',asr:'구현된 ASR 프로토콜 ID를 선택하고 배포 환경에서 검증하세요.',media:'배포에서 확인한 프로토콜만 선택. byo_media_v1은 호환 게이트웨이 전용입니다.',video:'구현된 비디오 프로토콜 ID를 선택하고 배포 환경에서 검증하세요.',date:'유효한 날짜 YYYY-MM-DD.',name:'비어 있지 않은 문자열, 최대 160자.',note:'비어 있지 않은 메모, 최대 1000자.'},
    read_only:'sources는 읽기 전용인 근거 및 검증 기록이며 가져오지 않습니다.',units:{context_window:'Tokens',max_output_tokens:'Tokens',reasoning_budget_max:'Tokens',requests_per_minute:'RPM',tokens_per_minute:'TPM',input_price_per_million:'백만 Tokens당',output_price_per_million:'백만 Tokens당'}
  }
}
const ENUM_VALUES={
  api:['chat','responses','messages','embedding','rerank','image','audio','video','other'],
  status:['active','preview','legacy','deprecated','retired','unknown'],
  speech:['openai_audio_speech','chat_assistant_audio'],
  asr:['openai_audio_transcriptions'],
  media:['byo_media_v1','media_json_v1','openai_images_edits'],
  video:['openai_videos_async','openai_videos_async_json','cmr_videos_async'],
}
/** Create an AI-readable, non-importable field dictionary from the real editor schema. */
export function capabilityAiGuide(groups,settings={}){
  const locale=GUIDE_TEXT[settings.locale]?settings.locale:'en'
  const t=GUIDE_TEXT[locale],labels=settings.labels||{},optionLabels=settings.optionLabels||{}
  const available=(settings.availableModels||[]).slice(0,200).map(row=>({
    provider_id:String(row.provider_id||''),model_id:String(row.model_id||''),
    provider_name:String(row.provider_name||''),model_name:String(row.model_name||''),
  }))
  const fields=Object.fromEntries(groups.map(([group,rows])=>[group,
    Object.fromEntries(rows.map(([name,type,scope,options])=>{
      const ids=type==='list'?(options||[]):(options?.length?options:(ENUM_VALUES[type]||[]))
      return [name,{
        label:labels[name]||name,scope,type,nullable:true,
        rule:t.types[type]||'',
        ...(t.units[name]?{unit:t.units[name]}:{}),
        ...(ids.length?{allowed_values:ids.map(id=>({id,label:optionLabels[id]||id}))}:{}),
      }]
    }))
  ]))
  return {kind:'kiro-byo-ai-research-guide/v2',locale,purpose:t.purpose,
    steps:t.steps,null_rule:t.null_rule,scope_rules:t.scopes,
    available_models_note:t.model_ids,available_models:available,
    available_models_truncated:(settings.availableModels||[]).length>200,
    read_only_sources:t.read_only,fields}
}

// Internal read-only snapshot for v2 references and diff checks.
// This is NOT an importable/exportable JSON contract.
function currentCapabilityGroups(groups,provider,model){
  const manual=model?.manual_capabilities||{},notes=model?.profile_notes||{}
  const caps=model?.capabilities_preview||model?.capabilities||{}
  const thinking=caps.reasoning?.thinking||{},effort=caps.reasoning?.effort||{}
  const base={
    task_types:model?.task_types_preview||model?.task_types||null,
    input_modalities:caps.input_modalities??null,output_modalities:caps.output_modalities??null,
    tool_use:caps.tool_use??null,reasoning_supported:thinking.supported??null,
    reasoning_can_disable:thinking.can_disable??null,effort_supported_levels:effort.levels??null,
    effort_requires_thinking:effort.requires_thinking??null,
    context_window:caps.context_window??null,max_output_tokens:caps.max_output_tokens??null,
  }
  return Object.fromEntries(groups.map(([group,fields])=>[group,
    Object.fromEntries(fields.map(([field,type,scope,options])=>{
      const value=scope==='profile' ?
        (notes.field_status?.[field]==='active' ? notes.fields?.[field]??null : null) :
        (manual.field_status?.[field]==='active' ? manual.fields?.[field]??base[field] : base[field])
      return [field,validValue(field,type,value,options)?value:null]
    }))]))
}

/**
 * The previous sparse proposal contract remains importable. Full research
 * records are preview-only, with explicit apply flags translated to that same
 * validated write path. Old whole-snapshot formats remain rejected.
 */
const RESEARCH_ANSWER_METHOD={list:'multiple_choice',boolean:'yes_no',bool:'yes_no',
  api:'single_choice',status:'single_choice',speech:'single_choice',asr:'single_choice',video:'single_choice',media:'single_choice',positive:'positive_integer',int:'positive_integer',
  decimal:'decimal_string',currency:'currency_code',date:'date',name:'free_text',note:'free_text'}
export function capabilityResearchTemplate(groups,models=[],aiGuide=null){
  // The AI exchange contract stays English even if a caller passes a localized guide.
  // Model IDs, provider names, and current field values remain untouched.
  const supplied=aiGuide||capabilityAiGuide(groups)
  const guide=supplied.locale==='en'?supplied:capabilityAiGuide(groups,{
    locale:'en',availableModels:supplied.available_models||[]})
  return {schema_version:CAPABILITY_RESEARCH_VERSION,
    ai_fill_guide:{...guide,kind:'kiro-byo-ai-research-guide/v3',
      purpose:'Research every field in all eight capability groups for each connection-scoped model. Completeness is independent of known values and proposed edits.',
      fields:Object.fromEntries(Object.entries(guide.fields).map(([group,definitions])=>[group,
        Object.fromEntries(Object.entries(definitions).map(([field,definition])=>[field,{...definition,
          nullable:false,unknown_action:'record_status_without_value',
          answer_method:RESEARCH_ANSWER_METHOD[definition.type]||'free_text'}]))])),
      steps:[
        'Preserve every prefilled model, order, IDs, names, current and baseline_edit_revision. Research each provider/model deployment independently, not by display name or model family.',
        'Fill every existing research field exactly once. Do not delete any field. Use confirmed, unsupported, not_applicable, undisclosed, conditional or unverified. Never infer that an unlisted feature is unsupported.',
        'For a confirmed value, provide the correctly typed value and 1–3 HTTPS sources. Set apply=true only for an evidenced value you want to propose changing; otherwise false. A verified unchanged value still counts as researched.',
        'For unsupported, use false for a Boolean only when explicit evidence supports it; otherwise use null. For not_applicable, undisclosed, conditional and unverified, use null and apply=false. Explain unresolved conditions or non-applicability in note. All states except unverified require evidence. Unverified means not yet established, not a completed investigation.',
        'Check provider endpoint, region, plan, snapshot versus alias, modalities and actual API parameters. Keep conditional pricing (currency, input/output, cache, tiers, time), quotas, reasoning modes and sampling constraints in the relevant field note; do not invent a single global value.',
        'For open_weights and license distinguish complete weights, partial/base weights, repository, total/active parameters, license scope and deployment equivalence in the notes. Do not inherit a license or capability from a similar model name. Never treat open weights as proof of API equivalence.',
        'Citations must be real HTTPS sources with checked_on (YYYY-MM-DD) and source_type. They are unverified research claims, not runtime probes. Review differences in BYO before saving. Keep this JSON as the research archive; only explicitly applied values are persisted.'
      ],
      null_rule:'Null research value means no write. Do not use null to erase a current value. Empty arrays are not unknown.',
      read_only_sources:'current and baseline_edit_revision are immutable references. Only explicit apply=true records with allowed values are converted to manual changes.',
      response_contract:{kind:'complete-field-research',
        allowed_statuses:RESEARCH_STATES,
        allowed_source_types:['official_docs','provider_api','third_party'],
        preserve_prefilled_models:true,preview_only_provenance:true,
        research_shape:'research[field] = {status, value, apply, sources, note}; note is a single line of up to 1000 characters; each source is {url, checked_on, source_type}',
        important:'Every field must exist. Unverified fields remain incomplete. No research state or citation changes runtime verification. Only explicit apply=true with confirmed/unsupported values can become a change.'}},
    models:models.filter(row=>row?.provider&&row?.model).map(({provider,model})=>{
      const current=currentCapabilityGroups(groups,provider,model)
      delete current.sources
      return {provider_id:provider.id,model_id:model.id,
        provider_name:provider.name||'',model_name:modelDisplayName(model),
        ...(typeof model.edit_revision==='string'&&model.edit_revision?{baseline_edit_revision:model.edit_revision}:{}),
        current,research:Object.fromEntries(groups.flatMap(([,rows])=>rows.map(([field])=>
          [field,{status:'unverified',value:null,apply:false,sources:[],note:''}])))}
    })}
}

function validResearchUrl(text){
  if(typeof text!=='string'||text.length>512||/\s/.test(text))return false
  try{
    const url=new URL(text)
    return url.protocol==='https:'&&!!url.hostname&&!url.username&&!url.password&&
      !/\.(?:example|invalid|test|localhost)$/.test(url.hostname.toLowerCase())
  }catch(_){return false}
}
function validResearchDate(value){
  if(typeof value!=='string'||!/^\d{4}-\d{2}-\d{2}$/.test(value))return false
  const date=new Date(value+'T00:00:00Z')
  return Number.isFinite(date.getTime())&&date.toISOString().slice(0,10)===value
}
function validateResearchSources(sources,reference,min){
  if(!Array.isArray(sources)||sources.length<min||sources.length>3)
    throw new CapabilityImportError('source_count',`${reference}: 需要 ${min}–3 条 HTTPS 资料来源`,reference)
  const urls=[]
  for(const source of sources){
    exactKeys(source,['url','checked_on','source_type'],`${reference}.source`)
    if(!validResearchUrl(source.url)||!validResearchDate(source.checked_on)||
       !['official_docs','provider_api','third_party'].includes(source.source_type))
      throw new CapabilityImportError('source',`${reference}: 资料链接、日期或类型无效`,reference)
    if(urls.includes(source.url))throw new CapabilityImportError('duplicate_source',`${reference}: 重复资料链接`,reference)
    urls.push(source.url)
  }
  return urls
}
export class CapabilityImportError extends Error {
  constructor(code,message,detail=''){
    super(message)
    this.name='CapabilityImportError'
    this.code=code
    this.detail=detail
  }
}
function inspectResearchProposals(doc,groups,providers){
  exactKeys(doc,['schema_version','models',...(own(doc,'ai_fill_guide')?['ai_fill_guide']:[])],'document')
  if(own(doc,'ai_fill_guide')&&(!isObject(doc.ai_fill_guide)||
     doc.ai_fill_guide.kind!=='kiro-byo-ai-research-guide/v2'))
    throw new CapabilityImportError('guide','AI 填写说明格式不正确')
  if(!Array.isArray(doc.models)||!doc.models.length||doc.models.length>200)
    throw new CapabilityImportError('count','JSON 必须包含 1–200 个模型')
  const index=new Map((providers||[]).map(p=>[p.id,p]))
  const dictionary=new Map(groups.flatMap(([group,rows])=>
    rows.map(([field,type,scope,options])=>[field,{group,type,scope,options}])))
  const visited=new Set(),results=[]
  for(const entry of doc.models){
    exactKeys(entry,['provider_id','model_id','provider_name','model_name','proposals',
      ...(own(entry,'current')?['current']:[]),
      ...(own(entry,'baseline_edit_revision')?['baseline_edit_revision']:[])],'model')
    if(typeof entry.provider_id!=='string'||!entry.provider_id||
       typeof entry.model_id!=='string'||!entry.model_id||
       typeof entry.provider_name!=='string'||typeof entry.model_name!=='string')
      throw new CapabilityImportError('identity','模型身份必须填写 provider_id 和 model_id')
    const key=modelSelectionKey(entry.provider_id,entry.model_id)
    if(visited.has(key))throw new CapabilityImportError('duplicate_model','JSON 中存在重复模型',`${entry.provider_id} / ${entry.model_id}`)
    visited.add(key)
    const provider=index.get(entry.provider_id)
    const matches=(provider?.models||[]).filter(m=>m.id===entry.model_id)
    const reference=`${entry.provider_id} / ${entry.model_id}`
    if(matches.length>1)throw new CapabilityImportError('ambiguous_model',`模型身份不唯一：${reference}`,reference)
    if(!matches.length)throw new CapabilityImportError('missing_model',`当前连接找不到模型：${reference}`,reference)
    const model=matches[0]
    if(model.hidden)throw new CapabilityImportError('hidden_model',`${entry.model_id}: 隐藏模型不能导入，请先取消隐藏并重新导出`,entry.model_id)
    if(own(entry,'baseline_edit_revision')){
      if(typeof entry.baseline_edit_revision!=='string'||
         entry.baseline_edit_revision!==String(model.edit_revision||''))
        throw new CapabilityImportError('stale_revision',`${entry.model_id}: 能力信息已更新，请重新导出模板后再导入`,entry.model_id)
    }
    // A researcher's reference copy is never a write instruction. Verify only
    // structure; do not use it for diff calculation or for verified evidence.
    if(own(entry,'current')){
      exactKeys(entry.current,groups.map(([group])=>group),`${entry.model_id}.current`)
      for(const [group,rows] of groups)
        exactKeys(entry.current[group],rows.map(([field])=>field),`${entry.model_id}.current.${group}`)
    }
    if(!Array.isArray(entry.proposals)||entry.proposals.length>dictionary.size)
      throw new CapabilityImportError('proposal_count',`${entry.model_id}: 提案数量不合法`,entry.model_id)
    const changes=[],profileChanges=[],differences=[],uniqueFields=new Set()
    const currentGroups=currentCapabilityGroups(groups,provider,model)
    for(const proposal of entry.proposals){
      exactKeys(proposal,['field','value','sources',...(own(proposal,'note')?['note']:[])],`${entry.model_id}.proposal`)
      const field=proposal.field,definition=dictionary.get(field)
      const fieldReference=`${entry.model_id}.${String(field)}`
      if(!definition)throw new CapabilityImportError('unknown_field',`${fieldReference}: 不认识的能力字段`,fieldReference)
      if(uniqueFields.has(field))throw new CapabilityImportError('duplicate_field',`${fieldReference}: 重复提案`,fieldReference)
      uniqueFields.add(field)
      const {group,type,scope,options}=definition,value=proposal.value
      if(value===null||!validValue(field,type,value,options))
        throw new CapabilityImportError('value',`${fieldReference}: 值或类型不符合模板；未知字段应省略`,fieldReference)
      if(own(proposal,'note')&&(
        typeof proposal.note!=='string'||proposal.note.length>500||/[\x00-\x1f]/.test(proposal.note)))
        throw new CapabilityImportError('note',`${fieldReference}: 备注必须是最多 500 字的单行文本`,fieldReference)
      const urls=validateResearchSources(proposal.sources,fieldReference,1)
      const record=scope==='profile'?model.profile_notes:model.manual_capabilities
      const existing=record?.fields||{},status=record?.field_status||{}
      if(status[field]==='active'&&same(existing[field],value))continue
      if(scope!=='profile'&&!own(existing,field)&&same(currentGroups[group][field],value))continue
      const change={field,mode:'manual',value}
      if(scope==='profile')profileChanges.push(change)
      else changes.push(change)
      differences.push({group,field,previous:status[field]==='active'?existing[field]:null,
        value,conflict:status[field]==='active'&&!same(existing[field],value),
        researchSources:urls,checkedOn:proposal.sources.map(source=>source.checked_on),
        sourceTypes:proposal.sources.map(source=>source.source_type),
        researchNote:proposal.note||''})
    }
    results.push({provider,model,changes,profileChanges,differences})
  }
  return results
}

const ALLOWED = {
  api:new Set(['chat','responses','messages','embedding','rerank','image','audio','video','other']),
  status:new Set(['active','preview','legacy','deprecated','retired','unknown']),
  speech:new Set(['openai_audio_speech','chat_assistant_audio']),
  asr:new Set(['openai_audio_transcriptions']),
  media:new Set(['byo_media_v1','media_json_v1','openai_images_edits']),
  video:new Set(['openai_videos_async','openai_videos_async_json','cmr_videos_async']),
}
function validValue(field,type,value,options){
  if(value===null)return true
  if(type==='list')return Array.isArray(value)&&value.length<=(field==='task_types'?32:12)&&
    value.every(v=>typeof v==='string'&&options?.includes(v))&&new Set(value).size===value.length
  if(type==='boolean'||type==='bool')return typeof value==='boolean'
  if(type==='positive'||type==='int')return Number.isSafeInteger(value)&&value>0&&value<=4294967295
  if(type==='decimal')return typeof value==='string'&&/^(?:0|[1-9][0-9]{0,11})(?:\.[0-9]{1,8})?$/.test(value)
  if(type==='currency')return typeof value==='string'&&/^[A-Z]{3}$/.test(value)
  if(type==='api'||type==='status'||type==='speech'||type==='video'||type==='asr'||type==='media')return typeof value==='string'&&
    (options?.length?options.includes(value):ALLOWED[type].has(value))
  if(type==='date'){
    if(typeof value!=='string'||!/^\d{4}-\d{2}-\d{2}$/.test(value))return false
    const d=new Date(value+'T00:00:00Z')
    return Number.isFinite(d.getTime())&&d.toISOString().slice(0,10)===value
  }
  return typeof value==='string'&&value.trim()===value&&value.length>0&&
    value.length<=(type==='note'?1000:160)&&!/[\x00-\x1f]/.test(value)
}
function exactKeys(object,keys,where){
  if(!isObject(object)||Object.keys(object).length!==keys.length||
     Object.keys(object).some(k=>!keys.includes(k)))throw new CapabilityImportError('fields',`${where}: JSON 字段不符合固定模板`,where)
}

/** Review all research fields without persisting statuses or treating citations as probes.
 * The existing v2 validator is still the sole authority for manual writes and identity checks. */
function inspectCompleteResearch(doc,groups,providers){
  exactKeys(doc,['schema_version','models',...(own(doc,'ai_fill_guide')?['ai_fill_guide']:[])],'document')
  if(own(doc,'ai_fill_guide')&&(!isObject(doc.ai_fill_guide)||
      doc.ai_fill_guide.kind!=='kiro-byo-ai-research-guide/v3'))
    throw new CapabilityImportError('guide','AI 填写说明格式不正确')
  if(!Array.isArray(doc.models)||!doc.models.length||doc.models.length>200)
    throw new CapabilityImportError('count','JSON 必须包含 1–200 个模型')
  const dictionary=groups.flatMap(([group,rows])=>rows.map(([field,type,scope,options])=>({group,field,type,options})))
  const summaries=[]
  const models=doc.models.map(entry=>{
    exactKeys(entry,['provider_id','model_id','provider_name','model_name','research',
      ...(own(entry,'current')?['current']:[]),...(own(entry,'baseline_edit_revision')?['baseline_edit_revision']:[])],'model')
    exactKeys(entry.research,dictionary.map(row=>row.field),`${entry.model_id}.research`)
    const proposals=[],records=[]
    for(const {group,field,type,options} of dictionary){
      const record=entry.research[field],reference=`${entry.model_id}.${field}`
      exactKeys(record,['status','value','apply','sources','note'],reference)
      const {status,value,apply,sources,note}=record
      const fail=()=>{throw new CapabilityImportError('research_record',`${reference}: 研究状态、值或应用标记不合法`,reference)}
      if(!RESEARCH_STATES.includes(status)||typeof apply!=='boolean'||
         typeof note!=='string'||note.length>1000||/[\x00-\x1f]/.test(note))fail()
      validateResearchSources(sources,reference,status==='unverified'?0:1)
      if(status==='confirmed'){
        if(value===null||!validValue(field,type,value,options))fail()
      }else if(status==='unsupported'){
        if(value!==null&&(!['bool','boolean'].includes(type)||value!==false))fail()
      }else if(value!==null||apply)fail()
      if(!['confirmed','unverified'].includes(status)&&!note.trim())fail()
      if(apply){
        if(value===null||!['confirmed','unsupported'].includes(status))fail()
        // Notes can be longer in research than in the old proposal wire. The
        // full note is displayed in research review; only its bounded prefix
        // is copied into the existing diff, never written to the model record.
        proposals.push({field,value,sources,...(note?{note:note.slice(0,500)}:{})})
      }
      records.push({group,field,status,value,apply,sources,note})
    }
    summaries.push({total:records.length,reviewed:records.filter(r=>r.status!=='unverified').length,records})
    const {research,...identity}=entry
    return {...identity,proposals}
  })
  const results=inspectResearchProposals({schema_version:LEGACY_RESEARCH_VERSION,models},groups,providers)
  return results.map((row,i)=>({...row,research:summaries[i]}))
}
export function inspectCapabilityImport(doc,groups,providers){
  if(doc?.schema_version===CAPABILITY_RESEARCH_VERSION)return inspectCompleteResearch(doc,groups,providers)
  if(doc?.schema_version===LEGACY_RESEARCH_VERSION)return inspectResearchProposals(doc,groups,providers)
  throw new CapabilityImportError('schema_version','JSON 模板格式不匹配；请从当前 BYO 重新导出，已有模型资料不会删除')
}

export function reorderModelIds(modelIds,sourceId,targetId,after=false){
  if(!Array.isArray(modelIds)||sourceId===targetId||!modelIds.includes(sourceId)||!modelIds.includes(targetId))return null
  const ordered=modelIds.filter(id=>id!==sourceId)
  const position=ordered.indexOf(targetId)+(after?1:0)
  ordered.splice(position,0,sourceId)
  return same(ordered,modelIds)?null:ordered
}
