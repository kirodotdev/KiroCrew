"""Decision Engine stage; pure calculations, no ACP or session ownership."""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Sequence
from .context_budget import _token_estimate
from ..host.crew_context_probe import _routing_user_text

_CODE = re.compile(r"```|\b(?:code|coding|debug|refactor|compile|compiler|test|pytest|typescript|javascript|python|rust|java|c\+\+|sql|git)\b|代码|编程|调试|重构|编译|测试|程式碼|原始碼|程式|測試|編譯|重構|コード|プログラム|テスト|リファクタ|코드|프로그래밍|테스트|디버깅|리팩터링", re.I)
_COMPLEX = re.compile(r"\b(?:analy[sz]e|reason|prove|derive|architecture|design|investigate|compare|audit|research|multi[- ]?step)\b|分析|推理|证明|推导|架构|设计|调研|审计|比较|多步", re.I)
_SIMPLE = re.compile(r"\b(?:translate|rewrite|summari[sz]e|format|rename|spell|define|what is|who is)\b|翻译|改写|总结|格式化|改名|是什么|叫什么", re.I)
# Complexity must not hinge on an ever-growing vocabulary of task nouns.  The
# following grammar/shape markers are deliberately *not* semantic difficulty
# keywords: they identify that a request contains multiple clauses/constraints
# in several common writing systems, while the fallback structural signals
# (sentences, lists, code, quoted/structured data and information density) work
# for languages not named here as well.
_CLAUSE_JOIN = re.compile(
    r"\b(?:and|then|while|whereas|plus|also|after|before|und|dann|sowie|"
    r"et|puis|ainsi\s+que|y|luego|adem[aá]s|e|depois|и|затем)\b"
    r"|(?:并且|并|以及|同时|然后|而且|且|随后|並且|並|以及|同時|然後|隨後)"
    r"|(?:そして|それから|かつ|また|さらに|したうえで|した上で)"
    r"|(?:그리고|또한|및|하고|하며|한\s*뒤|이후)",
    re.I,
)
_SENTENCE_BREAK = re.compile(r"[.!?。！？；;]+|\n+")
_LIST_ITEM = re.compile(r"(?m)^\s*(?:[-*+•]|\d+[.)、]|[A-Za-z][.)])\s+")
_STRUCTURED_MARK = re.compile(r"(?:->|=>|==|!=|<=|>=|::|\|\||&&)|[：:]|[()（）\[\]【】{}<>《》“”\"']")
_DENSE_SCRIPT = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]")
_WORD = re.compile(r"[^\W_]+", re.UNICODE)


# Tool intent is deliberately separate from tool *availability*. Merely exposing
# tools to an agent must not force every turn onto a tool-capable model. These
# patterns only detect explicit external actions; general task complexity is
# handled independently below.
_TOOL_INTRINSIC = re.compile(
    r"\b(?:browse|look\s+up|web\s+search|search\s+(?:the\s+)?web|google|fetch\s+(?:the\s+)?url|download|upload|run\s+(?:the\s+)?command|execute\s+(?:the\s+)?command)\b"
    r"|(?:请|帮我|麻烦|去|需要你)?(?:联网|上网|浏览网页|搜索网页|检索网页|网上查|搜索一下|查一下)"
    r"|(?:ウェブ|Web|ネット)(?:で)?(?:検索|調べ)|検索して|調べて(?:ください|ほしい)|ブラウズして",
    re.I,
)
_TOOL_ACTION = re.compile(
    r"\b(?:open|read|inspect|check|review|audit|examine|look\s+at|take\s+a\s+look|find|locate|edit|modify|write|create|delete|remove|rename|list|scan|clean|cleanup|run|execute|query|send|schedule)\b"
    r"|(?:打开|读取|查看|看看|看一下|检查|审查|审计|查找|找出|找一下|编辑|修改|写入|创建|删除|移除|重命名|列出|扫描|清理|运行|执行|查询|发送|安排|審查|檢查|查閱|讀取|修改|寫入|新增|刪除)"
    r"|(?:開いて|読む|読んで|見て|見てください|確認して|調査して|監査して|探して|編集して|修正して|書き込|作成して|削除して|名前を変|一覧|スキャン|クリーンアップ|実行して|問い合わせ|送信して|予定)"
    r"|(?:검토|확인|수정|추가|삭제|실행|검색|조사|작성)(?:하|해|할)|(?:읽어|열어|고쳐)",
    re.I,
)
_TOOL_TARGET = re.compile(
    r"\b(?:file|folder|directory|path|repository|repo|codebase|workspace|drive|disk|storage|desktop|downloads?|appdata|terminal|shell|command|database|email|calendar|webpage|website|url|link|browser)\b"
    r"|(?:文件|文件夹|目录|路径|仓库|代码库|工作区|磁盘|硬盘|系统盘|盘符|存储|桌面|下载|终端|命令|数据库|邮件|邮箱|日历|网页|网站|链接|浏览器|檔案|資料夾|目錄|儲存庫|專案|資料庫)"
    r"|(?:ファイル|フォルダ|ディレクトリ|パス|リポジトリ|コードベース|ワークスペース|ドライブ|ディスク|ストレージ|デスクトップ|ダウンロード|ターミナル|シェル|コマンド|データベース|メール|カレンダー|ウェブページ|サイト|URL|リンク|ブラウザ)"
    r"|(?:파일|폴더|디렉터리|저장소|리포지토리|코드|프로젝트|작업\s*공간|데이터베이스|터미널|명령|웹사이트|브라우저)",
    re.I,
)
_TOOL_EXPLICIT = re.compile(r"\btool\b|工具|ツール", re.I)
_CONTINUE_CUE = re.compile(r"\b(?:continue|carry\s+on|keep\s+going|resume)\b|继续|接着|往下|続けて|再開して", re.I)
_PATH_OR_URL = re.compile(r"(?:https?://|file://|(?:^|\s)(?:[A-Za-z]:[\\/]|/)\S+|[A-Za-z]\s*(?:盘|ドライブ))", re.I)
_WRITE_ACTION = re.compile(
    r"\b(?:edit|modify|write|create|delete|remove|rename|refactor|fix|implement|commit|merge|deploy|install|uninstall|send|schedule)\b"
    r"|(?:编辑|修改|写入|创建|删除|移除|重命名|重构|修复|提交|合并|部署|安装|卸载|发送|安排|实现(?:一下|这个|功能|代码|方案|方法|接口|类|函数)|編輯|寫入|建立|刪除|修復|新增|部署|安裝)"
    r"|(?:編集|修正|書き込|作成|削除|名前を変|リファクタ|修復|コミット|マージ|デプロイ|インストール|送信|実装(?:して|を|する))"
    r"|(?:수정|추가|삭제|작성|구현|배포|설치|제거|리팩터링)(?:하|해|할)|고쳐",
    re.I,
)
_RISK_ACTION = re.compile(
    r"\b(?:production|prod|security|credential|secret|permission|delete|remove|deploy|payment|billing|database|migration|root|admin)\b"
    r"|(?:生产环境|线上|安全|凭据|密钥|权限|删除|部署|支付|账单|数据库|迁移|管理员|系统文件)"
    r"|(?:本番|セキュリティ|資格情報|秘密|権限|削除|デプロイ|支払|請求|データベース|移行|管理者)",
    re.I,
)
_LATENCY_CUE = re.compile(r"\b(?:quick|quickly|fast|brief|short|simple|just)\b|(?:快速|尽快|简单|简短|直接)|(?:早く|速く|簡単|短く)", re.I)
_BREADTH_CUE = re.compile(
    r"\b(?:all|every|whole|entire|across|compare|multiple|several|repository|codebase|global|comprehensive|audit)\b"
    r"|(?:全部|所有|全局|整个|多个|多份|比较|全面|仓库|代码库|审计|排查|全域|整個|多個|多份|比較|全面|儲存庫|審查)"
    r"|(?:全部|すべて|全体|複数|比較|包括的|リポジトリ|コードベース|監査)"
    r"|(?:전체|모든|여러|저장소|리포지토리|여러\s*모듈)",
    re.I,
)


@dataclass(frozen=True)
class RoutingSignals:
    prompt_chars: int
    history_chars: int
    history_messages: int
    has_image: bool
    tools_available: bool
    tools_required: bool
    reasoning_effort: str
    code_task: bool
    complexity: float
    estimated_input_tokens: int
    task_profile: str = "casual"
    breadth: float = 0.0
    parallelizability: float = 0.0
    risk: float = 0.0
    tool_intensity: float = 0.0
    write_intensity: float = 0.0
    context_demand: float = 0.0
    verification_value: float = 0.0
    latency_sensitivity: float = 0.0
    # Describes user intent, NOT native media attachments the ACP adapter can
    # handle. Output-generation intent never certifies a media-generation API.
    task_intents: tuple[str, ...] = ()
    # Current prompt and pinned system rows, plus known tool overhead.
    # None keeps legacy caller estimates usable without pretending to know the split.
    estimated_active_tokens: int | None = None

    @property
    def tools_expected(self) -> bool:
        """Compatibility alias for older policy/test callers.

        Historically this field meant "the agent has tools". It now means
        "this turn actually requires tool use". New code should use
        ``tools_required`` and ``tools_available`` explicitly.
        """
        return self.tools_required


def task_profile_for_signals(signals: "RoutingSignals") -> str:
    """Return one stable primary task class for a RoutingSignals value.

    This is a pure classification of RoutingSignals, so it lives next to the
    type it classifies rather than in adaptive_routing (which consumes a task
    profile but does not define what one is). Fields are read directly off the
    frozen dataclass -- no getattr indirection -- because the shape is known.
    """
    if signals.has_image:
        return "vision"
    if signals.code_task:
        return "code"
    if signals.tools_required:
        return "tool"
    if signals.estimated_input_tokens >= 64_000 or signals.history_chars >= 80_000:
        return "long_context"
    if signals.complexity >= 0.68:
        return "research"
    return "casual"


def _message_text(content: object) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(
            str(part.get("text") or "")
            for part in content
            if isinstance(part, dict) and part.get("type") in {None, "text"}
        )
    return ""


def _information_units(text: str) -> float:
    """Approximate request information density without assuming whitespace.

    Space-delimited languages contribute word-like units. CJK/Kana/Hangul
    scripts are dense and commonly omit spaces, so roughly two visible script
    characters count as one unit. This is intentionally a *shape* estimate,
    not language detection and not a semantic classifier.
    """
    value = str(text or "")
    dense = len(_DENSE_SCRIPT.findall(value))
    sparse = _DENSE_SCRIPT.sub(" ", value)
    words = len(_WORD.findall(sparse))
    return float(words) + dense / 2.0


def _request_shape_bonus(text: str) -> float:
    """Return a language-resilient difficulty bonus from request structure.

    Task-specific words are intentionally not the primary signal. The same
    multi-clause/structured request should therefore land in roughly the same
    band when written in Chinese, Japanese, English or an unrecognised
    language. Lexical semantic hints remain a small secondary signal below.
    """
    value = str(text or "").strip()
    if not value:
        return 0.0

    units = _information_units(value)
    bonus = 0.0
    if units >= 7:
        bonus += 0.12
    if units >= 18:
        bonus += 0.08
    if units >= 48:
        bonus += 0.08
    if units >= 140:
        bonus += 0.08

    sentence_parts = [part for part in _SENTENCE_BREAK.split(value) if part.strip()]
    if len(sentence_parts) >= 2:
        bonus += 0.08
    if len(sentence_parts) >= 4:
        bonus += 0.06

    joins = len(_CLAUSE_JOIN.findall(value))
    # Japanese polite requests commonly end in ``してください``; counting that
    # single ``して`` as a second clause would inflate simple one-action turns.
    # Two or more occurrences, however, usually include a connective form such
    # as ``レビューして…修正してください``. Keep only the excess occurrence(s).
    joins += max(0, value.count("して") - 1)
    if joins >= 1 and units >= 6:
        bonus += 0.20
    if joins >= 2:
        bonus += 0.06

    list_items = len(_LIST_ITEM.findall(value))
    if list_items >= 2:
        bonus += 0.10
    if list_items >= 5:
        bonus += 0.06

    # Multiple quoted/typed/relational fragments usually mean constraints or
    # structured inputs. One colon alone is too weak to matter.
    marks = len(_STRUCTURED_MARK.findall(value))
    if marks >= 2:
        bonus += 0.05
    if marks >= 6:
        bonus += 0.05
    return min(0.48, bonus)


def _execution_dimensions(
    text: str,
    *,
    complexity: float,
    history_chars: int,
    history_messages: int,
    tools_required: bool,
    code_task: bool,
    estimated_input_tokens: int,
) -> dict[str, float]:
    """Derive orchestration dimensions without a router LLM.

    These values intentionally describe execution shape rather than subject
    matter. They are bounded hints used by policy packs; hard capability gates
    remain elsewhere.
    """
    value = str(text or "")
    units = _information_units(value)
    sentence_count = len([part for part in _SENTENCE_BREAK.split(value) if part.strip()])
    list_items = len(_LIST_ITEM.findall(value))
    joins = len(_CLAUSE_JOIN.findall(value)) + max(0, value.count("して") - 1)

    breadth = 0.08
    if units >= 18:
        breadth += 0.10
    if units >= 48:
        breadth += 0.12
    if sentence_count >= 3:
        breadth += 0.10
    if list_items >= 2:
        breadth += 0.18
    if list_items >= 5:
        breadth += 0.12
    if joins >= 2:
        breadth += 0.10
    breadth_hits = len(_BREADTH_CUE.findall(value))
    if breadth_hits >= 1:
        breadth += 0.22
    if breadth_hits >= 2:
        breadth += 0.12
    if breadth_hits >= 3:
        breadth += 0.08
    inline_separators = value.count("、") + value.count(",") + value.count("，")
    if inline_separators >= 2:
        breadth += 0.14
    if inline_separators >= 5:
        breadth += 0.08
    if history_messages >= 12:
        breadth += 0.06
    breadth = max(0.0, min(1.0, breadth))

    write_intensity = 0.0
    if _WRITE_ACTION.search(value):
        write_intensity += 0.48
    if code_task and tools_required:
        write_intensity += 0.18
    if re.search(r"\b(?:delete|remove|deploy|commit|merge)\b|(?:删除|部署|提交|合并)|(?:削除|デプロイ|コミット|マージ)", value, re.I):
        write_intensity += 0.24
    write_intensity = max(0.0, min(1.0, write_intensity))

    tool_intensity = 0.0
    if tools_required:
        tool_intensity = 0.62
        if _TOOL_ACTION.search(value) and (_TOOL_TARGET.search(value) or _PATH_OR_URL.search(value)):
            tool_intensity += 0.18
        if list_items >= 3 or breadth >= 0.6:
            tool_intensity += 0.10
    tool_intensity = max(0.0, min(1.0, tool_intensity))

    risk = 0.10 + complexity * 0.18 + write_intensity * 0.34
    if _RISK_ACTION.search(value):
        risk += 0.28
    if code_task and complexity >= 0.7:
        risk += 0.08
    risk = max(0.0, min(1.0, risk))

    parallelizability = breadth * 0.70 + tool_intensity * 0.20 - write_intensity * 0.45
    if list_items >= 3:
        parallelizability += 0.12
    parallelizability = max(0.0, min(1.0, parallelizability))

    context_demand = min(1.0, max(estimated_input_tokens / 120000.0, history_chars / 180000.0))
    verification_value = (complexity * 0.42 + risk * 0.34 + write_intensity * 0.18 + (0.06 if code_task else 0.0))
    verification_value = max(0.0, min(1.0, verification_value))

    latency_sensitivity = max(0.0, 0.62 - complexity * 0.38 - risk * 0.12)
    if _LATENCY_CUE.search(value):
        latency_sensitivity += 0.28
    latency_sensitivity = max(0.0, min(1.0, latency_sensitivity))
    return {
        "breadth": breadth,
        "parallelizability": parallelizability,
        "risk": risk,
        "tool_intensity": tool_intensity,
        "write_intensity": write_intensity,
        "context_demand": context_demand,
        "verification_value": verification_value,
        "latency_sensitivity": latency_sensitivity,
    }


def _tool_schema_name(tool: object) -> str:
    if not isinstance(tool, dict):
        return ""
    function = tool.get("function")
    if isinstance(function, dict):
        return str(function.get("name") or "").strip()
    return str(tool.get("name") or "").strip()


# A media-output request is a *tool requirement*, not a request to make a
# text-chat model impersonate an image/video/audio generator. The tool must be
# visible for this exact Crew turn; these names mirror existing native specs.
# These are conservative, bounded action cues, not vendor/model classifications.
_MEDIA_INFORMATION_ONLY = re.compile(
    r"^\s*(?:如何|怎么|怎样|为什么|为何|什么是|介绍|解释|讲解|比较|对比|原理|请介绍|请解释|请比较|"
    r"how\s+(?:do|can|to|does)|why\b|what\b|explain\b|describe\b|compare\b|tutorial\b|"
    r"教えて|方法は|なぜ|どうやって|어떻게|왜\b)", re.I,
)
# A broad request for audio output is not specifically music, speech or ASR.
# Offer configured output candidates; let the model clarify the intended content.
# These cues prime visibility only. The canonical discovery directory remains
# usable in languages or phrasings not covered here.
_BROAD_AUDIO_OUTPUT = re.compile(
    r"(?:生成|制作|製作|创作|創作).{0,12}(?:音频|音訊|音頻)"
    r"|(?:音声|オーディオ).{0,12}(?:生成|作成|作って)"
    r"|(?:오디오|음성).{0,12}(?:생성|만들)"
    r"|\b(?:generate|create|make)\b.{0,40}\baudio\b"
    r"|\baudio\s+(?:generieren|erstellen|erzeugen)\b"
    r"|\b(?:générer|créer)\s+(?:(?:un|du|de l['’])\s*)?audio\b"
    r"|\b(?:generar|crear|gerar|criar|generare|creare)\s+(?:(?:un|um|una)\s+)?[aá]udio\b"
    r"|(?:создать|сгенерировать)\s+аудио"
    r"|ऑडियो.{0,12}(?:बनाएं|बनाओ|तैयार)"
    r"|অডিও.{0,12}(?:তৈরি|বানাও)", re.I,
)


def broad_audio_output_request(prompt: str) -> bool:
    text, _ = _routing_user_text(str(prompt or ""))
    return bool(text.strip() and not _MEDIA_INFORMATION_ONLY.search(text) and _BROAD_AUDIO_OUTPUT.search(text))


_SPECIALIST_ACTION_TO_TOOL = (
    ("shared_media", "media_specialist", re.compile(
        r"(?:生成|创作|制作|生成|創作|製作).{0,24}(?:音乐|音樂|音效|三维场景|3D场景|世界模型)"
        r"|(?:编辑|修改|編輯|修改|剪辑).{0,24}(?:图像|图片|照片|影像|视频|影片)"
        r"|\b(?:generate|create|compose|make)\b.{0,40}\b(?:music|sound effects?|3d scene|world scene)\b"
        r"|\b(?:edit|modify)\b.{0,40}\b(?:image|picture|video)\b"
        r"|(?:音楽|音響|画像|動画).{0,16}(?:生成して|編集して)|(?:음악|이미지|비디오).{0,16}(?:생성|편집)", re.I)),
    ("image_generation", "generate_image", re.compile(
        r"(?:画画|画(?:一|几)?(?:只|张|幅|个)(?:.{1,24})|(?:画|绘制|绘画|生成|制作|创作)(?:.{0,32}?)(?:插画|图片|图像|海报|封面图|壁纸|照片|图|画))"
        r"|\b(?:draw|paint|illustrate)\b|\b(?:generate|create|make|render)\b.{0,48}\b(?:image|picture|illustration|poster|artwork)\b"
        r"|(?:絵|イラスト).{0,16}描いて|(?:画像|イラスト|絵).{0,14}(?:作って|生成して)|그림.{0,16}(?:그려|만들어)", re.I,
    )),
    ("video_generation", "video_task", re.compile(
        r"(?:生成|制作|创作|做|剪辑)(?:.{0,32}?)(?:短视频|视频|影片|短片|动画)"
        r"|\b(?:generate|create|make|render|produce)\b.{0,48}\b(?:video|clip|film|animation)\b"
        r"|(?:動画|ビデオ).{0,14}(?:生成して|作って)|동영상.{0,14}(?:만들어|생성해)", re.I,
    )),
    ("speech_synthesis", "synthesize_speech", re.compile(
        r"(?:朗读|念出|读出来|配音|合成语音|文字.{0,12}转.{0,6}语音|转成语音|生成语音)"
        r"|\b(?:text.to.speech|read.{0,16}aloud|synthesize.{0,16}speech|narrate)\b"
        r"|(?:読み上げ|音声合成|음성 합성|읽어\s*줘)", re.I,
    )),
    ("ocr_document_understanding", "analyze_image", re.compile(
        r"(?=.*(?:图片|图像|截图|照片|文件|工作区|刚才生成|image|screenshot|workspace|saved|画像|写真|스크린샷))"
        r"(?=.*(?:识别|读取|分析|文字|识字|OCR|ocr|read|analy[sz]e|describe|文字認識|解析|인식|분석)).+", re.I,
    )),
    ("transcription", "transcribe_audio", re.compile(
        r"(?:转写|转录|聽寫|听写|音频.{0,20}(?:转|转录|轉錄).{0,12}文字|语音.{0,12}转文字)"
        r"|\b(?:transcribe|speech.to.text)\b|(?:文字起こし|음성.{0,12}텍스트)", re.I,
    )),    ("information_extraction", "extract_structured", re.compile(
        r"(?:提取|抽取|解析|整理|转成|轉成).{0,48}(?:JSON|Json|json|结构化|結構化|字段|欄位)"
        r"|(?:按|按照).{0,24}(?:JSON|json|schema|字段|欄位).{0,48}(?:提取|抽取|输出|整理|格式)"
        r"|\b(?:extract|parse|convert|structure)\b.{0,60}\b(?:json|schema|fields?)\b"
        r"|(?:JSON|json|スキーマ).{0,20}(?:抽出|変換)|(?:JSON|json).{0,20}(?:추출|변환)", re.I,
    )),
)


def requested_specialist_tools(prompt: str, *, tools: Sequence[dict] = ()) -> tuple[str, ...]:
    """Identify explicit specialist operations only when tools are visible.

    Shared by seven-Type tool routing. No discovery, probes, or permissions.
    An informational request never starts a paid extraction or media tool.
    """
    text, _ = _routing_user_text(str(prompt or ""))
    text = text.strip()
    if not text or _MEDIA_INFORMATION_ONLY.search(text):
        return ()
    visible = {_tool_schema_name(tool) for tool in tools}
    matched = {tool for _task, tool, pattern in _SPECIALIST_ACTION_TO_TOOL
               if tool in visible and pattern.search(text)}
    if broad_audio_output_request(text):
        audio_candidates = visible & {"synthesize_speech", "media_specialist"}
        # A shared media tool that can only edit images/videos is not an audio
        # output candidate. Preserve independently matched non-audio actions.
        for tool in tools:
            if _tool_schema_name(tool) != "media_specialist":
                continue
            function = tool.get("function", tool)
            params = function.get("parameters")
            props = params.get("properties") if isinstance(params, dict) else None
            task = props.get("task") if isinstance(props, dict) else None
            tasks = task.get("enum") if isinstance(task, dict) else None
            if isinstance(tasks, list) and not {"audio_generation", "music_generation"}.intersection(tasks):
                audio_candidates.discard("media_specialist")
        matched.update(audio_candidates)
    return tuple(dict.fromkeys(tool for _task, tool, _pattern in _SPECIALIST_ACTION_TO_TOOL
                               if tool in matched))


def requested_media_tools(prompt: str, *, tools: Sequence[dict] = ()) -> tuple[str, ...]:
    """Compatibility spelling for the four media task contracts."""
    return tuple(name for name in requested_specialist_tools(prompt, tools=tools)
                 if name not in {"extract_structured", "analyze_image"})


def infer_tools_required(
    prompt: str,
    *,
    tools: Sequence[dict] = (),
    history: Sequence[dict] = (),
) -> bool:
    """Infer whether the *current turn* needs an external tool.

    This intentionally does not answer whether tools are installed. It only
    recognizes explicit external actions (web/files/shell/etc.), direct tool
    references, or a short "continue" after an immediately preceding tool
    interaction. Ambiguous analytical requests remain tool-free for routing.
    """
    text, _ = _routing_user_text(str(prompt or ""))
    if not text.strip():
        return False

    folded = text.casefold()
    for tool in tools:
        name = _tool_schema_name(tool)
        if not name:
            continue
        # Exact function-name mentions are a strong structured signal and work
        # regardless of the surrounding natural language.
        token = re.escape(name.casefold())
        if re.search(rf"(?<![a-z0-9_.:-]){token}(?![a-z0-9_.:-])", folded):
            return True

    if requested_specialist_tools(text, tools=tools):
        return True
    if _TOOL_INTRINSIC.search(text):
        return True
    if _TOOL_EXPLICIT.search(text) and _TOOL_ACTION.search(text):
        return True
    if _TOOL_ACTION.search(text) and (_TOOL_TARGET.search(text) or _PATH_OR_URL.search(text)):
        return True

    if _CONTINUE_CUE.search(text):
        # Preserve tool continuity only when the recent transcript actually
        # contains tool traffic. A generic "continue" in a prose discussion
        # must not become a tool requirement.
        for message in list(history)[-6:]:
            if not isinstance(message, dict):
                continue
            if str(message.get("role") or "") == "tool" or message.get("tool_calls"):
                return True
    return False


# Semantic hints are deliberately small and language-aware. They may improve
# declared task-type fit but NEVER bypass adapter/protocol/capability gates.
_TASK_INTENT_RULES = (
    ("translation_summarization", re.compile(r"\b(?:translate|translation|summari[sz]e|summary)\b|翻译|翻譯|摘要|总结|總結|翻訳|要約|번역|요약", re.I)),
    ("information_extraction", re.compile(r"\b(?:extract|extraction|parse|classify)\b|抽取|提取|分类|分類|抽出|分類|추출|분류", re.I)),
    ("workflow", re.compile(r"\b(?:workflow|automate|automation)\b|工作流|自动化|自動化|ワークフロー|자동화", re.I)),
    ("ocr_document_understanding", re.compile(r"\b(?:ocr|read.*(?:image|scan|document))\b|识别文字|识别图片文字|图片文字|文字识別|画像の文字|문자인식", re.I)),
    ("video_understanding", re.compile(r"\b(?:analy[sz]e|summari[sz]e|understand|describe).{0,24}\bvideo\b|(?:分析|理解|总结|描述).{0,12}视频|视频.{0,8}(?:分析|理解|总结|描述)|影片.{0,8}(?:分析|理解|摘要)|動画.{0,8}(?:解析|要約)|동영상.{0,8}(?:분석|요약)", re.I)),
    ("transcription", re.compile(r"\b(?:transcribe|speech.to.text)\b|语音转写|转录音频|轉錄語音|音声文字起こし|음성 전사", re.I)),
    ("image_generation", re.compile(r"\b(?:generate|create|draw).{0,20}\b(?:image|picture|illustration)\b|(?:生成|制作|画|绘制)(?:一张|一幅|这张)?(?:图片|图像|插画)|画像生成|이미지 생성", re.I)),
    ("video_generation", re.compile(r"\b(?:generate|create).{0,20}\bvideo\b|(?:生成|制作)视频|動画生成|동영상 생성", re.I)),
    ("audio_generation", re.compile(r"\b(?:generate|create).{0,20}\b(?:audio|speech|music)\b|(?:生成|制作)(?:音频|语音)|音声生成|오디오 생성", re.I)),
)


def _task_intents(text: str, *, code_task: bool, has_image: bool) -> tuple[str, ...]:
    intents = [name for name, pattern in _TASK_INTENT_RULES if pattern.search(text)]
    if code_task:
        intents.append("code_generation")
    # Keep task-fit hint aligned with the same action grammar used for
    # per-turn tool routing; these hints are not execution authorization.
    if not _MEDIA_INFORMATION_ONLY.search(text.strip()):
        intents.extend(task for task, _tool, pattern in _SPECIALIST_ACTION_TO_TOOL
                       if pattern.search(text))
    if has_image:
        intents.append("multimodal_understanding")
    return tuple(dict.fromkeys(intents))


def build_signals(
    prompt: str,
    history: Sequence[dict],
    *,
    has_image: bool,
    tools_required: bool | None = None,
    tools_available: bool | None = None,
    tools_expected: bool | None = None,
    reasoning_effort: str = "",
    tool_schemas: Sequence[dict] = (),
) -> RoutingSignals:
    raw_prompt = str(prompt or "")
    text, _wrapped = _routing_user_text(raw_prompt)
    # ``tools_expected`` remains accepted for source compatibility, but its old
    # "tools are installed" meaning is retired. Production callers pass the
    # two explicit dimensions below.
    if tools_required is None:
        tools_required = bool(tools_expected)
    if tools_available is None:
        # Legacy ``tools_expected=True`` implied both dimensions. Keep that
        # behavior only for external/old callers; production code passes the
        # explicit availability bit.
        tools_available = bool(tools_expected)
    history_chars = 0
    history_tokens = 0
    pinned_tokens = 0
    history_messages = 0
    for msg in history:
        if not isinstance(msg, dict):
            continue
        cost = 8 + _token_estimate(msg)
        history_tokens += cost
        if msg.get("role") == "system":
            pinned_tokens += cost
        # Provider-private/tool/system traffic is not user-visible task history
        # and should not influence task-complexity routing.
        if str(msg.get("role") or "") not in {"user", "assistant"}:
            continue
        content = _message_text(msg.get("content"))
        if not content:
            continue
        clean, _ = _routing_user_text(content) if msg.get("role") == "user" else (content, False)
        history_chars += len(clean)
        history_messages += 1
    chars = len(text)
    effort = str(reasoning_effort or "").lower()
    complexity = 0.18
    # Language-resilient request shape is the main short-request signal.  This
    # prevents a substantial Chinese/Japanese/etc. request from being scored as
    # trivial merely because its exact verbs are absent from an English-centric
    # keyword table.
    complexity += _request_shape_bonus(text)
    if chars > 1200:
        complexity += 0.12
    if chars > 5000:
        complexity += 0.12
    if history_chars > 12000:
        complexity += 0.10
    if history_chars > 60000:
        complexity += 0.10
    # Long-running work: many turns already spent on the same task.
    if history_messages > 30:
        complexity += 0.06
    complex_match = bool(_COMPLEX.search(text))
    if complex_match:
        # Semantic vocabulary is only a weak hint now; it must never be the
        # sole reason a task is considered difficult.
        complexity += 0.08
    code_match = bool(_CODE.search(text))
    if code_match:
        complexity += 0.12
    # A request that is both explicitly analytical/multi-step and code-oriented
    # is materially harder even when no tools are available. This replaces the
    # old false signal where merely *having* tools inflated every request.
    if code_match and complex_match:
        complexity += 0.06
    # Tool *availability* is not evidence that this request is difficult.
    # Only a required tool that is actually available becomes a capability gate;
    # neither dimension inflates task complexity by itself.
    if has_image:
        complexity += 0.08
    if effort in {"high", "xhigh", "max"}:
        complexity += 0.22
    elif effort in {"medium"}:
        complexity += 0.10
    if _SIMPLE.search(text) and chars < 1000:
        complexity -= 0.14
    complexity = max(0.0, min(1.0, complexity))
    # Capability/context gating must still reflect the bytes actually sent to
    # the provider. Only *difficulty heuristics* use the cleaned user view.
    prompt_cost = 8 + _token_estimate({"role": "user", "content": raw_prompt})
    # ACP supplies a current-image presence bit, not the full attachment count.
    # Charge one allowance here; the actual wire projection checks every image.
    prompt_cost += 1024 if has_image else 0
    overhead = 16 + _token_estimate(tool_schemas)
    estimated = overhead + prompt_cost + history_tokens
    active_estimate = overhead + prompt_cost + pinned_tokens
    dimensions = _execution_dimensions(
        text, complexity=complexity, history_chars=history_chars, history_messages=history_messages,
        tools_required=bool(tools_required), code_task=code_match, estimated_input_tokens=estimated,
    )
    base = RoutingSignals(
        prompt_chars=chars,
        history_chars=history_chars,
        history_messages=history_messages,
        has_image=bool(has_image),
        tools_available=bool(tools_available),
        tools_required=bool(tools_required),
        reasoning_effort=effort,
        code_task=code_match,
        complexity=complexity,
        estimated_input_tokens=estimated,
        estimated_active_tokens=active_estimate,
        task_intents=_task_intents(text, code_task=code_match, has_image=bool(has_image)),
        **dimensions,
    )
    # Task classes are intentionally coarse and deterministic. They are used
    # only to compare this model with its own recent outcomes on similar work;
    # no Router LLM is introduced.
    return RoutingSignals(**{**base.__dict__, "task_profile": task_profile_for_signals(base)})
