// Shipping UI copy travels with the frontend even when a host serves a stale locales endpoint.
export const UX_LOCALE_FALLBACK = Object.freeze({"zh-CN":{"ux.detail.background":"后台小任务","ux.detail.chosen_model":"最终选择","ux.detail.error":"发生的问题","ux.detail.events":"运行事件（{v0}）","ux.detail.first_reply":"首次回复耗时","ux.detail.fixed":"指定模型","ux.detail.group_id":"记录标识","ux.detail.model_details":"模型选择与思考设置","ux.detail.model_unknown":"未记录模型","ux.detail.overview":"基本情况","ux.detail.raw_json":"查看原始数据（JSON）","ux.detail.requested_model":"请求的模型","ux.detail.retry":"重试 / 备用模型","ux.detail.route_details":"高级选模信息","ux.detail.source":"模型选择方式","ux.detail.technical":"技术标识与事件","ux.detail.thinking":"思考设置","ux.detail.title":"本次请求","ux.detail.usage":"Token 用量","ux.recovery.description":"这里只显示发生重试、恢复或重新规划的执行。没有记录通常表示近期未发生这些情况。","ux.recovery.entry_title":"需要恢复的执行","ux.recovery.no_entries":"近期没有恢复记录","ux.recovery.no_entries_detail":"只有发生重试、恢复或重新计划的执行才会出现在这里。","ux.recovery.title":"恢复情况","ux.recovery.view_request":"查看对应请求","ux.runtime.description":"按一次执行或会话汇总系统事件，通常无需查看。遇到异常时，可展开技术信息排查。","ux.runtime.event":"事件 {v0}","ux.runtime.event_count":"记录了 {v0} 个事件","ux.runtime.inspect":"查看过程","ux.runtime.other":"记录 {v0}","ux.runtime.run":"执行 {v0}","ux.runtime.session":"会话 {v0}","ux.runtime.title":"执行过程","ux.runtime.turn":"请求 {v0}","ux.work.attention":"有执行记录需要留意","ux.work.attention_note":"请核对异常执行的实际结果；这里只提供线索，不代替 Crew 判断任务是否完成。","ux.work.check":"需要人工确认","ux.work.description":"只展示能与 BYO 执行记录对应的 Crew 任务；完整任务计划请到 KiroCrew 查看。","ux.work.diagnostics":"执行提醒","ux.work.empty_explain":"当前没有与 BYO 记录明确关联的 Crew 任务。这不意味着 Crew 没有运行任务，也不代表发生错误。","ux.work.empty_title":"目前没有关联任务","ux.work.execution":"执行","ux.work.execution_details":"查看执行明细","ux.work.last_updated":"最近活动：{v0}","ux.work.linked":"已关联任务","ux.work.scope_note":"只有宿主主动传来关联信息时，BYO 才会显示对应任务。","ux.work.task_ref":"任务 {v0}","ux.work.technical":"技术诊断与未关联执行","ux.work.title":"关联任务","records.center.crew_context_title":"记录与统计说明","records.center.crew_context_note":"这里统计 BYO 实际收到的 Provider 请求与累计 Token；Crew 开发者页面的“上下文已用/窗口”表示会话某个时点的上下文占用。两者不是同一指标，不能要求数字相等。核对同一请求时，请对照时间、实际模型与本页详情中的会话/请求标识；尚未获得 Crew 的可靠会话关联时，不会自动拼接。"},"zh-TW":{"ux.detail.background":"背景小任務","ux.detail.chosen_model":"最終選擇","ux.detail.error":"發生的問題","ux.detail.events":"執行事件（{v0}）","ux.detail.first_reply":"首次回覆耗時","ux.detail.fixed":"指定模型","ux.detail.group_id":"紀錄識別","ux.detail.model_details":"模型選擇與思考設定","ux.detail.model_unknown":"未記錄模型","ux.detail.overview":"基本情況","ux.detail.raw_json":"查看原始資料（JSON）","ux.detail.requested_model":"要求的模型","ux.detail.retry":"重試 / 備用模型","ux.detail.route_details":"進階選模資訊","ux.detail.source":"模型選擇方式","ux.detail.technical":"技術識別與事件","ux.detail.thinking":"思考設定","ux.detail.title":"本次請求","ux.detail.usage":"Token 用量","ux.recovery.description":"只列出發生重試、恢復或重新規劃的執行。沒有紀錄通常表示近期未發生。","ux.recovery.entry_title":"需要恢復的執行","ux.recovery.no_entries":"近期沒有恢復紀錄","ux.recovery.no_entries_detail":"只有發生重試、恢復或重新規劃的執行才會出現在這裡。","ux.recovery.title":"恢復情況","ux.recovery.view_request":"查看對應請求","ux.runtime.description":"依執行或會話彙總系統事件。通常不必查看；遇到異常時可展開技術資訊。","ux.runtime.event":"事件 {v0}","ux.runtime.event_count":"記錄了 {v0} 個事件","ux.runtime.inspect":"查看過程","ux.runtime.other":"紀錄 {v0}","ux.runtime.run":"執行 {v0}","ux.runtime.session":"會話 {v0}","ux.runtime.title":"執行過程","ux.runtime.turn":"請求 {v0}","ux.work.attention":"有執行紀錄需要留意","ux.work.attention_note":"請核對異常執行的實際結果；這裡提供線索，不能取代 Crew 判定完成狀態。","ux.work.check":"需要人工確認","ux.work.description":"只顯示與 BYO 執行紀錄明確關聯的 Crew 任務；完整任務計畫請至 KiroCrew 查看。","ux.work.diagnostics":"執行提醒","ux.work.empty_explain":"目前沒有與 BYO 紀錄明確關聯的 Crew 任務。這不代表 Crew 沒有任務，也不表示發生錯誤。","ux.work.empty_title":"目前沒有關聯任務","ux.work.execution":"執行","ux.work.execution_details":"查看執行明細","ux.work.last_updated":"最近活動：{v0}","ux.work.linked":"已關聯任務","ux.work.scope_note":"只有宿主主動傳來關聯資訊時，BYO 才顯示對應任務。","ux.work.task_ref":"任務 {v0}","ux.work.technical":"技術診斷與未關聯執行","ux.work.title":"關聯任務","records.center.crew_context_title":"記錄與統計說明","records.center.crew_context_note":"這裡統計 BYO 實際收到的 Provider 請求與累計 Token；Crew 開發者頁面的「上下文已用／視窗」表示工作階段某一時點的上下文占用。兩者不是同一指標，不能要求數字相等。核對相同請求時，請對照時間、實際模型與本頁詳細資料中的工作階段／請求識別碼；若尚無可靠的 Crew 關聯資訊，不會自動配對。"},"en":{"ux.detail.background":"Background task","ux.detail.chosen_model":"Selected model","ux.detail.error":"What went wrong","ux.detail.events":"Runtime events ({v0})","ux.detail.first_reply":"First response","ux.detail.fixed":"Selected model","ux.detail.group_id":"Record ID","ux.detail.model_details":"Model selection and reasoning","ux.detail.model_unknown":"Model not recorded","ux.detail.overview":"At a glance","ux.detail.raw_json":"Raw data (JSON)","ux.detail.requested_model":"Requested model","ux.detail.retry":"Retries / fallback","ux.detail.route_details":"Advanced routing details","ux.detail.source":"Selection method","ux.detail.technical":"Technical IDs and events","ux.detail.thinking":"Reasoning settings","ux.detail.title":"Request details","ux.detail.usage":"Token usage","ux.recovery.description":"Only executions that were retried, resumed, or replanned appear here. An empty list usually means none were recorded recently.","ux.recovery.entry_title":"Execution needing recovery","ux.recovery.no_entries":"No recent recovery events","ux.recovery.no_entries_detail":"Only executions with retries, resumes, or replanning appear here.","ux.recovery.title":"Recovery","ux.recovery.view_request":"View related request","ux.runtime.description":"System events grouped by execution or session. Usually no action is needed; expand technical details when diagnosing a problem.","ux.runtime.event":"Event {v0}","ux.runtime.event_count":"{v0} events recorded","ux.runtime.inspect":"Inspect","ux.runtime.other":"Record {v0}","ux.runtime.run":"Run {v0}","ux.runtime.session":"Session {v0}","ux.runtime.title":"Execution events","ux.runtime.turn":"Request {v0}","ux.work.attention":"Some executions need attention","ux.work.attention_note":"Verify the actual result of unusual executions. This view provides evidence, not a definitive Crew task status.","ux.work.check":"Need confirmation","ux.work.description":"Shows Crew tasks explicitly linked to BYO execution records. Manage full task plans in KiroCrew.","ux.work.diagnostics":"Execution alerts","ux.work.empty_explain":"No Crew tasks are explicitly linked to the current BYO records. This does not mean Crew has no tasks or that an error occurred.","ux.work.empty_title":"No linked tasks right now","ux.work.execution":"Execution","ux.work.execution_details":"View execution details","ux.work.last_updated":"Last activity: {v0}","ux.work.linked":"Linked tasks","ux.work.scope_note":"BYO shows linked tasks only when Crew explicitly supplies the connection.","ux.work.task_ref":"Task {v0}","ux.work.technical":"Technical diagnostics and unlinked runs","ux.work.title":"Linked tasks","records.center.crew_context_title":"Records and usage explained","records.center.crew_context_note":"This page totals the provider requests and tokens BYO actually observed. Crew’s developer Context used/window is a point-in-time session occupancy estimate, not cumulative provider usage; the numbers should not be forced to match. Compare time, served model and session/turn IDs when checking a request. BYO will not invent a Crew session link when no reliable link exists."},"ja":{"ux.detail.background":"バックグラウンド処理","ux.detail.chosen_model":"選択モデル","ux.detail.error":"問題の内容","ux.detail.events":"実行イベント（{v0}）","ux.detail.first_reply":"初回応答時間","ux.detail.fixed":"指定モデル","ux.detail.group_id":"記録 ID","ux.detail.model_details":"モデル選択と思考設定","ux.detail.model_unknown":"モデル記録なし","ux.detail.overview":"概要","ux.detail.raw_json":"元データ（JSON）","ux.detail.requested_model":"要求モデル","ux.detail.retry":"再試行 / 代替","ux.detail.route_details":"詳細ルーティング","ux.detail.source":"選択方法","ux.detail.technical":"技術 ID とイベント","ux.detail.thinking":"思考設定","ux.detail.title":"リクエスト詳細","ux.detail.usage":"トークン使用量","ux.recovery.description":"再試行・再開・再計画した実行だけを表示します。空欄の場合、最近は記録がありません。","ux.recovery.entry_title":"復旧対象の実行","ux.recovery.no_entries":"最近の復旧記録はありません","ux.recovery.no_entries_detail":"再試行・再開・再計画が行われた実行だけが表示されます。","ux.recovery.title":"復旧履歴","ux.recovery.view_request":"関連リクエストを見る","ux.runtime.description":"実行またはセッションごとの内部イベントです。通常は確認不要で、障害調査時のみ詳細を開いてください。","ux.runtime.event":"イベント {v0}","ux.runtime.event_count":"イベント {v0} 件","ux.runtime.inspect":"確認","ux.runtime.other":"記録 {v0}","ux.runtime.run":"実行 {v0}","ux.runtime.session":"セッション {v0}","ux.runtime.title":"実行履歴","ux.runtime.turn":"リクエスト {v0}","ux.work.attention":"確認が必要な実行があります","ux.work.attention_note":"異常な実行の結果を確認してください。この画面だけではタスク完了を判定できません。","ux.work.check":"要確認","ux.work.description":"BYO の実行記録と明示的に関連付けられた Crew タスクのみ表示します。タスク管理は KiroCrew で行ってください。","ux.work.diagnostics":"実行上の注意","ux.work.empty_explain":"現在の BYO 記録に関連付けられた Crew タスクはありません。Crew 側でタスクがない、またはエラーがあることを意味しません。","ux.work.empty_title":"関連タスクはありません","ux.work.execution":"実行","ux.work.execution_details":"実行詳細を見る","ux.work.last_updated":"最終更新：{v0}","ux.work.linked":"関連タスク","ux.work.scope_note":"Crew が関連情報を明示的に送信した場合のみ表示します。","ux.work.task_ref":"タスク {v0}","ux.work.technical":"技術診断と未関連の実行","ux.work.title":"関連タスク","records.center.crew_context_title":"記録と統計について","records.center.crew_context_note":"ここでは BYO が実際に観測した Provider リクエストと累計 Token を集計します。Crew の開発者画面にある使用済みコンテキスト／ウィンドウは、ある時点のセッション占有量で、累計使用量ではありません。数値が一致するとは限りません。同じリクエストは時刻・実行モデル・セッション／ターン ID で確認し、確実な紐付け情報がない場合は自動で関連付けません。"},"ko":{"ux.detail.background":"백그라운드 작업","ux.detail.chosen_model":"선택된 모델","ux.detail.error":"문제 내용","ux.detail.events":"실행 이벤트({v0})","ux.detail.first_reply":"첫 응답 시간","ux.detail.fixed":"지정 모델","ux.detail.group_id":"기록 ID","ux.detail.model_details":"모델 선택 및 추론 설정","ux.detail.model_unknown":"기록된 모델 없음","ux.detail.overview":"개요","ux.detail.raw_json":"원시 데이터(JSON)","ux.detail.requested_model":"요청 모델","ux.detail.retry":"재시도 / 대체","ux.detail.route_details":"고급 라우팅 정보","ux.detail.source":"선택 방식","ux.detail.technical":"기술 ID 및 이벤트","ux.detail.thinking":"추론 설정","ux.detail.title":"요청 상세","ux.detail.usage":"토큰 사용량","ux.recovery.description":"재시도, 재개, 재계획이 수행된 실행만 표시합니다. 비어 있으면 최근 기록이 없는 것입니다.","ux.recovery.entry_title":"복구가 필요한 실행","ux.recovery.no_entries":"최근 복구 내역이 없습니다","ux.recovery.no_entries_detail":"재시도, 재개 또는 재계획된 실행만 여기에 표시됩니다.","ux.recovery.title":"복구 내역","ux.recovery.view_request":"관련 요청 보기","ux.runtime.description":"실행 또는 세션별 내부 이벤트입니다. 일반적으로 확인할 필요가 없으며 문제 진단 시 상세 정보를 펼치세요.","ux.runtime.event":"이벤트 {v0}","ux.runtime.event_count":"이벤트 {v0}개","ux.runtime.inspect":"살펴보기","ux.runtime.other":"기록 {v0}","ux.runtime.run":"실행 {v0}","ux.runtime.session":"세션 {v0}","ux.runtime.title":"실행 과정","ux.runtime.turn":"요청 {v0}","ux.work.attention":"확인이 필요한 실행이 있습니다","ux.work.attention_note":"이상 실행의 실제 결과를 확인하세요. 이 화면만으로 Crew 작업 완료를 판단할 수 없습니다.","ux.work.check":"확인 필요","ux.work.description":"BYO 실행 기록과 명시적으로 연결된 Crew 작업만 표시합니다. 작업 관리는 KiroCrew에서 진행하세요.","ux.work.diagnostics":"실행 알림","ux.work.empty_explain":"현재 BYO 기록과 명시적으로 연결된 Crew 작업이 없습니다. Crew에 작업이 없거나 오류가 있다는 뜻은 아닙니다.","ux.work.empty_title":"연결된 작업이 없습니다","ux.work.execution":"실행","ux.work.execution_details":"실행 상세 보기","ux.work.last_updated":"최근 활동: {v0}","ux.work.linked":"연결된 작업","ux.work.scope_note":"Crew가 연결 정보를 명시적으로 제공한 경우에만 표시합니다.","ux.work.task_ref":"작업 {v0}","ux.work.technical":"기술 진단 및 미연결 실행","ux.work.title":"연결된 작업","records.center.crew_context_title":"기록 및 통계 안내","records.center.crew_context_note":"이 화면은 BYO가 실제로 관측한 Provider 요청과 누적 토큰을 집계합니다. Crew 개발자 화면의 사용 컨텍스트/창은 특정 시점의 세션 점유량으로, 누적 Provider 사용량과는 다릅니다. 숫자를 억지로 일치시키지 않습니다. 동일 요청은 시각, 실행 모델, 세션/턴 ID로 확인하며 신뢰할 수 있는 연결 정보가 없으면 자동으로 연결하지 않습니다."}})
// These labels must also resolve when a running Crew backend still serves an older locale payload.
export const RECORD_METRIC_FALLBACK = Object.freeze({
  "zh-CN": {
    "records.metric.first": "首条响应",
    "records.metric.latency": "耗时",
    "records.metric.model_usage": "模型用量",
    "records.metric.total": "总耗时"
  },
  "zh-TW": {
    "records.metric.first": "首則回應",
    "records.metric.latency": "耗時",
    "records.metric.model_usage": "模型用量",
    "records.metric.total": "總耗時"
  },
  "en": {
    "records.metric.first": "First response",
    "records.metric.latency": "Duration",
    "records.metric.model_usage": "Model usage",
    "records.metric.total": "Total"
  },
  "ja": {
    "records.metric.first": "初回応答",
    "records.metric.latency": "所要時間",
    "records.metric.model_usage": "モデル使用量",
    "records.metric.total": "合計"
  },
  "ko": {
    "records.metric.first": "첫 응답",
    "records.metric.latency": "소요 시간",
    "records.metric.model_usage": "모델 사용량",
    "records.metric.total": "전체"
  }
})
const RECORD_FORM_FALLBACK = Object.freeze({"en": {"records.form.title": "Form", "records.form.all": "All forms", "records.form.filter": "Filter by form", "records.form.direct": "Direct", "records.form.unknown": "Unknown", "records.form.search": "Search model, provider, source or form", "records.form.evidence": "Form evidence", "records.form.turn_route": "Recorded turn route", "records.form.background_route": "Recorded background route", "records.form.none": "No form"}, "zh-CN": {"records.form.title": "形态", "records.form.all": "全部形态", "records.form.filter": "按形态筛选", "records.form.direct": "直连", "records.form.unknown": "未知", "records.form.search": "搜索模型、供应商、来源或形态", "records.form.evidence": "形态依据", "records.form.turn_route": "本轮路由记录", "records.form.background_route": "后台选模记录", "records.form.none": "无形态"}, "zh-TW": {"records.form.title": "形態", "records.form.all": "全部形態", "records.form.filter": "依形態篩選", "records.form.direct": "直連", "records.form.unknown": "未知", "records.form.search": "搜尋模型、供應商、來源或形態", "records.form.evidence": "形態依據", "records.form.turn_route": "本輪路由紀錄", "records.form.background_route": "背景選模紀錄", "records.form.none": "無形態"}, "ja": {"records.form.title": "形態", "records.form.all": "すべての形態", "records.form.filter": "形態で絞り込み", "records.form.direct": "直接接続", "records.form.unknown": "不明", "records.form.search": "モデル、プロバイダー、出所、形態を検索", "records.form.evidence": "形態の根拠", "records.form.turn_route": "ターンのルーティング記録", "records.form.background_route": "バックグラウンドの選択記録", "records.form.none": "形態なし"}, "ko": {"records.form.title": "형태", "records.form.all": "모든 형태", "records.form.filter": "형태로 필터링", "records.form.direct": "직접 연결", "records.form.unknown": "알 수 없음", "records.form.search": "모델, 제공자, 출처 또는 형태 검색", "records.form.evidence": "형태 근거", "records.form.turn_route": "턴 라우팅 기록", "records.form.background_route": "백그라운드 선택 기록", "records.form.none": "형태 없음"}})
export function uiCopy(key,locale,serverMessages={},englishMessages={}){
  const server=serverMessages?.[key]
  const english=englishMessages?.[key]
  return (typeof server==='string'&&server.trim()&&server!==key?server:undefined) ?? RECORD_FORM_FALLBACK[locale]?.[key] ?? RECORD_METRIC_FALLBACK[locale]?.[key] ?? UX_LOCALE_FALLBACK[locale]?.[key] ?? (typeof english==='string'&&english.trim()&&english!==key?english:undefined) ?? RECORD_FORM_FALLBACK.en[key] ?? RECORD_METRIC_FALLBACK.en[key] ?? UX_LOCALE_FALLBACK.en[key] ?? key
}

// Current workspace labels and compact sidebar copy must travel with the UI.
export const WORKSPACE_COPY = Object.freeze({
  "zh-CN": {
    "account.type.api_billing": "API 账单",
    "model_workspace.directory": "模型目录",
    "model_workspace.capabilities": "能力抽屉",
    "mode.tiga.sidebar_description": "根据任务需求、模型能力与运行反馈动态选择执行模型，兼顾响应效率、推理质量与可靠性，让不同复杂度的任务采用合适的执行策略。",
    "mode.tiga.sidebar_description_medium": "根据任务需求、模型能力与运行反馈动态选模，兼顾响应效率、推理质量与可靠性，适应不同任务。",
    "mode.tiga.sidebar_description_compact": "按任务需求、模型能力及运行反馈动态选模，兼顾效率、质量与可靠性。",
    "mode.dyna.sidebar_description": "根据任务特点组织模型、子代理与复核。Miracle 灵活分工，Flash 均衡协调，Strong 深度攻坚，按需组织协作与结果验证。",
    "mode.dyna.sidebar_description_medium": "根据任务组织模型、子代理与复核，按需分工、协调执行并验证结果，兼顾效率与质量。",
    "mode.dyna.sidebar_description_compact": "按任务协调模型、子代理与复核，灵活分工并验证结果，兼顾效率与质量。",
    "mode.gaia.sidebar_description": "协调智能、专业工具、信息格式与现实环境，从务实闭环、能力互补到系统统筹与融合共创，发挥整体协同价值。",
    "mode.gaia.sidebar_description_medium": "协调智能、工具和环境，形成整体能力。",
    "mode.gaia.sidebar_description_compact": "协调智能、工具和环境，形成整体能力。",
    "task_workspace.models": "模型配置",
    "account.used_ratio": "已用比例",
    "sidebar.nav.overview": "系统总览",
    "sidebar.nav.providers": "供应商",
    "sidebar.nav.models": "模型",
    "sidebar.nav.modes": "模式",
    "sidebar.nav.accounts": "账户",
    "sidebar.nav.tasks": "任务",
    "sidebar.nav.records": "记录",
    "sidebar.nav.settings": "设置",
    "sidebar.nav.title": "管理",
    "sidebar.current_mode": "当前模式",
    "sidebar.runtime": "运行配置"
  },
  "zh-TW": {
    "account.type.api_billing": "API 帳單",
    "model_workspace.directory": "模型目錄",
    "model_workspace.capabilities": "能力抽屜",
    "mode.tiga.sidebar_description": "依據任務需求、模型能力與執行回饋動態選擇執行模型，兼顧回應效率、推理品質與可靠性，讓不同複雜度的任務採用合適的執行策略。",
    "mode.tiga.sidebar_description_medium": "依任務需求、模型能力與執行回饋動態選模，兼顧回應效率、推理品質與可靠性，適應不同任務。",
    "mode.tiga.sidebar_description_compact": "依任務需求、模型能力及執行回饋動態選模，兼顧效率、品質與可靠性。",
    "mode.dyna.sidebar_description": "依任務特性安排模型、子代理與複核。Miracle 靈活分工，Flash 均衡協調，Strong 深度攻堅，按需組織協作與結果驗證。",
    "mode.dyna.sidebar_description_medium": "依任務安排模型、子代理與複核，按需分工、協調執行並驗證結果，兼顧效率與品質。",
    "mode.dyna.sidebar_description_compact": "依任務協調模型、子代理與複核，靈活分工並驗證結果，兼顧效率與品質。",
    "mode.gaia.sidebar_description": "協調智慧、專業工具、資訊格式與現實環境，從務實閉環、能力互補到系統統籌與融合共創，發揮整體協同價值。",
    "mode.gaia.sidebar_description_medium": "協調智慧、工具與環境，形成整體能力。",
    "mode.gaia.sidebar_description_compact": "協調智慧、工具與環境，形成整體能力。",
    "task_workspace.models": "模型配置",
    "account.used_ratio": "已用比例",
    "sidebar.nav.overview": "系統總覽",
    "sidebar.nav.providers": "供應商",
    "sidebar.nav.models": "模型",
    "sidebar.nav.modes": "模式",
    "sidebar.nav.accounts": "帳戶",
    "sidebar.nav.tasks": "任務",
    "sidebar.nav.records": "記錄",
    "sidebar.nav.settings": "設定",
    "sidebar.nav.title": "管理",
    "sidebar.current_mode": "目前模式",
    "sidebar.runtime": "執行設定"
  },
  "en": {
    "account.type.api_billing": "API billing",
    "model_workspace.directory": "Model catalog",
    "model_workspace.capabilities": "Capabilities",
    "mode.tiga.sidebar_description": "Adapts model selection to task needs, model capabilities and execution feedback, balancing speed, reasoning quality and reliability.",
    "mode.tiga.sidebar_description_medium": "Routes tasks using model capabilities and feedback, balancing efficiency and reliability.",
    "mode.tiga.sidebar_description_compact": "Routes tasks to suitable models, balancing speed and reliability.",
    "mode.dyna.sidebar_description": "Coordinates models, subagents and review. Miracle divides work, Flash balances execution, and Strong tackles demanding tasks with review.",
    "mode.dyna.sidebar_description_medium": "Coordinates models, subagents and review, adapting teamwork to task complexity and quality needs.",
    "mode.dyna.sidebar_description_compact": "Coordinates models, subagents and review to suit each task.",
    "mode.gaia.sidebar_description": "Integrates intelligence, tools and the environment, from practical closure to coordinated delivery and co-creation.",
    "mode.gaia.sidebar_description_medium": "Integrates intelligence, tools and the environment.",
    "mode.gaia.sidebar_description_compact": "Integrates intelligence, tools and the environment.",
    "task_workspace.models": "Model configuration",
    "account.used_ratio": "Used percentage",
    "sidebar.nav.overview": "Overview",
    "sidebar.nav.providers": "Providers",
    "sidebar.nav.models": "Models",
    "sidebar.nav.modes": "Modes",
    "sidebar.nav.accounts": "Accounts",
    "sidebar.nav.tasks": "Tasks",
    "sidebar.nav.records": "Records",
    "sidebar.nav.settings": "Settings",
    "sidebar.nav.title": "Management",
    "sidebar.current_mode": "Current mode",
    "sidebar.runtime": "Runtime"
  },
  "ja": {
    "account.type.api_billing": "API 請求",
    "model_workspace.directory": "モデル一覧",
    "model_workspace.capabilities": "モデル能力",
    "mode.tiga.sidebar_description": "タスクの要件、モデルの能力、実行結果に応じてモデルを動的に選択し、応答効率、推論品質と信頼性のバランスを取ります。",
    "mode.tiga.sidebar_description_medium": "タスクの要件とモデルの能力、実行結果に応じて選択し、効率と信頼性を両立します。",
    "mode.tiga.sidebar_description_compact": "タスクとモデル能力に応じて選択し、効率と信頼性を両立。",
    "mode.dyna.sidebar_description": "タスクに応じてモデル、サブエージェント、レビューを連携。Miracle は分担、Flash は協調、Strong は難題と検証を重視します。",
    "mode.dyna.sidebar_description_medium": "タスクに応じてモデル、サブエージェント、レビューを連携。必要な分担を調整します。",
    "mode.dyna.sidebar_description_compact": "モデル・サブエージェント・検証を連携し、分担を調整。",
    "mode.gaia.sidebar_description": "知能、専門ツール、情報形式と現実環境を連携し、実用的な完結から相互補完、統括、共創へと総合力を高めます。",
    "mode.gaia.sidebar_description_medium": "知能、ツール、環境を連携し、総合力を高める。",
    "mode.gaia.sidebar_description_compact": "知能、ツール、環境を連携し、総合力を高める。",
    "task_workspace.models": "モデル設定",
    "account.used_ratio": "使用済みの割合",
    "sidebar.nav.overview": "システム概要",
    "sidebar.nav.providers": "プロバイダー",
    "sidebar.nav.models": "モデル",
    "sidebar.nav.modes": "モード",
    "sidebar.nav.accounts": "アカウント",
    "sidebar.nav.tasks": "タスク",
    "sidebar.nav.records": "記録",
    "sidebar.nav.settings": "設定",
    "sidebar.nav.title": "管理",
    "sidebar.current_mode": "現在のモード",
    "sidebar.runtime": "実行設定"
  },
  "ko": {
    "account.type.api_billing": "API 청구",
    "model_workspace.directory": "모델 목록",
    "model_workspace.capabilities": "모델 기능",
    "mode.tiga.sidebar_description": "작업 요구, 모델 역량과 실행 결과에 따라 모델을 동적으로 선택하고 응답 효율, 추론 품질과 신뢰성을 조율합니다.",
    "mode.tiga.sidebar_description_medium": "작업 요구, 모델 역량과 실행 결과에 따라 모델을 선택하고 효율과 신뢰성을 조율합니다.",
    "mode.tiga.sidebar_description_compact": "작업에 맞춰 모델을 선택하고 응답 효율과 신뢰성을 조율합니다.",
    "mode.dyna.sidebar_description": "작업에 맞춰 모델, 하위 에이전트와 검토를 조율합니다. Miracle은 분담, Flash는 협업, Strong은 어려운 작업과 검증에 집중합니다.",
    "mode.dyna.sidebar_description_medium": "작업에 맞춰 모델, 하위 에이전트와 검토를 조율하고 필요에 따라 협업합니다.",
    "mode.dyna.sidebar_description_compact": "작업에 맞춰 모델, 하위 에이전트와 검토를 조율합니다.",
    "mode.gaia.sidebar_description": "지능, 전문 도구, 정보 형식과 현실 환경을 연결하여 실용적 완결부터 역량 보완, 전체 조율과 공동 창작까지 통합 역량을 높입니다.",
    "mode.gaia.sidebar_description_medium": "지능, 도구와 환경을 연결해 통합 역량을 높입니다.",
    "mode.gaia.sidebar_description_compact": "지능, 도구와 환경을 연결해 통합 역량을 높입니다.",
    "task_workspace.models": "모델 설정",
    "account.used_ratio": "사용 비율",
    "sidebar.nav.overview": "시스템 개요",
    "sidebar.nav.providers": "공급자",
    "sidebar.nav.models": "모델",
    "sidebar.nav.modes": "모드",
    "sidebar.nav.accounts": "계정",
    "sidebar.nav.tasks": "작업",
    "sidebar.nav.records": "기록",
    "sidebar.nav.settings": "설정",
    "sidebar.nav.title": "관리",
    "sidebar.current_mode": "현재 모드",
    "sidebar.runtime": "실행 설정"
  }
})

export function workspaceCopy(key,locale){
  return WORKSPACE_COPY[locale]?.[key] ?? WORKSPACE_COPY.en[key]
}
