/**
 * Registered UI locations: the controls the find_ui index knows about beyond
 * pages, tabs and settings (those come from their own registries).
 *
 * The descriptors live in one file per dashboard area, `./areas/<area>.ts`,
 * each exporting `LOCATIONS`; this module aggregates them in
 * {@link UI_LOCATION_AREAS}. Adding a location takes two registration sites,
 * and the generator refuses either one alone:
 *
 *  1. Spread `{...uiLocation('<id>')}` onto the element at its real render site
 *     (`./uiLocation.ts`). The generator reads that element's visible label (or
 *     the attribute named by `label`) and fails if it is not a catalog key or a
 *     literal. When the element is a custom component, that component must
 *     forward the attribute to the DOM node a person clicks; prove it with a
 *     rendered test.
 *  2. Add one entry to your area's file: what kind of control it is, where it
 *     sits (a parent location and the surface), and what must be true before a
 *     person can see it. Never write the label there; it is read from the
 *     render site.
 *
 * Then run `npm run gen:ui` and commit the regenerated index. A prerequisite
 * the shared vocabulary does not have yet (a new condition or reveal state) is
 * one entry in `./conditions.ts` first; a new area is one file in `./areas/`
 * plus one line in {@link UI_LOCATION_AREAS}. An id declared in two areas is a
 * generator error. The full contract, including every requirement kind, is
 * docs/architecture/mcp.md, "Adding a UI location".
 *
 * Search terms are the words a person who has never seen the label would use
 * ("old chats" for Older Sessions). A registered location carries them in its
 * descriptor; a page or tab carries them in {@link SEARCH_TERMS}, keyed by its
 * generated id. A setting's English words are the command palette's
 * (components/commandPalette/settingsKeywords.ts); SEARCH_TERMS carries only
 * its other languages. The generator rejects an unknown id or locale, a blank or
 * duplicate term, and a term that only repeats the label.
 */
import { PREVIEW_ARTIFACT_DEPLOY, PREVIEW_AUTOMATIONS, PREVIEW_CONNECTED_COMPUTERS, PREVIEW_EXPLORE, PREVIEW_SESSION_ENVIRONMENTS, PREVIEW_WEBHOOKS } from '../utils/previewFlags'
import { LOCATIONS as apps } from './areas/apps'
import { LOCATIONS as artifacts } from './areas/artifacts'
import { LOCATIONS as capabilities } from './areas/capabilities'
import { LOCATIONS as chat } from './areas/chat'
import { LOCATIONS as composer } from './areas/composer'
import { LOCATIONS as members } from './areas/members'
import { LOCATIONS as notifications } from './areas/notifications'
import { LOCATIONS as schedule } from './areas/schedule'
import { LOCATIONS as sessions } from './areas/sessions'
import { LOCATIONS as settings } from './areas/settings'
import { LOCATIONS as shell } from './areas/shell'
import type { UiSearchTerms } from './types'

export type {
  UiLocationArea, UiLocationDescriptor, UiPagePlacement, UiPlacement, UiRequirement, UiSearchTerms, UiShellPlacement,
} from './types'

/**
 * Every area's descriptors, keyed by area name. Each key must match its file,
 * `./areas/<key>.ts`, and every file there must be listed: the generator checks
 * both, and refuses an id that two areas declare.
 */
export const UI_LOCATION_AREAS = {
  apps, artifacts, capabilities, chat, composer, members, notifications, schedule, sessions, settings, shell,
} as const

/** All registered locations in one table; ids are unique across areas. */
export const UI_LOCATIONS = {
  ...apps, ...artifacts, ...capabilities, ...chat, ...composer, ...members, ...notifications, ...schedule,
  ...sessions, ...settings, ...shell,
}

/**
 * Search terms for generated locations (pages, tabs, Settings tabs and
 * sub-pages, settings), keyed by the id the index gives them. A registered
 * location puts its terms in its descriptor instead. For a setting, English is
 * refused here: its English words are in settingsKeywords.ts.
 */
export const SEARCH_TERMS: Record<string, UiSearchTerms> = {
  'page.chat': {
    en: ['chats', 'conversations', 'chat sessions'],
    'zh-CN': ['聊天列表', '对话列表'],
  },
  // Nouns only: "make a schedule" and the other creation phrases belong to the
  // two create buttons (areas/schedule.ts), whose paths include this page.
  'page.schedule': {
    en: ['reminder', 'reminders', 'scheduled jobs', 'scheduled tasks', 'cron', 'cron jobs', 'recurring tasks'],
    'zh-CN': ['提醒', '定时任务', '计划任务', '定时提醒'],
  },
  // The catch-up brief a bot or conductor chat posts on return; people name it by
  // its headings (Goal / Needs you / Doing), not by the setting's label.
  'setting:chat.since-you-left-briefs': {
    'zh-CN': ['回来时的进度简报', '目标 需要你 正在做 消息', '关闭回来时的总结', '欢迎回来的总结'],
  },
  'setting:display.mode': {
    'zh-CN': ['深色模式', '暗色模式', '浅色模式', '夜间模式', '暗黑模式'],
  },
  'setting:display.theme': {
    'zh-CN': ['配色', '颜色主题', '外观'],
  },
  // What users call the behaviour, whatever their platform names the tray.
  'setting:general.keep-running-in-the-background-after-closing-the-window': {
    'zh-CN': ['关闭到托盘', '关闭时退出', '后台运行', '系统托盘'],
  },
  'settings.tab.channels': {
    en: ['messaging', 'messaging apps', 'chat apps', 'channels'],
    'zh-CN': ['消息平台', '聊天渠道', '渠道'],
  },
  'settings.sub.channels.slack': {
    en: ['connect slack', 'slack bot', 'slack integration', 'set up slack', 'slack setup'],
    'zh-CN': ['接入 slack', '连接 slack', '设置 slack', '配置 slack', '连上 slack', 'slack 机器人', '连接 slack 机器人'],
  },
  'page.apps-library': {
    en: ['app library', 'installed apps', 'my apps'],
    'zh-CN': ['应用库', '已安装的应用', '我的应用'],
  },
  'tab.capabilities.skills': {
    en: ['installed skills', 'my skills', 'skill list'],
    'zh-CN': ['已安装的技能', '我的技能', '技能列表'],
  },
  // The tab where steering files are kept; what one chat receives is the side
  // panel's Context breakdown (areas/chat.ts), which answers "steering files" too.
  'tab.capabilities.steering': {
    en: ['steering files'],
  },
  // Settings > Developer holds the internals pages (logs, system metrics,
  // memory graph, MCP pool) and the feature previews.
  'settings.tab.developer': {
    en: ['developer page', 'developer tools', 'dev tools', 'debug tools', 'developer settings page'],
    'zh-CN': ['开发者页面', '开发者工具', '调试工具'],
  },
  'settings.tab.secrets': {
    en: ['api key', 'api keys', 'credentials', 'tokens', 'passwords'],
    'zh-CN': ['密钥', 'api 密钥', '凭据', '凭证', '令牌'],
  },
  // Settings > Memory: the user-facing way to see and edit what is remembered
  // (preferences, projects, history, lessons), for Global memory and each bot.
  // Its Graph tab draws the memory graph.
  'settings.tab.memory': {
    en: [
      'see my memory', 'view my memory', 'edit my memory', 'what do you remember about me',
      'what the bot remembers', 'what the assistant remembers', 'memory browser', 'manage memory',
      'delete a memory', 'forget something', 'my preferences memory', 'saved lessons',
    ],
    'zh-CN': ['查看记忆', '编辑记忆', '管理记忆', '你记得我什么', '删除记忆', '记忆浏览', '让它忘掉', '我的偏好'],
  },
  // The phone's only view of the account balance: its Credits section.
  'settings.tab.kiro-account': {
    en: ['account balance', 'credits', 'my account', 'usage'],
    'zh-CN': ['账户余额', '额度', '我的账户', '用量'],
  },
  // What people ask when their bots' sessions are missing from the Sessions
  // sidebar; the label alone ("Show every bot's sessions in Sessions") matches none of it.
  'setting:chat.show-every-bot-s-sessions-in-sessions': {
    'zh-CN': ['在会话列表显示 bot 的会话', 'bot 的会话不显示', '侧边栏看不到 bot 的会话', '机器人的会话不显示', '隐藏 bot 的会话'],
  },
  // The split-view button in the chat header shows only while this is on, so a
  // question about the missing button has to land here.
  'setting:chat.split-view-session-grid': {
    'zh-CN': ['分屏', '分屏视图', '并排显示会话', '会话网格', '同时看两个聊天'],
  },
  // The lasting way to silence a kind of notification (the keep-or-mute prompt
  // under a new channel's first notification is one-time).
  'setting:notifications.sources': {
    'zh-CN': ['关闭通知', '关闭这些通知', '屏蔽通知来源', '不再接收通知', '静音通知'],
  },
  // Chinese words for the settings people ask about most (the English ones
  // live in settingsKeywords.ts).
  'setting:chat.default-model': {
    'zh-CN': ['新聊天用的模型', '用哪个模型', '默认用什么模型'],
  },
  'setting:chat.response-verbosity': {
    'zh-CN': ['回答长短', '回答太长', '简短回答', '详细回答'],
  },
  'setting:kiro-account.kiro-sign-in': {
    'zh-CN': ['退出登录', '切换账号', '换账号', '登录 kiro', '没有登录 kiro'],
  },
  'setting:notifications.play-sound-on-new-notifications': {
    'zh-CN': ['通知声音', '提示音', '关闭提示音', '静音'],
  },
  'setting:chat.preferred-reply-language': {
    'zh-CN': ['回复语言', '用中文回答', '用英文回答', '回答的语言'],
  },
  'setting:general.language': {
    'zh-CN': ['界面语言', '切换语言', '改成中文', '显示语言'],
  },
  'setting:chat.turn-time-limit-seconds': {
    'zh-CN': ['单轮时间上限', '运行超时', '跑太久被停', '回合超时'],
  },
  'setting:chat.auto-compact-threshold': {
    'zh-CN': ['自动压缩', '上下文压缩', '上下文满了', '压缩阈值'],
  },
  'setting:about.update-channel': {
    'zh-CN': ['更新渠道', '稳定版', '测试版', '每日构建'],
  },
  'setting:chat.subagent-model': {
    'zh-CN': ['worker 模型', '子 agent 用的模型', '子任务模型'],
  },
  'setting:about.update-overnight': {
    'zh-CN': ['自动更新', '夜间更新', '关闭自动更新', '不要自动更新', '网关更新', '桌面应用自动更新'],
  },
  'setting:about.release-notes': {
    'zh-CN': ['发布说明', 'changelog 在哪', '新功能'],
  },
  'setting:chat.start-new-chats-in-conductor-mode': {
    'zh-CN': ['指挥模式', '关闭指挥模式', 'conductor 模式', '关闭 conductor'],
  },
  'setting:chat.show-thinking-inline': {
    'zh-CN': ['在聊天里显示思考过程', '隐藏聊天里的思考过程', '显示推理过程'],
  },
  'setting:chat.jump-to-the-bottom-when-you-send': {
    'zh-CN': ['滚动到底部', '自动滚动', '发送后跳到底部'],
  },
  'setting:voice.shortcut-key': {
    'zh-CN': ['语音快捷键', '听写快捷键', '按键说话'],
  },
}

/**
 * Search Everywhere entries (`EXTRA_PAGES` in pagesData.ts) whose route only
 * redirects, keyed by entry key, with the location a person actually lands on.
 * The index never returns a redirecting route: the entry's title becomes a
 * search alias of this canonical location, which keeps its own route and
 * prerequisites. Name the explicit tab, never a page whose bare route restores
 * whichever tab was open last. The generator refuses a redirecting entry with
 * no mapping, a mapping that is not where the redirect lands, and a mapping for
 * an entry that no longer redirects.
 */
export const LEGACY_PAGE_CANONICAL: Record<string, string> = {
  // /mc-agents -> bare /capabilities, which restores the last-opened tab.
  'mc-agents': 'tab.capabilities.crews',
  // /tasks -> /projects, the Task Runner app page (needs that app enabled).
  tasks: 'page.projects',
  // /instances -> /settings/instances.
  instances: 'settings.tab.instances',
}

/** A registered location id; the only argument `uiLocation()` accepts. */
export type UiLocationId = keyof typeof UI_LOCATIONS

/**
 * The Settings control that turns each preview flag on. A location gated by a
 * flag names this control as its prerequisite, so "where is Crewmates?" can say
 * how to make it appear. Every flag a surface, page or tab uses must be here.
 */
export const PREVIEW_FLAG_ENABLERS: Record<string, string> = {
  [PREVIEW_ARTIFACT_DEPLOY]: 'developer.artifact-deploy',
  [PREVIEW_WEBHOOKS]: 'developer.webhooks',
  [PREVIEW_AUTOMATIONS]: 'developer.automations-tab',
  [PREVIEW_SESSION_ENVIRONMENTS]: 'developer.session-environments',
  [PREVIEW_CONNECTED_COMPUTERS]: 'developer.connected-computers',
  [PREVIEW_EXPLORE]: 'developer.explore',
}

/** Single settings a panel draws only while a preview flag is on, on a tab that
 *  is not itself gated (e.g. Display > Explore). Keyed by setting id. */
export const SETTING_PREVIEW: Record<string, string> = {
  'general.explore': PREVIEW_EXPLORE,
}

/** Single settings a panel draws only while one or more `UI_CONDITIONS` conditions
 *  hold, all of them together. Keyed by setting id. */
export const SETTING_CONDITION: Record<string, string | readonly string[]> = {
  // Display > View draws Channels' switch only while Channels is turned on.
  'display.show-channels': 'page_turned_on',
  // Display > Terminal draws the Ctrl+C / Ctrl+V switch only off macOS.
  'display.ctrl-c-and-ctrl-v-copy-and-paste': 'not_macos',
  // A Decisions point's panel draws its consent switches only while consent stands
  // (`scopeOffered` in DecisionsCard); the last two below need one more condition each.
  'developer.also-send-the-conversation-and-tool-call-inputs-so-jev-can-score-compaction': 'decisions_consent_stands',
  'developer.also-send-snippets-of-recalled-memories-so-jev-can-drop-the-ones-that-do-not-help': 'decisions_consent_stands',
  'developer.also-send-what-a-watching-loop-has-found': 'decisions_consent_stands',
  // The screenshot switch: only while the browser point's outline switch is on too.
  'developer.also-send-screenshots-of-the-agent-s-browser-tab': ['decisions_consent_stands', 'decisions_browser_outlines_on'],
  // The sub-agent task switch: only while decisions.model_route_derive is true too.
  'developer.also-send-tool-call-arguments-so-jev-can-flag-risky-calls': ['decisions_consent_stands', 'model_route_derive_on'],
}

/** Settings tabs `SettingsPage` hides behind a preview flag (its `buildTabs` filter).
 *  Every setting and sub-page on such a tab carries the same requirement. */
export const SETTINGS_TAB_PREVIEW: Record<string, string> = {
  webhooks: PREVIEW_WEBHOOKS,
  'session-environments': PREVIEW_SESSION_ENVIRONMENTS,
}
