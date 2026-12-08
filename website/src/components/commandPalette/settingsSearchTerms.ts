/**
 * Settings search words in languages other than English, keyed by setting id.
 *
 * English is deliberately absent: the English list is `SETTINGS_KEYWORDS`
 * (`./settingsKeywords.ts`), shared by settings search and find_ui. This module
 * is the one data home for a setting's non-English words. The settings scorer
 * reads the active locale's list at query time, and `uiLocations/descriptors.ts`
 * re-keys the same rows as `setting:<id>` for the find_ui index generator, so
 * no locale wording is copied in two places.
 *
 * Write what a speaker of that language would actually type, not a translation
 * of the English keyword list and not the setting's rendered label (the index
 * generator rejects label repetitions). At most 16 terms per setting/locale.
 */
import type { UiSearchTerms } from '../../uiLocations/types'

export const SETTINGS_SEARCH_TERMS: Record<string, UiSearchTerms> = {
  // The catch-up brief a bot or conductor chat posts on return; people name it by
  // its headings (Goal / Needs you / Doing), not by the setting's label.
  'chat.since-you-left-briefs': {
    'zh-CN': ['回来时的进度简报', '目标 需要你 正在做 消息', '关闭回来时的总结', '欢迎回来的总结'],
  },
  'display.mode': {
    'zh-CN': ['深色模式', '暗色模式', '浅色模式', '夜间模式', '暗黑模式'],
    ja: ['ダークモード', 'ライトモード', 'ダーク', 'ライト', '外観', '夜間モード'],
  },
  'display.theme': {
    'zh-CN': ['配色', '颜色主题', '外观'],
    ja: ['カラーテーマ', '配色', '見た目', 'カラースキーム', '外観テーマ'],
  },
  // What users call the behaviour, whatever their platform names the tray.
  'general.keep-running-in-the-background-after-closing-the-window': {
    'zh-CN': ['关闭到托盘', '关闭时退出', '后台运行', '系统托盘'],
    ja: ['バックグラウンド実行', '閉じても起動', '終了しない', '常駐'],
  },
  // What people ask when their bots' sessions are missing from the Sessions
  // sidebar; the label alone ("Show every bot's sessions in Sessions") matches none of it.
  'chat.show-every-bot-s-sessions-in-sessions': {
    'zh-CN': ['在会话列表显示 bot 的会话', 'bot 的会话不显示', '侧边栏看不到 bot 的会话', '机器人的会话不显示', '隐藏 bot 的会话'],
  },
  // The split-view button in the chat header shows only while this is on, so a
  // question about the missing button has to land here.
  'chat.split-view-session-grid': {
    'zh-CN': ['分屏', '分屏视图', '并排显示会话', '会话网格', '同时看两个聊天'],
  },
  // The lasting way to silence a kind of notification (the keep-or-mute prompt
  // under a new channel's first notification is one-time).
  'notifications.sources': {
    'zh-CN': ['关闭通知', '关闭这些通知', '屏蔽通知来源', '不再接收通知', '静音通知'],
    ja: ['通知を消す', '通知を止める', '通知ソース', 'ミュート設定', '通知オフ'],
  },
  // Chinese words for the settings people ask about most (the English ones
  // live in settingsKeywords.ts).
  'chat.default-model': {
    'zh-CN': ['新聊天用的模型', '用哪个模型', '默认用什么模型'],
    ja: ['モデル変更', '使うモデル', '新しいチャットのモデル', '既定モデル'],
  },
  'chat.response-verbosity': {
    'zh-CN': ['回答长短', '回答太长', '简短回答', '详细回答'],
    ja: ['回答の長さ', '簡潔に', '詳しく回答', '短い返答', '長い返答'],
  },
  'kiro-account.kiro-sign-in': {
    'zh-CN': ['退出登录', '切换账号', '换账号', '登录 kiro', '没有登录 kiro'],
    ja: ['ログイン', 'サインイン', 'ログアウト', 'アカウント切り替え'],
  },
  'notifications.play-sound-on-new-notifications': {
    'zh-CN': ['通知声音', '提示音', '关闭提示音', '静音'],
    ja: ['通知音', 'サウンド通知', '音を鳴らす', '通知サウンド'],
  },
  'chat.preferred-reply-language': {
    'zh-CN': ['回复语言', '用中文回答', '用英文回答', '回答的语言'],
    ja: ['返答言語', '日本語で回答', '英語で回答', '回答する言語'],
  },
  'general.language': {
    'zh-CN': ['界面语言', '切换语言', '改成中文', '显示语言'],
    ja: ['表示言語', '言語切り替え', '日本語化', '英語表示', 'アプリの言語'],
  },
  'chat.turn-time-limit-seconds': {
    'zh-CN': ['单轮时间上限', '运行超时', '跑太久被停', '回合超时'],
    ja: ['実行時間制限', 'タイムアウト', '長時間実行', '応答が止まる'],
  },
  'chat.auto-compact-threshold': {
    'zh-CN': ['自动压缩', '上下文压缩', '上下文满了', '压缩阈值'],
    ja: ['コンテキスト圧縮', '自動圧縮', '会話が長い', '圧縮しきい値'],
  },
  'about.update-channel': {
    'zh-CN': ['更新渠道', '稳定版', '测试版', '每日构建'],
    ja: ['安定版', 'ナイトリー', 'ベータ', 'プレビュー'],
  },
  'chat.subagent-model': {
    'zh-CN': ['worker 模型', '子 agent 用的模型', '子任务模型'],
  },
  'about.update-the-gateway-automatically': {
    'zh-CN': ['自动更新', '关闭自动更新', '不要自动更新', '网关更新'],
    ja: ['自動更新', 'アップデート', '更新を止める', 'ゲートウェイ更新'],
  },
  'about.install-app-updates-automatically': {
    'zh-CN': ['自动更新', '关闭自动更新', '桌面应用自动更新'],
    ja: ['アプリの自動更新', 'アプリを自動更新', 'アップデートを止める'],
  },
  'about.release-notes': {
    'zh-CN': ['发布说明', 'changelog 在哪', '新功能'],
    ja: ['変更履歴', '新機能', '更新内容', 'リリース情報'],
  },
  'chat.start-new-chats-in-conductor-mode': {
    'zh-CN': ['指挥模式', '关闭指挥模式', 'conductor 模式', '关闭 conductor'],
  },
  'chat.show-thinking-inline': {
    'zh-CN': ['在聊天里显示思考过程', '隐藏聊天里的思考过程', '显示推理过程'],
    ja: ['思考過程', '推理を表示', '考えを表示', '思考を隠す'],
  },
  'chat.jump-to-the-bottom-when-you-send': {
    'zh-CN': ['滚动到底部', '自动滚动', '发送后跳到底部'],
    ja: ['自動スクロール', '一番下へスクロール', '最新メッセージへ移動', '送信時スクロール'],
  },
  'voice.shortcut-key': {
    'zh-CN': ['语音快捷键', '听写快捷键', '按键说话'],
  },

  // Japanese words for the settings people ask about most.
  'shortcuts.enable-shortcuts': {
    ja: ['キーボード', 'キー操作', 'ショートカットキー', 'ホットキー', 'キーバインド'],
  },
  'browser.run-with-no-window': {
    ja: ['ヘッドレス', 'ウィンドウなし', '画面なし', 'バックグラウンドブラウザー'],
  },
  'browser.which-browser': {
    ja: ['ブラウザー選択', '既定のブラウザー', 'ブラウザーを変える', '使用ブラウザー'],
  },
  'browser.browser-isolation': {
    ja: ['ブラウザー分離', '隔離ブラウザー', 'Cookie分離', '別プロファイル'],
  },
  'browser.show-the-live-view-in-chat': {
    ja: ['ブラウザー画面', 'ライブ画面', '操作画面を見る', 'ブラウザープレビュー'],
  },
  'about.update-apps-automatically': {
    ja: ['アプリ更新', 'アプリを更新', 'アプリを最新に保つ'],
  },
  'chat.fallback-model': {
    ja: ['代替モデル', '予備モデル', 'モデルが失敗したとき', 'フォールバック'],
  },
  'chat.default-reasoning-effort': {
    ja: ['思考時間', '推論時間', '考える時間', '深く考える'],
  },
  'chat.default-memory-mode': {
    ja: ['シークレットモード', 'プライベートチャット', '記憶しない', '一時チャット', 'メモリーを保存しない'],
  },
  'chat.send-shortcut': {
    ja: ['Enterで送信', '送信キー', '改行キー', 'ショートカット送信'],
  },
  'chat.restore-sessions': {
    ja: ['チャットを復元', '前回のセッション', '再起動後に開く', 'タブを復元'],
  },
  'chat.show-timestamps': {
    ja: ['時刻表示', 'メッセージ時刻', '送信時刻', '時間を表示'],
  },
  'chat.spell-check-message-input': {
    ja: ['スペルチェック', '校正', '赤い下線', 'スペルミス'],
  },
  'chat.copy-on-select': {
    ja: ['選択でコピー', '自動コピー', 'ドラッグでコピー', '選択コピー'],
  },
  'chat.session-summaries': {
    ja: ['チャット要約', '会話の要約', '要約パネル', '要約をオフ'],
  },
  'display.font-family': {
    ja: ['書体', 'フォント変更', '等幅フォント', 'タイプフェイス'],
  },
  'display.font-size': {
    ja: ['文字サイズ', '文字を大きく', '文字を小さく', 'ターミナルの文字'],
  },
  'display.zoom-level': {
    ja: ['拡大', '縮小', '画面倍率', 'ズームイン', 'ズームアウト'],
  },
  'display.contrast': {
    ja: ['高コントラスト', 'コントラストを上げる', '視認性', '弱視'],
  },
  'display.default-shell': {
    ja: ['シェル変更', 'シェルを変える', 'ターミナルシェル', '使用シェル'],
  },
  'display.translucent-panels': {
    ja: ['透明パネル', 'すりガラス', '背景ぼかし', '半透明'],
  },
  'general.use-command-bar': {
    ja: ['コマンドパレット', 'クイック検索', 'コマンドバー', '検索バー'],
  },
  'general.show-search-in-the-top-bar': {
    ja: ['検索ボックス', '上部の検索', '検索欄', 'ヘッダー検索'],
  },
  'notifications.volume': {
    ja: ['音量', '音の大きさ', '通知音量', '音量調整'],
  },
  'privacy.send-anonymous-usage-heartbeat': {
    ja: ['テレメトリー', '匿名統計', '使用状況送信', 'トラッキング停止'],
  },
  'security.how-long-auto-approve-stays-on': {
    ja: ['自動承認', '許可をスキップ', '承認なしで実行', '自動承認時間', '承認の期限'],
  },
  'security.denied-commands': {
    ja: ['禁止コマンド', 'ブロックするコマンド', 'コマンド拒否', '拒否リスト'],
  },
  'voice.enabled': {
    ja: ['音声入力', 'ディクテーション', '話して入力', '音声認識', 'マイク入力'],
  },
  'voice.auto-speak-responses': {
    ja: ['読み上げ', '音声で返答', '自動読み上げ', '応答を話す'],
  },
  'voice.language': {
    ja: ['音声入力の言語', 'ディクテーション言語', '認識する言語', '日本語の音声入力'],
  },
  'voice.language-2': {
    ja: ['読み上げ言語', '音声応答の言語', '日本語で読み上げ', '話す言語'],
  },
}
