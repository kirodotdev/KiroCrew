"""Small, factual, per-turn KiroCrew context for the BYO provider boundary.

This is not an agent persona, a permission grant, or a durable session setting.
Only the current route decision and verified host tool names may be advertised.
"""
from __future__ import annotations

import re
from typing import Iterable


# Widget intent is a usability hint, not authority to invoke any Crew tool.
# Keep explicit library operations separate from inline UI rendering.
_VISUAL_TERMS = re.compile(
    r"(?:\b(?:widget|visuali[sz]e|interactive|dashboard|chart|diagram|infographic)\b"
    r"|小组件|小組件|可视化|視覺化|交互式|互動式|图表|圖表|信息图|資訊圖|对比图|對比圖|画.{0,16}图|畫.{0,16}圖|绘.{0,16}图|繪.{0,16}圖|动态看板|動態看板|动态仪表盘|動態儀表盤|实时看板|實時看板|实时仪表盘|實時儀表盤|实时组件|實時組件|实时图表|實時圖表|仪表盘|儀表盤|看板"
    r"|ウィジェット|可視化|図表|図を作|위젯|시각화|차트|다이어그램)",
    re.IGNORECASE,
)
_WIDGET_OPEN = re.compile(r"<mcwidget(?:\s[^>]*|)>", re.IGNORECASE)
_ARTIFACT_TERMS = re.compile(r"(?:\b(?:artifact|widget)\b|产物|產物|小组件|小組件|ウィジェット|アーティファクト|成果物|위젯|아티팩트|산출물)", re.IGNORECASE)

# Users should not need to know the host's special vocabulary to request UI.
_INTERACTION_TERMS = re.compile(
    r"(?:\b(?:intelligent\s*ui|live\s*widget|interactive|clickable|drag(?:gable)?|slider|sliders)\b"
    r"|交互|互動|点击|點擊|拖动|拖動|滑块|滑塊|滑杆|滑桿|调节参数|調節參數|可调参数|可調參數|实时更新|實時更新|自动刷新|自動刷新|筛选数据|篩選數據"
    r"|インタラクティブ|ドラッグ|スライダー|クリックできる|인터랙티브|드래그|슬라이더)",
    re.IGNORECASE,
)
_UI_TARGET_TERMS = re.compile(
    r"(?:\b(?:ui|interface|calculator|widget|chart|dashboard|graph|visualization|simulation)\b"
    r"|界面|介面|面板|看板|仪表盘|儀表盤|计算器|計算器|交互图|互動圖|图形|圖形|图表|圖表|函数图|函數圖|曲线|曲線|模拟器|模擬器"
    r"|画布|畫布|组件|組件|ウィジェット|画面|グラフ|計算機|위젯|계산기|화면)",
    re.IGNORECASE,
)
_EDIT_TERMS = re.compile(
    r"(?:\b(?:edit|modify|update|revise|change|tweak|continue|improve|adjust)\b"
    r"|修改|继续改|繼續改|接着改|接著改|调整|調整|改成|改一下|更新|优化|優化|完善|编辑|編輯|再改|改为|改為"
    r"|修正|直して|変更|修正して|수정|바꿔)",
    re.IGNORECASE,
)
_REFERENCE_TERMS = re.compile(
    r"(?:\b(?:above|previous|earlier|last|existing|that|it)\b"
    r"|上面|之前|刚才|剛才|那个|那個|这个|這個|原来|原來|刚做|剛做|上一版|前面|先前|那个图|那個圖"
    r"|さっき|前の|それ|아까|이전|그거)",
    re.IGNORECASE,
)
# Explicit "explain only" requests must not be turned into UI-building tasks.
_EXPLAIN_ONLY = re.compile(
    r"(?:^(?:为什么|為什麼|什么是|什麼是|解释一下|解釋一下|介绍一下|介紹一下|什么叫|什麼叫|what\s+is|what\s+are)"
    r"|(?:不要|不用|无需|無需|别|別|不需要|do not|don['’]t|no need to).{0,24}(?:生成|制作|创建|建立|build|create|render|做|widget|界面|UI))",
    re.IGNORECASE,
)


def has_recent_crew_widget(messages: object) -> bool:
    """Use only recent assistant output as evidence of an existing inline widget."""
    if not isinstance(messages, (list, tuple)):
        return False
    assistant_count = 0
    # Tool-heavy turns may contain dozens of messages between two user turns.
    # Limit both the scan size and assistant distance; never trust a user/tool
    # quoting a widget tag as evidence that Crew actually rendered one.
    for row in reversed(messages[-200:]):
        if not isinstance(row, dict) or row.get("role") != "assistant":
            continue
        assistant_count += 1
        content = row.get("content")
        if isinstance(content, str):
            # A partial streamed/cancelled tag is not evidence of a prior
            # widget. Even a complete pair is only a revision hint, not a
            # proof of rendering or an artifact identifier.
            opening = _WIDGET_OPEN.search(content)
            if opening and content.lower().find("</mcwidget>", opening.end()) >= 0:
                return True
        if assistant_count >= 12:
            break
    return False


def _is_widget_edit(text: str, *, recent_widget: bool) -> bool:
    if _EXPLAIN_ONLY.search(text) or not _EDIT_TERMS.search(text):
        return False
    return bool(
        (_UI_TARGET_TERMS.search(text) and _INTERACTION_TERMS.search(text))
        or (recent_widget and _REFERENCE_TERMS.search(text))
    )


def wants_crew_visual_artifact(text: str, *, recent_widget: bool = False) -> bool:
    """Hint at Crew UI affordances without mistaking them for tool grants."""
    message = str(text or "")[:8000].strip()
    if not message or _EXPLAIN_ONLY.search(message):
        return False
    return bool(
        _VISUAL_TERMS.search(message)
        or (_INTERACTION_TERMS.search(message) and _UI_TARGET_TERMS.search(message))
        or _is_widget_edit(message, recent_widget=recent_widget)
    )



# Delegation is a *tool-visibility* hint. Never create child sessions here.
# Prefer explicit parallel/background intent or a bounded, separable work plan.
_DELEGATE_TERMS = re.compile(
    r"(?:\b(?:subagent|sub-agent|delegate|delegation|parallel|in parallel|background task|spawn|concurrently)\b"
    r"|子代理|子智能体|子任務|子任务|分工|分头|並行|并行|同时处理|同時處理|后台执行|後台執行|交给.{0,12}(?:代理|agent)"
    r"|サブエージェント|並列で|バックグラウンド|서브에이전트|병렬)", re.IGNORECASE,
)
_DELEGATE_DENY = re.compile(
    r"(?:不要|不需要|不用|别|別|禁止|无需|無需|do not|don't|without|no need).{0,24}"
    r"(?:子代理|子智能体|并行|並行|分工|spawn|sub.?agent|delegate|parallel)", re.IGNORECASE,
)
# Give clearly independent investigations direct access even if the user
# did not know the product term "subagent" or explicitly ask for parallelism.
_INDEPENDENT_WORK = re.compile(
    r"(?:分别|分別|各自|各別|独立|獨立|separately|independently).{0,80}"
    r"(?:检查|檢查|排查|分析|研究|调查|調查|审查|審查|测试|測試|验证|驗證|review|research|test|analy[sz]e)",
    re.IGNORECASE,
)
_DELEGATE_EXPLAIN = re.compile(
    r"^(?:为什么|為什麼|为何|為何|什么是|什麼是|解释|解釋|介绍|介紹|如何使用|怎么用|怎麼用|why|what is|how does)",
    re.IGNORECASE,
)


# Status inspection is read-only. Do not offer a spawn just because a user
# mentions the word "subagent" while asking for a progress dashboard.
_SUBAGENT_SUBJECT = re.compile(
    r"(?:\b(?:sub.?agents?|crew\s+workers?)\b|子代理|子智能体|子智能體|子任务|子任務|子代理任务|子代理任務|"
    r"サブエージェント|서브에이전트)", re.IGNORECASE,
)
_SUBAGENT_STATUS = re.compile(
    r"(?:\b(?:status|progress|monitor|tracking|track|running|result|dashboard|list|overview)\b"
    r"|状态|狀態|进度|進度|监控|監控|查看|查詢|查询|跟踪|跟蹤|追踪|追蹤|看板|仪表盘|儀表盤|"
    r"运行中|運行中|完成情况|完成情況|结果|結果|正在做什么|正在做什麼|状況|進捗|監視|상태|진행)",
    re.IGNORECASE,
)
_SUBAGENT_CREATE = re.compile(
    r"(?:\b(?:spawn|delegate|launch|create|assign)\b|派(?:出|遣)?|创建|建立|新建|启动|啟動|分派|委派|"
    r"安排.{0,12}(?:子代理|子智能体)|让.{0,12}(?:子代理|子智能体))",
    re.IGNORECASE,
)
_DELEGATE_WORK = re.compile(
    r"(?:并行|並行|parallel|同时|同時).{0,50}(?:检查|檢查|分析|调查|調查|研究|处理|處理|执行|執行|审查|審查|review|analyze|investigate|work)",
    re.IGNORECASE,
)


def wants_crew_subagent_status(text: str) -> bool:
    """Recognize requests to inspect Crew child sessions without launching any."""
    message = str(text or "")[:8000].strip()
    return bool(message and _SUBAGENT_SUBJECT.search(message)
                and _SUBAGENT_STATUS.search(message)
                and not _DELEGATE_EXPLAIN.search(message))


def wants_crew_subagent_delegation(text: str) -> bool:
    """Prepare Crew's existing spawn tools for actual parallel work requests.

    The model and the host's permissions decide whether any spawn is warranted.
    Questions *about* subagents and explicit no-delegation requests stay inert.
    """
    message = str(text or "")[:8000].strip()
    if not message or _DELEGATE_DENY.search(message) or _DELEGATE_EXPLAIN.search(message):
        return False
    if (wants_crew_subagent_status(message) and not (
        _SUBAGENT_CREATE.search(message) or _INDEPENDENT_WORK.search(message)
        or _DELEGATE_WORK.search(message)
    )):
        return False
    return bool(_DELEGATE_TERMS.search(message) or _INDEPENDENT_WORK.search(message))


def prime_crew_subagent_intents(session: object, text: str) -> None:
    """Refresh both per-turn tool visibility decisions before model routing."""
    session.crew_subagent_tools_requested = wants_crew_subagent_delegation(text)
    session.crew_subagent_status_requested = wants_crew_subagent_status(text)


def crew_subagent_tool_names_for_turn(session: object, allowed: object) -> tuple[str, ...]:
    mcp = getattr(session, "mcp", None)
    if mcp is None or not hasattr(mcp, "crew_subagent_tool_names"):
        return ()
    spawn = bool(getattr(session, "crew_subagent_tools_requested", False))
    status = bool(getattr(session, "crew_subagent_status_requested", False))
    if not spawn and not status:
        return ()
    names = tuple(mcp.crew_subagent_tool_names(allowed=lambda binding: allowed(session, binding)))
    # Even a verified, permitted spawn_run must not be preloaded for a read-only
    # monitoring request. The MCP call path still performs its normal checks.
    return names if spawn else tuple(name for name in names
                                    if name == "mcp__kirocrew-core__spawn_list")


def wants_crew_artifact_tools(text: str) -> bool:
    """Explicit library/widget requests, not arbitrary local-file operations."""
    message = str(text or "")[:8000].strip()
    return bool(not _EXPLAIN_ONLY.search(message) and _ARTIFACT_TERMS.search(message))


def _safe_identifier(value: str) -> str:
    return re.sub(r"[^a-zA-Z0-9_.-]", "", str(value or ""))[:80]


def _delegation_guidance(user_text: str, tools: set[str]) -> list[str]:
    """Non-authoritative host guidance; only host grants allow actual spawns."""
    lines: list[str] = []
    # The verified Crew tool remains the only authority to start a child.
    # Even without an explicit request, remind the model to consider it for
    # genuinely independent, substantial tasks; no automatic child is started.
    lines.append(
        "For substantial, separable work that benefits from parallel execution, "
        "consider Crew-native subagents rather than doing every investigation serially. "
        "Do not delegate trivial work, repeat an existing BYO internal worker, "
        "or split dependent edits that need one writer. Host approval and tool grants apply."
    )
    if wants_crew_subagent_status(user_text):
        if "mcp__kirocrew-core__spawn_list" in tools:
            lines.append(
                "Crew-native subagent monitoring: the verified read-only spawn_list tool "
                "is available. Query it for actual current child status; do not launch "
                "new children merely to inspect progress. A dashboard may display these "
                "results as a snapshot, with its real observation time if available. "
                "Never invent progress percentages, timestamps or a live feed. "
                "Only claim live updates when Crew provides an authorized subscription."
            )
        else:
            lines.append(
                "Crew-native subagent status was requested, but no verified spawn_list "
                "tool is available. Do not invent active children or their progress."
            )
    if wants_crew_subagent_delegation(user_text):
        if "mcp__kirocrew-core__spawn_run" in tools:
            lines.append(
                "Crew-native delegation requested: the verified spawn_run tool is available. "
                "Use it for independent bounded subtasks when worthwhile, then reconcile child "
                "results before claiming completion. The host owns background sessions, cost, "
                "permissions and completion notifications; do not simulate a spawn in text."
            )
        else:
            lines.append(
                "Delegation may be useful, but no verified Crew spawn_run tool is available "
                "for this turn. Search the host tool catalogue if permitted; otherwise work "
                "normally without claiming a Crew subagent was started."
            )
    return lines


def crew_turn_context(
    *,
    agent_id: str = "",
    configured_mode: str = "",
    active_mode: str = "",
    active_type: str = "",
    concrete_model: bool = False,
    user_text: str = "",
    verified_tool_names: Iterable[str] = (),
    recent_widget: bool = False,
) -> str:
    """Construct factual host/product identity at the current turn boundary.

    When a concrete model is selected, a configured Mode is not a claim that
    its adaptive Type router is active. Crew owns the agent persona and grants.
    """
    tools = set(verified_tool_names)
    lines = [
        "Host application: KiroCrew (Kiro Crew).",
        "Execution backend: Kiro BYO, a third-party ACP Agent Harness inside KiroCrew.",
        "You are acting as the Crew agent/assistant in this session, not as a separate BYO chat product. "
        "Keep the Crew-projected agent name, persona and instructions when provided; "
        "do not invent an upstream provider's branded identity. If asked, explain the distinction "
        "between KiroCrew (host), Kiro BYO (backend), and the served AI model.",
    ]
    if agent_id:
        lines.append(f"Crew-projected agent id: {_safe_identifier(agent_id)}.")
    if concrete_model:
        lines.append(
            "Model selection: concrete model direct; Type adaptive routing is bypassed for this turn."
        )
        if configured_mode:
            lines.append(f"Configured BYO Mode (not active Type routing): {_safe_identifier(configured_mode)}.")
    elif active_mode and active_type:
        lines.append(
            f"Active BYO Mode: {_safe_identifier(active_mode)}; "
            f"active Type: {_safe_identifier(active_type)}. "
            "These are routing policies, not the model's personal identity."
        )
    else:
        lines.append("Active BYO Mode/Type was not verified for this turn; do not guess it.")

    # Always available: the model can understand paraphrases our small, fast
    # heuristic will never enumerate. This guidance does not expose new tools.
    lines.append(
        "When the user requests an interactive UI, clickable controls, sliders, "
        "a live chart/calculator, or revisions to an earlier interactive UI, "
        "recognize the intent from meaning, not the literal words 'widget'. "
        "Use KiroCrew's own inline widget rendering when available. "
        "For ordinary explanations or non-UI requests, answer normally; "
        "do not create a widget without the user's intent."
    )
    lines.extend(_delegation_guidance(user_text, tools))
    if wants_crew_visual_artifact(user_text, recent_widget=recent_widget):
        lines.append(
            "Crew visual deliverable requested: when the user wants something rendered directly "
            "in chat, prefer the host's inline <mcwidget title=\"...\">HTML</mcwidget> format "
            "over silently writing a local HTML file. Follow the host widget Skill if available. "
            "An inline widget is not the same as an arbitrary filesystem file. "
            "Interactive controls should work locally. Crew's documented data-action bridge "
            "prefills the composer and never auto-submits; do not invent other action "
            "bridges or bypass the host sandbox. "
            "Crew can auto-register completed inline widgets as artifacts; do not duplicate "
            "the same widget with artifact_save merely to render it. "
            "Do not claim it was saved until the host actually acknowledges it. "
            "Use real source data; never invent factual numeric scores for a comparison. "
            "Prefer a self-contained, reactive widget with functioning controls and responsive "
            "layout when the user wants interaction, not a static mockup. For live dashboards, "
            "connect only through supported, authorized Crew data sources; if there is no live "
            "subscription available, label the values as a snapshot and never fabricate a feed."
        )
        if "mcp__kirocrew-core__skill_search" in tools:
            lines.append(
                "Crew's verified skill_search tool is available: search for 'widgets' "
                "and optionally 'living-ui' to load the host's current format, "
                "theme, and accessibility guidance before building."
            )
        if "mcp__kirocrew-core__artifact_save" in tools:
            lines.append(
                "The verified Crew artifact_save tool is available for explicit persistent artifact "
                "requests; only call it when needed and permitted, not to duplicate an inline widget."
            )
        if _is_widget_edit(user_text, recent_widget=recent_widget):
            lines.append(
                "This is a widget revision: preserve existing controls and user data "
                "where possible. If the widget is a registered Crew artifact, "
                "inspect its actual identifier/version with host tools before updating it; "
                "otherwise revise and re-render the inline widget without claiming a save."
            )
    elif wants_crew_artifact_tools(user_text):
        lines.append(
            "Crew artifact request: use the verified host artifact MCP tools if supplied; "
            "discover missing tools via the provided tool-search mechanism. "
            "Do not equate local workspace files with registered Crew artifacts."
        )
    return "\n".join(lines)


def crew_artifact_tool_names_for_turn(session: object, allowed: object) -> tuple[str, ...]:
    """Reveal only the host's verified artifact capabilities on relevant turns."""
    mcp = getattr(session, "mcp", None)
    if not getattr(session, "crew_artifact_tools_requested", False) or mcp is None:
        return ()
    if not hasattr(mcp, "crew_artifact_tool_names"):
        return ()
    return tuple(mcp.crew_artifact_tool_names(allowed=lambda binding: allowed(session, binding)))


def extend_crew_context(
    base_context: str, session: object, config: object, decision: object,
    user_text: str, allowed: object,
) -> str:
    """Refresh turn-local host context after actual routing (never persist it)."""
    # The explicit zero-tool Crew utility projection already forbids all
    # interactive tools. Do not advertise widgets, artifact operations or
    # delegation just because the host's source transcript mentions them.
    # Keep the host's actual task, agent prompt, language rules and any
    # separately requested policy context intact. Knowledge extraction and
    # normal turns continue through the existing context path.
    from ..providers.admission import is_utility_round
    if is_utility_round(session, role="lead", tools=[]):
        session.crew_artifact_tools_requested = False
        session.crew_subagent_tools_requested = False
        session.crew_subagent_status_requested = False
        extra = (
            "Host application: KiroCrew. Execution backend: Kiro BYO. "
            "Crew-projected agent id: kirocrew-lite. "
            "This is a tool-free host task. Follow the host task's output contract "
            "and agent instructions; do not invent tool calls or claim external actions."
        )
        return "\n\n".join(part for part in (base_context, extra) if part)
    recent_widget = has_recent_crew_widget(getattr(session, "messages", ()))
    prime_crew_subagent_intents(session, user_text)
    session.crew_artifact_tools_requested = (
        wants_crew_artifact_tools(user_text)
        or _is_widget_edit(str(user_text or ""), recent_widget=recent_widget)
    )
    verified_tools: tuple[str, ...] = ()
    mcp = getattr(session, "mcp", None)
    if mcp is not None and hasattr(mcp, "host_capability_snapshot"):
        snapshot = mcp.host_capability_snapshot(allowed=lambda binding: allowed(session, binding))
        verified_tools = tuple(snapshot.get("available_tools") or ())
    extra = crew_turn_context(
        agent_id=str(getattr(getattr(session, "agent", None), "agent_id", "") or ""),
        configured_mode=str(getattr(config, "mode_pack", "") or ""),
        active_mode=str(getattr(decision, "pack", "") or "") if decision is not None else "",
        active_type=str(getattr(decision, "policy", "") or "") if decision is not None else "",
        concrete_model=decision is None,
        user_text=user_text,
        verified_tool_names=verified_tools,
        recent_widget=recent_widget,
    )
    return "\n\n".join(part for part in (base_context, extra) if part)


def crew_browser_action_requested(text: str) -> bool:
    """Detect an explicit browser action before waiting on Crew's tool schema.

    This controls catalogue readiness only; it does not grant permissions.
    """
    value = str(text or "").lower()
    browser = ("browser" in value or "浏览器" in value or "網頁" in value
               or "网页" in value or "網頁" in value or "网站" in value
               or "網站" in value or "web page" in value)
    action = any(word in value for word in (
        "打开", "打開", "访问", "訪問", "点击", "點擊", "操作", "控制",
        "输入", "輸入", "截图", "截圖", "导航", "導航", "浏览网页", "瀏覽網頁",
        "open", "navigate", "click", "interact", "screenshot", "control browser",
    ))
    return browser and action
