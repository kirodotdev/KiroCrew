/**
 * Settings search words: the words people use for a setting that are NOT its
 * label. Every setting has an entry (settingsKeywords.test.ts fails on a
 * setting without one, and on an unknown id).
 *
 * Two searches read this one list:
 *  - the command palette's Settings provider merges it into its corpus, so
 *    "dark mode" finds the "Mode" setting on the Display tab;
 *  - the guide's find_ui tool gets it as each setting's English search terms
 *    (website/scripts/lib/ui-index.mjs). There a single word ("apps",
 *    "time") is left out unless GUIDE_ONE_WORD_TERMS below keeps it, and a
 *    word that only repeats this setting's label or is another location's
 *    name or search term is always left out. So is a word that sits inside
 *    another location's short label ("bot token" on WeCom, inside "Discord
 *    bot token"), unless GUIDE_ONE_WORD_TERMS names it: find_ui then shows
 *    the tie. One list can still carry the palette's literal spellings and short
 *    fragments. Give every setting at least one phrase of two or more words
 *    that find_ui keeps.
 * Other languages' words for a setting live in SEARCH_TERMS
 * (src/uiLocations/descriptors.ts), which refuses English ones for a setting.
 *
 * Write what a person would type or ask ("turn off auto update", "scroll to
 * bottom"), not a restatement of the label. At most 16 words per setting once
 * spellings that differ only in punctuation are merged.
 */
export const SETTINGS_KEYWORDS: Record<string, string[]> = {
  // About. fuzzyMatch is literal, so the spaced and hyphenated spellings are
  // both listed.
  'about.release-notes': ['release notes', 'releases', 'changelog', 'change log', "what's new", 'whats new', 'what changed'],
  'about.remind-me-about-updates': ['update reminders', 'update reminder', 'update notifications', 'update popup', 'update pill', 'update available', 'stop update reminders', 'turn off update reminders', 'hide update', 'mute updates', 'stop asking me to update'],
  'about.update-apps-automatically': ['update installed apps', 'auto update apps', 'auto-update apps', 'automatic app updates', 'keep apps up to date', 'update my apps', 'app store updates', 'stop apps updating'],
  'about.update-channel': ['stable', 'insider', 'nightly', 'release channel', 'beta', 'preview builds', 'switch to nightly'],
  'about.update-overnight': ['auto update', 'auto-update', 'automatic updates', 'nightly update', 'update at night', 'update at midnight', 'auto update on restart', 'auto-update on restart', 'gateway updates', 'auto download', 'app updates', 'install updates', 'update check', 'turn off auto update', 'stop automatic updates', 'disable updates', 'update installed restart'],
  'about.version': ['version', 'about', 'build', 'what version', 'licence', 'license', 'check for updates', 'which version am i on'],

  // Agent
  'agent.engine': ['agent engine', 'kas', 'kiro agent engine', 'engine version', 'switch engine'],
  'agent.kept-ready': ['warm pool', 'pool size', 'pre-started sessions', 'prestarted sessions', 'keep agents ready', 'faster new chat'],
  'agent.kiro-memory': ['kiro memories', 'use my kiro memory', 'kiro cli memory', 'memories from kiro'],
  'agent.max-concurrent-subagents': ['subagent concurrency', 'parallel subagents', 'how many subagents at once', 'max subagents', 'subagent limit'],
  'agent.model-strands': ['strands model', 'strands model id', 'model for strands'],
  'agent.provider-strands': ['strands provider', 'strands model provider', 'set up strands'],
  'agent.retire-after': ['warm pool ttl', 'pool ttl', 'pool expiry', 'restart waiting agent'],
  'agent.uses-bot': ['warm pool agent', 'pool agent', 'pre-started session bot', 'which bot the pool uses'],

  // Browser
  'browser.browser-isolation': ['separate browser profile', 'isolated browser', 'sandboxed browser', 'browser profile', 'browser cookies'],
  'browser.max-frame-rate': ['fps', 'frames per second', 'live view smoothness', 'browser fps'],
  'browser.quality': ['browser image quality', 'live view quality', 'jpeg quality', 'browser stream quality'],
  'browser.run-with-no-window': ['headless', 'headless browser', 'hide browser window', 'background browser'],
  'browser.show-the-live-view-in-chat': ['browser preview', 'watch the browser', 'live browser view', 'see what the agent browses'],
  'browser.which-browser': ['chrome', 'chromium', 'edge', 'firefox', 'brave', 'pick a browser', 'browser choice'],

  // Channels: Slack
  'channels.agent-sessions-slack': ['slack agent sessions', 'sessions started from slack', 'slack chats', 'stop button in slack', 'live status', 'slack threads'],
  'channels.allowed-enterprise-orgs-slack': ['enterprise grid', 'slack org allowlist', 'slack workspace ids', 'slack team id'],
  'channels.always-use-conductor-mode-slack': ['conductor mode in slack', 'turn off conductor mode in slack', 'slack conductor', 'slack threads as tasks', '!conductor', 'slack.thread_conductor_public_channels'],
  'channels.code-channels-slack': ['slack channel per task', 'coding channels', 'slack code channel', 'diff tab in slack', 'context bar'],
  'channels.connect-new-sessions-to-slack-automatically-slack': ['mirror chats to slack', 'post new chats to slack', 'slack dm for every chat', 'auto connect slack'],
  'channels.file-sessions-in-a-different-folder-slack': ['slack chats folder', 'slack sessions folder', 'put slack sessions in a folder', 'group slack chats', 'slack conversations'],
  'channels.folder-name-slack': ['slack folder name', 'name of the slack folder', 'rename slack folder'],
  'channels.let-code-channels-start-helper-agents-slack': ['helper agents in slack', 'code channel helpers', 'subagents in code channels'],
  'channels.owner-slack-member-id-slack': ['slack member id', 'my slack id', 'slack user id', 'kirocrew_owner_id', 'slack owner'],
  'channels.phase-reactions-slack': ['slack emoji reactions', 'progress reactions', 'eyes emoji', 'status emoji in slack', 'thread status'],
  'channels.share-slack-access-slack': ['share slack bot', 'let others use my slack bot', 'slack teammates', 'shared slack'],
  'channels.show-slack-conversations-in-the-session-list-slack': ['slack chats in sidebar', 'show slack sessions in my list', 'hide slack sessions from the sidebar', 'slack threads in sessions list'],
  'channels.show-thinking-slack': ['slack reasoning', 'post the model reasoning', 'thread reply', 'show reasoning in slack', 'thinking in slack', 'hide thinking in slack'],
  'channels.slack-app-token-slack': ['xapp token', 'socket mode token', 'slack app-level token', 'xapp-'],
  'channels.slack-bot-token-slack': ['xoxb token', 'slack oauth token', 'slack bot oauth token', 'xoxb-', 'oauth & permissions'],
  'channels.slack-tools-for-your-agents-slack': ['read slack', 'search slack', 'slack search for agents', 'slack mcp', 'connect my slack account'],
  'channels.slash-command-slack': ['slack slash command', 'slack trigger word', 'slash command name'],
  'channels.tracked-channels-slack': ['slack channels the agent reads', 'which slack channels', 'watch slack channels', 'add a slack channel', 'activation mode', '/kirocrew', 'channel id', '/kirocrew channels', 'channel ids'],

  // Channels: Discord
  'channels.allowed-user-ids-discord': ['discord allowlist', 'who can message on discord', 'discord users'],
  'channels.discord-bot-token': ['discord token', 'discord bot', 'connect discord', 'set up discord', 'discord developer portal'],
  'channels.file-sessions-in-a-folder-discord': ['discord chats folder', 'put discord sessions in a folder', 'group discord chats'],
  'channels.folder-name-discord': ['discord folder name', 'name of the discord folder', 'rename discord folder'],
  'channels.soft-context-threshold-discord': ['discord compact suggestion', 'discord context warning', 'suggest compact on discord'],

  // Channels: Feishu
  'channels.allowed-user-ids-feishu': ['feishu allowlist', 'lark allowlist', 'who can message on feishu', 'feishu users'],
  'channels.feishu-app-id': ['connect feishu', 'set up feishu', 'lark app id', 'feishu bot', 'connect lark', 'feishu developer console'],
  'channels.feishu-app-secret': ['feishu secret', 'lark app secret', 'feishu credentials'],
  'channels.file-sessions-in-a-folder-feishu': ['feishu chats folder', 'put feishu sessions in a folder', 'group feishu chats'],
  'channels.folder-name-feishu': ['feishu folder name', 'name of the feishu folder', 'rename feishu folder'],
  'channels.soft-context-threshold-feishu': ['feishu compact suggestion', 'feishu context warning', 'suggest compact on feishu'],

  // Channels: iMessage
  'channels.allowed-handles-imessage': ['imessage allowlist', 'who can text the agent', 'imessage contacts', 'apple account emails'],
  'channels.enable-imessage-channel-imessage': ['turn on imessage', 'connect imessage', 'set up imessage', 'imessage bot'],
  'channels.file-sessions-in-a-folder-imessage': ['imessage chats folder', 'put imessage sessions in a folder', 'group imessage chats'],
  'channels.folder-name-imessage': ['imessage folder name', 'name of the imessage folder', 'rename imessage folder'],
  'channels.messages-database-path-imessage': ['chat.db', 'imessage database', 'messages db path'],
  'channels.send-replies-over-imessage': ['sms or imessage', 'reply by sms', 'imessage or sms', 'outbound replies'],

  // Channels: Teams
  'channels.allowed-users-email-or-aad-object-id-teams': ['teams allowlist', 'who can message on teams', 'azure ad object id', 'microsoft teams users', 'upn', 'object ids', 'azure ad upns'],
  'channels.app-client-id-teams': ['teams app id', 'azure app id', 'microsoft app id', 'teams bot client id'],
  'channels.app-password-client-secret-teams': ['teams client secret', 'azure client secret', 'microsoft app password', 'teams bot password', 'config.json', 'azure bot', 'azure bot client secret'],
  'channels.enable-teams-channel-teams': ['turn on teams', 'connect microsoft teams', 'set up teams', 'teams bot'],
  'channels.file-sessions-in-a-folder-teams': ['teams chats folder', 'put teams sessions in a folder', 'group teams chats'],
  'channels.folder-name-teams': ['teams folder name', 'name of the teams folder', 'rename teams folder'],
  'channels.hard-context-threshold-teams': ['teams auto compact', 'teams context limit', 'force compaction on teams', 'context window', 'compact automatically'],
  'channels.soft-context-threshold-teams': ['teams compact suggestion', 'teams context warning', 'suggest compact on teams'],
  'channels.tenant-id-teams': ['azure tenant', 'teams tenant', 'single tenant bot', 'azure directory id'],

  // Channels: Telegram
  'channels.allowed-user-ids-telegram': ['telegram allowlist', 'who can message on telegram', 'telegram users'],
  'channels.file-sessions-in-a-folder-telegram': ['telegram chats folder', 'put telegram sessions in a folder', 'group telegram chats'],
  'channels.folder-name-telegram': ['telegram folder name', 'name of the telegram folder', 'rename telegram folder'],
  'channels.soft-context-threshold-telegram': ['telegram compact suggestion', 'telegram context warning', 'suggest compact on telegram'],
  'channels.telegram-bot-token': ['telegram token', 'botfather token', 'connect telegram', 'set up telegram'],

  // Channels: Webex
  'channels.allowed-emails-webex': ['webex allowlist', 'who can message on webex', 'webex allowed people'],
  'channels.allowed-space-ids-webex': ['webex spaces', 'webex rooms', 'webex space allowlist', 'webexapis.com', 'bearer', 'curl'],
  'channels.answer-in-group-spaces-webex': ['webex group chats', 'reply in webex spaces', 'webex groups'],
  'channels.enable-webex-channel-webex': ['turn on webex', 'connect webex', 'set up webex', 'webex bot'],
  'channels.file-sessions-in-a-folder-webex': ['webex chats folder', 'put webex sessions in a folder', 'group webex chats'],
  'channels.folder-name-webex': ['webex folder name', 'name of the webex folder', 'rename webex folder'],
  'channels.hard-context-threshold-webex': ['webex auto compact', 'webex context limit', 'force compaction on webex', 'context window', 'compact automatically'],
  'channels.reply-in-thread-webex': ['webex threads', 'webex thread replies', 'busy space'],
  'channels.soft-context-threshold-webex': ['webex compact suggestion', 'webex context warning', 'suggest compact on webex', '/compact', '/new'],
  'channels.webex-bot-token-webex': ['webex token', 'webex bot access token', 'webex access token', 'developer.webex.com', 'my webex apps'],

  // Channels: WeChat
  'channels.allowed-user-ids-wechat': ['wechat allowlist', 'who can message on wechat', 'wechat users'],
  'channels.enable-the-wechat-channel-wechat': ['turn on wechat', 'connect wechat', 'set up wechat', 'weixin'],
  'channels.file-sessions-in-a-folder-wechat': ['wechat chats folder', 'put wechat sessions in a folder', 'group wechat chats'],
  'channels.folder-name-wechat': ['wechat folder name', 'name of the wechat folder', 'rename wechat folder'],
  'channels.who-can-message-the-agent-wechat': ['wechat access', 'who can use the wechat bot', 'wechat allowlist mode'],

  // Channels: WeCom. The bot token WeCom calls a secret.
  'channels.allowed-user-ids-wecom': ['wecom allowlist', 'who can message on wecom', 'wecom users'],
  'channels.file-sessions-in-a-folder-wecom': ['wecom chats folder', 'put wecom sessions in a folder', 'group wecom chats'],
  'channels.folder-name-wecom': ['wecom folder name', 'name of the wecom folder', 'rename wecom folder'],
  'channels.soft-context-threshold-wecom': ['wecom compact suggestion', 'wecom context warning', 'suggest compact on wecom'],
  'channels.wecom-bot-id': ['connect wecom', 'set up wecom', 'wecom ai bot', 'enterprise wechat bot', 'wecom admin console'],
  'channels.wecom-bot-secret': ['bot token', 'wecom secret', 'wecom bot token'],

  // Channels: WhatsApp
  'channels.allowed-numbers-whatsapp': ['whatsapp allowlist', 'phone numbers', 'who can message on whatsapp'],
  'channels.enable-the-whatsapp-channel-whatsapp': ['turn on whatsapp', 'connect whatsapp', 'set up whatsapp', 'whatsapp bot'],
  'channels.file-sessions-in-a-folder-whatsapp': ['whatsapp chats folder', 'put whatsapp sessions in a folder', 'group whatsapp chats'],
  'channels.folder-name-whatsapp': ['whatsapp folder name', 'name of the whatsapp folder', 'rename whatsapp folder'],
  'channels.how-the-agent-joins-in-whatsapp': ['whatsapp group chats', 'agent in whatsapp groups', 'whatsapp mentions'],
  'channels.seconds-between-unprompted-replies-whatsapp': ['whatsapp rate limit', 'whatsapp reply cooldown', 'how often the agent speaks on whatsapp'],
  'channels.when-the-agent-may-speak-whatsapp': ['whatsapp unprompted replies', 'agent speaks up on whatsapp', 'whatsapp reply mode'],
  'channels.who-can-message-the-agent-whatsapp': ['whatsapp access', 'who can use the whatsapp bot', 'whatsapp allowlist mode'],

  // Chat
  'chat.apply-folder-suggestions-automatically': ['auto file sessions', 'auto sort chats into folders', 'move chats into folders automatically'],
  'chat.auto-compact-threshold': ['context window', 'compaction', 'memory', 'conversation length', 'auto compact', 'compact at percent', 'context is full', 'summarize old messages', 'compacts too early', 'context usage', 'auto-compaction'],
  'chat.auto-open-board-in-side-panel': ['open the board automatically', 'board side panel', 'show board on start'],
  'chat.auto-open-git-in-side-panel': ['open the git panel automatically', 'git side panel', 'show git changes', 'git tab'],
  'chat.auto-title-refresh-interval-turns': ['session title refresh', 'rename chats automatically', 'auto title', 'chat titles'],
  'chat.background-effort': ['background reasoning effort', 'effort for background tasks', 'helper model effort', 'reasoning-capable'],
  'chat.background-model': ['model for titles and summaries', 'helper model', 'cheap model for background work', 'background tasks model', 'heartbeat model', 'summarize histories', 'heartbeat checks', 'long histories'],
  'chat.click-active-session-to-open-and-close-side-panel': ['reclick current session', 'clicking the open chat toggles the panel', 'stop the panel opening on click', 'keyboard shortcut', 'panel button'],
  // The task-kind rows: what a person calls a model or effort for one kind of subagent work.
  'chat.coding-effort': ['coding reasoning effort', 'effort for coding subagents', 'code task effort'],
  'chat.coding-model': ['model for coding subagents', 'code task model', 'model for code work', 'coding task kind'],
  'chat.compact-empty-folders': ['collapse empty folders', 'shrink empty folders', 'empty folder rows'],
  // The idle compaction labels name the mechanism; these find them by what it does for the user.
  'chat.compact-idle-chats-before-cache-expiry': ['idle compaction', 'summarize', 'save credits', 'prompt cache', 'idle chat summary', 'full history'],
  'chat.compact-long-chats-in-the-background': ['background compaction', 'compact in background', 'context full', 'auto compact', 'summarize conversation', 'summarize long chats ahead of time', 'background summary'],
  'chat.compaction-method': ['soft compaction', 'faster compaction', 'compaction mode', 'compact without summarizing', 'rotate the session', 'compaction summary', 'deepseek', 'soft restart', 'native restart', 'summary call'],
  'chat.compaction-time-limit-seconds': ['compaction timeout', 'compact timeout', 'how long compaction may take'],
  'chat.completion-event-characters': ['subagent result length', 'completion message length', 'worker report length'],
  'chat.completion-event-truncation': ['cut off subagent results', 'truncate completion events', 'worker report truncation', 'keep the head', 'keep the tail', 'final summary'],
  'chat.confirm-before-closing-session': ['ask before closing a chat', 'close chat confirmation', 'are you sure dialog', 'confirmation dialog'],
  'chat.content-filter-fallback-model': ['content filter', 'model refused', 'blocked by content filter', 'safety filter fallback', 'refusal', 'declined'],
  'chat.content-width': ['chat width', 'wide chat', 'narrow chat', 'message column width', 'full width', 'comfortable', 'compact width', 'screen space'],
  'chat.copy-on-select': ['copy selected text', 'auto copy', 'select to copy', 'clipboard', 'quote selected text', 'mouse selection', 'copy text', 'copy row'],
  'chat.default-approval-mode': ['approval mode for new chats', 'default approval mode', 'start new chats in trust', 'start new chats in reads', 'set all chats', 'approval mode for all chats', 'stop asking in new chats'],
  'chat.default-memory-mode': ['incognito', 'incognito mode', 'temporary chat', 'persistent memory', 'private chat', "don't remember this chat", 'memory mode for new chats', 'new chats incognito by default', 'never save memory'],
  'chat.default-model': ['model', 'llm', 'opus', 'sonnet', 'haiku', 'gpt', 'default model', 'fallback model', 'switch model', 'which model', 'change model', 'model for new chats', 'model keeps reverting', 'agent configuration'],
  'chat.default-reasoning-effort': ['reasoning', 'thinking', 'effort', 'thinking depth', 'xhigh', 'reasoning effort', 'how long models think', 'think before answering', 'thinking time', 'reasoning-capable'],
  'chat.default-sidebar-folder-for-new-chats': ['new chats folder', 'where new chats go', 'default folder'],
  'chat.describe-your-role': ['about me', 'my job', 'tell the agent who i am', 'role description', 'adapt vocabulary'],
  'chat.dim-inactive-panes': ['fade other panes', 'dim split view panes', 'highlight active pane', 'focused pane', 'accent border', 'brightness', 'keyboard focus', 'full brightness'],
  'chat.double-click-to-edit-your-messages': ['edit a sent message', 'edit my message', 'double click edit'],
  'chat.exact-threshold': ['exact compact percent', 'precise compaction threshold', 'compact at exact percent'],
  'chat.fallback-model': ['backup model', 'model when default fails', 'model unavailable', 'retry with another model', 'rate-limited', 'rate limited'],
  'chat.favorite-sessions': ['favorite agent and model', 'saved new chat presets', 'quick start a chat with an agent', 'new chat with favorite', 'start a temporary chat on a model', 'sessions create menu'],
  'chat.feature-tips': ['tips', 'hints', 'onboarding tips', 'hide tips', 'turn off tips', 'feature discovery'],
  'chat.file-change-chips': ['changed files chips', 'edited files list', 'file chips', 'diff chips'],
  'chat.folder-suggestions': ['suggest a folder', 'folder suggestion for a new chat', 'sort chats into folders'],
  'chat.follow-up-bar-layout': ['suggested replies layout', 'follow up suggestions', 'suggestion chips layout', 'multiline', 'single line suggestions', 'scrollable suggestions'],
  'chat.hide-empty-folders': ['hide folders with no chats', 'empty folders', 'clean up sidebar folders', 'list view'],
  'chat.idle-compaction-minimum-context': ['summarize', 'save credits'],
  'chat.include-subfolder-contents-in-folder-counts': ['folder count', 'nested folder count', 'subfolder sessions count'],
  'chat.jump-to-the-bottom-when-you-send': ['scroll to bottom', 'auto scroll', 'stay at the bottom', 'jump to latest message', 'scroll on send'],
  'chat.keep-side-panel-open': ['side panel stays open', 'pin the side panel', 'right panel'],
  'chat.link-previews': ['url previews', 'link cards', 'unfurl links', 'link unfurl', 'favicon', 'page title', 'raw url', 'ip address'],
  'chat.mcp-apps-in-side-panel': ['mcp ui', 'mcp app panel', 'tool apps in side panel', 'diagrams', 'excalidraw', 'interactive mcp apps', 'excalidraw diagrams'],
  'chat.merge-queued-messages': ['queue', 'batch', 'combine messages', 'follow-up messages'],
  'chat.message-font-size': ['chat text size', 'bigger chat text', 'smaller chat text', 'message text size', 'suggested replies'],
  'chat.minimap-location': ['minimap', 'conversation minimap', 'scroll map', 'minimap side', 'scroll bar'],
  'chat.move-long-commands-to-the-background-automatically': ['auto background', 'background long commands', 'keep commands in the turn', 'auto move to background', 'kas background jobs', 'background jobs'],
  'chat.new-session-folders': ['folder per chat', 'working directory for new chats', 'new chat workspace folder', 'project folder for each chat', 'folder named by date', 'home folder', 'full path', 'existing folder'],
  'chat.open-sessions-in-their-own-tab': ['open chats in tabs', 'session tabs', 'tabbed sessions', 'open sidebar sessions in a session tab', 'sidebar click opens tab'],
  'chat.optimize-before-sending': ['improve my prompt', 'rewrite prompt before sending', 'prompt optimizer', 'auto optimize prompt'],
  'chat.optimize-prompt-effort': ['prompt optimizer effort', 'optimize effort', 'reasoning-capable'],
  'chat.optimize-prompt-instructions': ['prompt optimizer rules', 'rewrite instructions', 'optimizer system prompt', 'placeholders', '@ mentions', 'paste placeholders', 'full prompt'],
  'chat.optimize-prompt-model': ['prompt optimizer model', 'model that rewrites prompts'],
  'chat.paste-code-as-a-code-block': ['code block paste', 'fence pasted code', 'wrap pasted code in a code block', 'paste code as plain text', 'syntax highlight pasted code'],
  'chat.pin-forks-of-pinned-sessions': ['pinned forks', 'keep forks pinned', 'fork pin'],
  'chat.pin-summary-in-side-panel': ['session summary panel', 'pin summary', 'summary side panel'],
  'chat.pin-the-latest-turn': ['sticky last turn', 'keep last reply visible', 'pin last message', 'pinned banner', 'sticky banner'],
  'chat.plain-diffs': ['simple diffs', 'no syntax highlighting in diffs', 'plain text diff', 'syntax-highlighted', 'unified-diff', 'less memory', 'large diffs', 'plain unified-diff'],
  'chat.pr-and-issue-chips-on-session-cards': ['pull request chips', 'github chips', 'pr badges', 'issue badges', 'merge requests', 'provider calls', 'sidebar card'],
  'chat.preferred-reply-language': ['reply language', 'answer in chinese', 'answer in english', 'response language', 'language the agent replies in', 'agent language'],
  'chat.prevent-sleep-while-running': ['keep awake', 'caffeinate', 'stop the computer sleeping', 'no sleep', 'modern standby', 'laptop sleep', 'lock the screen', 'windows laptop', 'computer awake', 'windows laptops', 'long tasks'],
  'chat.preview-lines-on-session-cards': ['session card preview', 'message preview lines', 'snippet lines', 'latest message on the card'],
  'chat.project-tags': ['project folder tag', 'tag sessions by project', 'project labels'],
  'chat.quick-reply-card-on-hover': ['hover reply', 'reply on hover', 'quick reply'],
  'chat.quick-send': ['fast send', 'enter to send', 'hotkey'],
  'chat.reasoning-starts-expanded': ['thinking expanded', 'expand reasoning', 'open thinking by default', 'thinking collapsed'],
  'chat.recall-sent-messages-with-arrow-keys': ['up arrow history', 'previous message', 'arrow up to edit', 'message history'],
  'chat.refresh-auto-titles': ['stop renaming chats', 'keep the first title', 'turn off title refresh', 'freeze session titles', 'auto-generated title', 'ticket key'],
  'chat.research-effort': ['research reasoning effort', 'effort for research subagents'],
  'chat.research-model': ['model for research subagents', 'research task model', 'research task kind'],
  'chat.response-verbosity': ['shorter answers', 'longer answers', 'concise replies', 'verbose replies', 'detailed answers', 'reply length', 'answer only', 'too wordy', 'brief answers', 'terse', 'filler', 'narration', 'error strings', 'security warnings', 'multi-step instructions'],
  'chat.restore-sessions': ['reopen chats on restart', 'restore open tabs', 'remember open sessions', 're-open sessions at startup', 'recently active'],
  'chat.restore-window': ['remember window size', 'window position', 'reopen window where it was', 'session restoration'],
  'chat.review-effort': ['review reasoning effort', 'effort for review subagents', 'reviewer effort'],
  'chat.review-model': ['model for review subagents', 'code review model', 'reviewer model', 'review task kind'],
  'chat.selectable-models': ['model picker list', 'hide models', 'which models show', 'model menu', 'advertised models'],
  'chat.send-follow-ups-with-one-click': ['one click follow up', 'click a suggestion to send', 'follow up chips send', 'suggestion cards'],
  'chat.send-shortcut': ['shift enter', 'cmd enter', 'ctrl enter', 'newline instead of send', 'enter sends message'],
  'chat.session-summaries': ['chat summary', 'summarize session', 'summary panel', 'turn off summaries'],
  'chat.sessions-per-creator': ['session limit', 'max sessions per bot', 'too many sessions', 'open session cap'],
  'chat.show-agent-name-on-session-cards': ['hide agent name', 'agent name on cards', 'agent row', 'compact session cards', 'shorter session cards'],
  'chat.show-every-bot-s-sessions-in-sessions': [
    "show my bots' sessions in my sessions list", 'show bot sessions in the sidebar', 'bot sessions missing from sidebar',
    'bot sessions not showing', 'hide bot sessions', 'bot sessions in my sessions list',
  ],
  'chat.show-context-percentage': ['context usage percent', 'context meter', 'how full is context', 'context progress bar'],
  'chat.show-context-tokens': ['token count', 'context token count', 'how many tokens', 'total tokens', 'progress bar', 'context progress bar'],
  'chat.show-full-titles-while-scrolling': ['long titles', 'full chat title', 'truncated titles'],
  'chat.show-optimize-prompt': ['optimize prompt button', 'prompt optimizer button', 'hide optimize button'],
  'chat.show-pasted-text-in-full': ['large paste', 'pasted text collapsed', 'expand paste'],
  'chat.show-section-markers': ['section markers', 'section dividers', 'end of section', 'chapter breaks', 'show section breaks', 'hide section markers', 'labelled divider', 'unit of work'],
  'chat.show-thinking-inline': ['show thinking', 'show thinking in chat', 'show reasoning', 'hide thinking', 'thinking blocks', 'see the model thinking', 'intermediate text', 'intermediate reasoning', 'tool calls', 'reasoning text'],
  'chat.show-timestamps': ['time', 'clock', 'message time'],
  'chat.simplified-tool-call-names': ['friendly tool names', 'raw tool names', 'tool call labels', 'exact command', 'tool pills', 'inline tool pills'],
  'chat.since-you-left-briefs': [
    'goal needs you doing message', 'catch-up message', 'recap when I come back', 'welcome back summary',
    'turn off the recurring status message', 'stop the bot recap', 'recurring goal needs you doing check-ins message',
    'catch up brief', 'what happened while i was away', 'away summary', 'catch-up brief',
  ],
  'chat.soft-stop-budget-seconds': ['stop timeout', 'graceful stop', 'stop button kills the session', 'force-end a turn', 'tool call hangs'],
  'chat.spell-check-message-input': ['spell check', 'spellcheck', 'spelling', 'red underline', 'squiggle', 'dictionary', 'misspelled words', 'red squiggle', 'red underlines'],
  'chat.split-side-by-side-diffs': ['split', 'unified', 'split diff view', 'unified diff view', 'diff layout', 'side by side diffs', 'diff columns', 'unified column'],
  // General navigation. The split-view button in the chat header shows only
  // while this is on, so a question about the missing button lands here.
  'chat.split-view-session-grid': ['split pane', 'multi session', 'grid view', 'split view', 'split screen', 'side by side sessions', 'session grid', 'two chats at once', 'split view button'],
  'chat.start-new-chats-in-conductor-mode': ['conductor mode', 'turn off conductor mode', 'disable conductor mode', 'conductor by default', 'board for new chats', 'stop conductor mode'],
  'chat.style-markdown-while-typing': ['markdown', 'bold', 'italic', 'strikethrough', 'inline code', 'formatting', 'live preview', 'rich-text editor', 'beta editor'],
  'chat.subagent-effort': ['worker effort', 'subagent reasoning effort', 'helper agent effort', 'reasoning-capable'],
  'chat.subagent-model': ['worker model', 'model for subagents', 'spawned agent model', 'child agent model', 'cheaper model for workers'],
  'chat.swipe-to-open-and-close-side-panel': ['swipe gesture', 'trackpad swipe side panel', 'swipe the panel', 'two-finger swipe on the side panel', 'swipe sideways'],
  'chat.tail-only-fork': ['fork from here', 'fork keeps later messages', 'branch a chat'],
  'chat.technical-comfort': ['beginner', 'expert', 'how technical am i', 'explain simply', 'skill level', 'explanations', 'plain language', 'full technical detail'],
  'chat.text-link-patterns': ['auto link', 'linkify', 'ticket links', 'custom link rules', 'jira links'],
  'chat.text-streaming-style': ['typing animation', 'streaming animation', 'text appears word by word', 'smooth streaming', 'steady pace', 'fade in text', 'raw chunks', 'immediate mode', 'smooth mode'],
  'chat.title-instructions': ['naming style', 'how chats are named', 'title prompt', 'chat name format', 'japanese or thai titles', 'repo name', 'auto title'],
  'chat.title-lines-on-session-cards': ['title wrap', 'two line titles', 'session card title lines'],
  'chat.title-only-session-cards': ['title only', 'one line session cards', 'hide session preview', 'hide agent row', 'denser session list', 'activity preview', 'source chips', 'activity previews', 'linked source chips'],
  'chat.tool-calls-start-expanded': ['expand tool calls', 'tool call details', 'collapse tool calls', 'tool input and output', 'tool call rows'],
  'chat.topic-tags': ['auto tags', 'topic labels', 'tag sessions by topic', 'debugging'],
  'chat.turn-time-limit-seconds': ['turn timeout', 'stops after 4 hours', 'long running turn', 'max turn duration', 'agent stopped after a while', 'time limit', 'longest turn'],
  'chat.use-the-previous-chat-s-working-directory-for-new-chats': ['same folder as last chat', 'new chat in the same project', 'keep project for new chats', 'carry working directory', 'new chat opens in default workspace', 'linked folders'],
  'chat.what-enter-does-while-the-agent-is-working': ['steer', 'queue message', 'interrupt the agent', 'send while running', 'steer or queue'],
  'chat.widget-density': ['compact widgets', 'dense layout', 'widget spacing', 'inline visuals', 'visual content', 'inline widgets'],
  'chat.writing-effort': ['writing reasoning effort', 'effort for writing subagents'],
  'chat.writing-model': ['model for writing subagents', 'writing task model', 'docs writing model', 'writing task kind'],
  'chat.your-role': ['my role', 'job title', 'developer or manager', 'who i am', 'professional background', 'vocabulary'],

  // Computer use
  'computer-use.automatic-screenshots-in-chats': ['attach screenshots', 'screen capture', 'screenshot', 'pixels', 'window image'],
  'computer-use.enable-computer-use': ['accessibility', 'desktop', 'click', 'keyboard', 'screenshot', 'a11y', 'automation', 'gui', 'control my computer'],
  'computer-use.live-view-of-the-agent-s-window': ['watch the agent work', 'stream the desktop', 'live desktop stream', 'see what the agent clicks', 'watch my screen live'],
  'computer-use.max-frame-rate': ['desktop fps', 'desktop stream frame rate', 'live desktop fps', 'smoother desktop stream'],
  'computer-use.controls-read-per-window': ['max tree nodes', 'accessibility tree size', 'ui tree limit', 'element limit'],
  'computer-use.private-desktop': ['virtual display', 'hidden desktop', 'headless desktop', 'xvfb', 'computer use on a server', 'desktop without a monitor'],
  'computer-use.screenshot-width': ['screenshot size', 'screenshot resolution', 'image width'],
  'computer-use.show-cursor-motion': ['show the mouse', 'cursor animation', 'pointer movement', 'click pulses'],
  'computer-use.keep-the-screen-awake-while-computer-use-runs': ['display sleep', 'screen lock', 'caffeinate', 'screen saver'],

  // Connections & MCP
  'connections.connections': ['connections', 'connect a service', 'connect an account', 'integrations', 'sign in to a service'],
  'connections.mcp-servers': ['mcp', 'mcp server', 'add server', 'add an mcp server', 'tool server', 'mcp settings', 'manage mcp servers'],
  'connections.oauth-client-asana': ['asana oauth', 'asana client id', 'asana client secret', 'connect asana'],
  'connections.oauth-client-github': ['github oauth', 'github client id', 'github client secret', 'connect github'],
  'connections.oauth-client-google': ['google oauth', 'google client id', 'connect gmail', 'connect google drive', 'google calendar'],
  'connections.oauth-client-slack': ['slack oauth', 'slack client id', 'slack client secret', 'slack oauth app'],
  'connections.remember-mcp-sign-ins-across-sessions': ['stay signed in to mcp', 'mcp oauth tokens', 'mcp asks to sign in again', 'mcp login'],

  // Developer
  'developer.acp-runtime-sharing': ['shared runtime', 'save memory', 'one process for many chats', 'acp pool'],
  'developer.agent-harness-for-worker-chats': ['claude for workers', 'codex workers', 'worker harness', 'different engine for workers'],
  'developer.also-send-screenshots-of-the-agent-s-browser-tab': ['jev screenshots', 'decision model screenshots', 'browser screenshots off machine'],
  'developer.also-send-snippets-of-recalled-memories-so-jev-can-drop-the-ones-that-do-not-help': ['jev memory snippets', 'memory recall snippets', 'decision model memories'],
  'developer.also-send-the-conversation-and-tool-call-inputs-so-jev-can-score-compaction': ['jev compaction scoring', 'score compaction', 'decision model compaction'],
  'developer.also-send-tool-call-arguments-so-jev-can-flag-risky-calls': ['jev sub-agent model', 'route sub-agents', 'sub-agent task to decision model'],
  'developer.also-send-what-a-watching-loop-has-found': ['what a watching loop has found', 'watching loop to decision model', 'small model skip a turn', 'wake judge evidence', 'quiet check-ins consent'],
  'developer.bot-messaging': ['bot messaging', 'channels for bots', 'bot channels', 'group chat with bots', 'direct messages with bots', 'bot dms'],
  'developer.app-browser-access': ['apps use the browser', 'app browser tabs', 'let apps read the browser'],
  'developer.artifacts-via-crew-api': ['crew api data', 'read pages through the crew api', 'artifact versions via api', 'artifact comments via api', 'owner api reads'],
  'developer.let-installed-apps-chat-with-your-bots': ['installed app crew api', 'apps call the crew api', 'app grant', 'app crew api token', 'apps use v1 api'],
  'developer.app-tools-in-bot-chats': ['app tools for bots', 'apps in bot chats', 'bot app tools'],
  'developer.ask-kiro-crew': ['desktop agent', 'ask app', 'panel over my apps', 'voice control my mac', 'menu bar ask'],
  'developer.automations-tab': ['all triggers', 'automations', 'what runs on its own', 'loops and monitors', 'heartbeat tasks', 'webhook callbacks', 'automations in customize'],
  'developer.artifact-deploy': ['deploy an artifact', 'publish artifact', 'host artifact on aws', 'share artifact publicly', 'public url for an artifact'],
  'developer.mcp-events': ['mcp events', 'events shim', 'wake bots', 'events poll'],
  'developer.give-each-bot-its-own-slack-app-and-full-slack-tools': ['slack v2', 'channel servers', 'second slack connection', 'channel mcp server'],
  'developer.give-each-bot-its-own-wecom-bot-id-and-full-wecom-tools': ['wecom v2', '企业微信', 'wecom ai bot', 'channel mcp server'],
  'developer.automatic-cards-for-all-sessions': ['session cards', 'all dashboards', 'auto cards', 'next steps cards'],
  'developer.chat-on-a-crew': ['remote crew chat', 'chat on another machine', 'connected crew', 'new chat on crew'],
  'developer.connected-computers': ['my laptop folder', 'work on my computer', 'local folder from server', 'remote computer'],
  'developer.decisions': ['decision model', 'jev', 'auto decisions', 'small fast model'],
  'developer.decision-cards': ['decision cards', 'bot questions', 'cards at the bottom of the page', 'answer a bot'],
  'developer.let-dev-fleet-test-machines-use-this-computer-s-sign-in': ['dev fleet pod login', 'dev fleet sign in', 'pod kiro account', 'kiro account for pods', 'pod login', 'pod sign in', 'test pod sign in', 'pod uses host login', 'pod kas login', 'borrow my sign in'],
  'developer.earlier-conversation-one-decision-may-carry-in-characters': ['decision context size', 'jev context characters', 'how much conversation jev sees'],
  'developer.explore': ['explore menu', 'try features', 'experimental features', 'explore in top bar', 'try today card', 'my progress'],
  'developer.folder-conductor': ['folder parent chat', 'conductor at top of folder', 'folder lead chat'],
  'developer.jev-api-key': ['jev key', 'decision model key', 'jev token'],
  'developer.kiro-agent-sub-agents': ['kas sub-agents', 'kas subagents', 'engine sub-agents', 'in-engine subagents'],
  'developer.kiro-managed-environments': ['sso', 'company login', 'single sign-on', 'idc portal', 'remote machine', 'cloud machine'],
  'developer.channels-tab-on-a-bot-s-card': ['bot channels tab', 'bot connections', 'connect slack to a bot', 'bot wecom connection', 'channels tab'],
  'developer.link-peeks': ['link peeks', 'file link hover', 'hover a file link', 'preview lines on hover', 'peek at a file'],
  'developer.let-agents-control-your-other-sessions': ['agents message other sessions', 'cross session control', 'agents close my chats', 'session control tools', 'drive other sessions'],
  'developer.mcp-sign-in-by-kiro-crew': ['mcp oauth', 'connect github mcp', 'mcp server login', 'sign in to mcp servers', 'mcp login for claude and codex'],
  'developer.model-for-the-small-model-judge': ['judge model', 'small judge model', 'cheap judge'],
  'developer.phone-widgets': ['mobile widgets', 'home screen widgets', 'kiro mobile widgets', 'ios widgets'],
  'developer.remote-dispatch': ['run tasks on other machines', 'remote workers', 'dispatch to connected machines'],
  'developer.reply-threads-on-bot-chat-messages': ['threads in bot chat', 'reply in a thread', 'bot message threads'],
  'developer.run-a-local-gateway': ['local gateway', 'start the gateway', 'gateway on this computer', 'app cannot connect'],
  'developer.send-pending-approvals-to-chat-apps': ['approvals in slack', 'approve from slack', 'approval notifications in chat apps', 'approvals over the notification bridge'],
  'developer.session-environments': ['remote workspace', 'cloud workspace', 'coder', 'sprites', 'run a chat in a container'],
  'developer.shared-crew': ['share my crew', 'invite people', 'people tab', 'team crew', 'multi user'],
  'developer.use-kiro-workflows': ['workflow', 'workflows', 'kiro workflows', 'kiro agent', 'kas', 'runs', 'steps', 'pause', 'resume'],
  'developer.visual-refresh': ['new look', 'new design', 'redesign', 'new ui'],
  'developer.three-starter-cards-on-a-new-chat': ['first run cards', 'start screen cards', 'new chat suggestions', 'show more ideas', 'page guides'],
  'webhooks.accept-webhooks': ['webhook', 'incoming webhook', 'http hook', 'external triggers'],
  'developer.which-judge-answers': ['judge', 'pick a judge', 'judge choice', 'small model or decision model'],
  'developer.worker-status-under-the-reply': ['worker status in chat', 'workers under the reply', 'see what workers are doing', 'conductor worker count'],
  // The "Chats that act on their own" group (DevSwitchesSection.tsx).
  'developer.let-tools-on-this-computer-message-a-chat-on-their-own': ['mcp event subscriptions', 'tool wakes a chat', 'subscribe to server events', 'chat reacts to events'],
  'developer.tell-a-chat-when-a-file-or-page-it-follows-changes': ['mcp resource subscriptions', 'watch a file for changes', 'resource updates wake a chat', 'follow a page'],
  'developer.file-and-page-updates-wait-safely-for-a-busy-chat': ['durable resource wakes', 'event service inbox', 'keep updates after restart'],
  'developer.messages-from-other-programs-wait-safely-for-a-busy-chat': ['webhook inbox', 'durable webhook messages', 'keep webhook messages after restart', 'queued webhook messages'],
  'developer.keep-a-chat-s-loops-running-through-a-restart': ['loops on schedule', 'nudge loop survives restart', 'monitor loop quiet time', 'autonudge schedule'],
  'developer.recheck-scheduled-messages-that-wait': ['wake-up permissions', 'scheduled message check', 'wake policy at claim', 'schedule policy check', 'governance check wake', 'cron capability at claim'],
  'developer.keep-waiting-messages-with-the-chat-s-scheduled-wake-ups': ['webhook wake inbox', 'webhook messages through the chat inbox', 'webhook messages with schedules'],
  'developer.send-a-recurring-message-missed-while-kiro-crew-was-stopped': ['missed minute at start', 'missed wake-up after restart', 'catch up missed schedule', 'late cron wake'],
  'developer.resend-work-reports-cut-off-by-a-kiro-crew-restart': ['patrol wake outbox', 'conductor patrol restart', 'work ledger wake on disk', 'patrol wake sent again', 'missed check-in'],

  // General: the agent import and the Back up & restore configuration card.
  'general.back-up-restore-configuration': ['import', 'import configuration', 'import settings', 'import config', 'restore', 'restore settings', 'backup', 'export', 'export settings', 'snapshot', 'config snapshot', 'settings snapshot'],
  'general.import-from-another-agent': ['import sessions', 'import memories', 'import from claude code', 'import from gemini', 'import from codex', 'migrate from another agent', 'bring in my sessions'],

  // Display
  'chat.color-the-thread-header': ['title bar color', 'colored header', 'header band', 'chat header tint', 'color dot'],
  'display.command-completion': ['terminal autocomplete', 'shell completion', 'tab completion', 'completion popup', 'command suggestions'],
  'display.contrast': ['high contrast', 'more contrast', 'increase contrast', 'follow system contrast', 'low vision', 'always high', 'high contrast theme'],
  'display.copy-on-select': ['terminal copy on select', 'select to copy in terminal', 'clipboard', 'mouse selection in the terminal', 'copy text', 'selection toolbar'],
  'display.ctrl-c-and-ctrl-v-copy-and-paste': ['terminal copy paste', 'paste in terminal', 'ctrl c interrupts', 'running command', 'selected text'],
  'display.cursor-style': ['block cursor', 'bar cursor', 'underline cursor', 'terminal cursor', 'caret', 'cursor shape'],
  'display.custom-font': ['my own font', 'install a font', 'font file', 'custom typeface', 'nerd font', 'programming ligatures', 'glyphs'],
  'display.dark-from': ['dark mode schedule', 'dark at night', 'auto dark mode time', 'time zone', 'scheduled mode'],
  'chat.default-for-new-sessions': ['session color', 'chat color', 'color coding', 'auto cycle colors'],
  'display.default-shell': ['bash', 'zsh', 'fish', 'powershell', 'terminal shell', 'change shell', 'shell path', '$shell', 'windows', 'macos', 'linux', 'windows powershell', 'built-in terminal', 'absolute path'],
  'chat.display-mode': ['sidebar colors', 'session colors in sidebar', 'colored sidebar'],
  'display.editor': ['open in vs code', 'vscode', 'cursor editor', 'open file in editor', 'remote ssh editor', 'remote-ssh', 'file menu', 'side-panel'],
  'display.enable-ligatures': ['font ligatures', 'code ligatures', 'arrow ligatures', 'programming ligatures'],
  'general.explore': ['explore button', 'milestones', 'explore in the sidebar', 'try today card'],
  'display.external-terminal-app': ['iterm', 'terminal app', 'open in terminal', 'warp', 'ghostty', 'files tab', 'supported apps'],
  'display.font': ['terminal font', 'terminal typeface', 'nerd font', 'powerline', 'glyphs'],
  'display.font-family': ['typeface', 'monospace', 'sans-serif', 'change font', 'atkinson hyperlegible', 'opendyslexic', 'code font'],
  'display.font-size': ['terminal text size', 'bigger terminal text', 'smaller terminal text', 'pixels'],
  'chat.highlight-recent-sessions': ['recent chats highlight', 'highlight new sessions', 'recently used sessions', 'accent stripe', 'most recently active'],
  'chat.intensity': ['sidebar color strength', 'vivid colors', 'soft colors', 'color intensity', 'color tint'],
  'chat.interface': ['chat mode', 'cli mode', 'bubbles', 'terminal', 'line by line', 'cli-style', 'line-by-line output'],
  'general.hide-pets-from-screen-capture': ['pet not showing', 'pet does not appear', 'companion not visible', 'pet in screenshots', 'content protection', 'screen recordings', 'screen sharing', 'mochi', 'crew companion'],
  // What users call the behaviour, whatever their platform names the tray.
  'general.keep-running-in-the-background-after-closing-the-window': ['close to tray', 'quit on close', 'exit on close', 'run in background', 'system tray', 'close button'],
  'general.language': ['ui language', 'dashboard language', 'change language', 'interface language', 'chinese', 'japanese', 'translate the app', 'dashboard interface'],
  'display.latitude': ['sunrise location', 'sunset location', 'coordinates', 'where i am'],
  'display.light-from': ['light mode schedule', 'light in the day', 'auto light mode time', 'time zone', 'scheduled mode'],
  'display.longitude': ['sunrise location', 'sunset location', 'coordinates', 'where i am'],
  'general.minimize-to-tray': ['minimize to system tray', 'hide in tray', 'menu bar', 'taskbar'],
  'display.mode': ['dark mode', 'light mode', 'theme', 'appearance', 'dark', 'light', 'night', 'night mode', 'dark theme', 'light theme'],
  'display.overlays': ['theme overlays', 'background effects', 'visual effects'],
  'chat.palette': ['sidebar palette', 'color palette for sessions', 'categorical colors'],
  'display.persona': ['theme persona', 'theme character', 'mascot'],
  'general.reopen-where-i-left-off': ['restore last page', 'open where i was', 'resume last view'],
  'display.reuse-the-current-terminal': ['same terminal window', 'reuse terminal tab', 'copy command to terminal', 'run in terminal', 'selected terminal tab'],
  'general.reverse-trackpad-swipe': ['natural scrolling', 'invert swipe', 'swipe direction', 'two-finger swipe', 'chrome', 'firefox', 'safari', 'macos'],
  'display.show-channels': ['hide channels', 'channels in left rail', 'remove channels from sidebar'],
  'display.show-discover-in-the-sidebar': ['hide discover', 'discover in left rail', 'remove discover from sidebar', 'library', 'app updates', 'discover apps'],
  'general.show-search-in-the-top-bar': ['search bar', 'top bar search', 'hide search box', 'cpu and mem readings', 'dsk reading', 'keyboard shortcuts', 'search shortcut', 'narrower windows'],
  'display.show-task-runner': ['hide task runner', 'task runner in left rail', 'turn off task runner', 'stop new task runs'],
  'general.show-tray-icon': ['tray icon', 'menu bar icon', 'hide tray icon', 'system tray icon', 'macos menu bar'],
  'chat.show-linked-items-expanded-on-session-cards': ['session cards', 'linked pull requests', 'pr chips', 'expand links', 'linked issues'],
  'chat.show-unread-dot-on-session-cards': ['unread badge', 'unread indicator', 'blue dot'],
  'display.sounds': ['theme sounds', 'ui sounds', 'click sounds'],
  'display.ssh-host': ['remote ssh host', 'ssh config host', 'dev box name', 'dev-box', '~/.ssh/config', 'host name'],
  'display.switch-at': ['sunrise and sunset', 'follow the sun', 'dark at sunset', 'light at sunrise', 'theme schedule'],
  'display.theme': ['theme', 'appearance', 'skin', 'palette', 'color theme', 'colour theme', 'colors', 'colours', 'change colors', 'change colours', 'app appearance', 'color scheme', 'colour scheme'],
  'general.touch-screen-layout': ['tablet layout', 'touch mode', 'ipad layout', 'bigger tap targets'],
  'display.translucent-panels': ['transparency', 'blur', 'see-through panels', 'frosted glass'],
  'general.use-command-bar': ['cmd k', 'ctrl k', 'command palette', 'quick open', 'cmd+k', 'ctrl+k', 'search palette'],
  'general.start-in-focus-mode': ['focus mode by default', 'open in focus mode', 'hide the top bar', 'hide the nav rail', 'distraction free', 'zen mode', 'focus mode button', 'touch screen'],
  'display.zoom-level': ['magnification', 'scale', 'bigger', 'smaller', 'bigger text', 'smaller text', 'accessibility', 'zoom in', 'zoom out'],

  // Display: the Bot status mark on avatars.
  'display.bot-status-mark': ['spinning dot', 'orbit dot', 'bot animation', 'avatar dot', 'status dot color', 'stop the moving dot', 'colored face', 'colored circle', 'colored dot'],

  // Instances
  'instances.auto-connect-crews': ['connect remote crews on start', 'auto connect remote crew', 'reconnect crews'],
  'instances.crews-kept-loaded': ['warm crews', 'how many crews stay loaded', 'loaded remote crews'],
  'instances.enable-remote-crew-management': ['remote crews', 'add a remote crew', 'cloud desktop crew', 'remote crew management is disabled', 'enable remote crew management', 'turn off remote crew', 'disable remote crew management', 'hide the crew switcher', 'remote crew off'],
  'instances.phone-access': ['use this on your phone', 'open crew on my phone', 'tailscale', 'qr code'],
  'instances.remote-control': ['use from my phone', 'kiro mobile', 'reach crew from other devices', 'relay', 'turn off remote control'],

  // Agent Harness. fuzzyMatch is literal, so the spaced, hyphenated and joined
  // spellings of "log out" are separate entries.
  'kiro-account.kiro-sign-in': ['log out', 'logout', 'log-out', 'signout', 'sign-out', 'account', 'change account', 'another account', 'login', 'log in', 'credits', 'balance', 'usage', 'plan', 'not signed in to kiro', 'kiro sign-in', 'company sso', 'sign out', 'switch account', 'builder id', 'kiro login'],

  // Memory
  'memory.pinned-memory': ['pin memories', 'pinned memories', 'pin a memory to a chat', 'keep memories after compaction', 'turn on pinned memory'],
  'memory.show-removed-lesson-notice-in-chat': ['removed lesson notice', 'lesson removed message', 'contradicting lesson removed', 'hide lesson removal notice', 'lesson sweep notice'],
  'memory.weekly-note-in-the-bell': ['repeated failures', 'repeated tool failures', 'tool keeps failing', 'failure notice', 'weekly failure note'],

  // Notifications
  'notifications.do-not-disturb': ['do not disturb', 'dnd', 'pause all notifications', 'snooze notifications', 'silence notifications for an hour', 'stop notifications until i turn them off', 'hide badges and banners', 'push', 'muted', 'critical notifications'],
  'notifications.let-me-choose-how-bots-notify-me': ['notification feedback', 'alert me show quietly hide', 'sooner later not needed', 'learn when to ping from my answers', 'teach bots when to notify me', 'learned notification rules', 'quieter bot notifications', 'undo a learned rule'],
  'notifications.mark-sessions-unread-only-when-they-need-you': ['unread only when needed', 'fewer unread chats', 'unread badge rules'],
  'notifications.mute-sounds': ['silence all sounds', 'no sounds', 'turn off sounds'],
  'notifications.notify-me-even-when-kiro-crew-is-closed': ['push notifications', 'notifications when closed', 'background notifications'],
  'notifications.notify-when-a-background-chat-finishes': ['chat done notification', 'tell me when a chat finishes', 'background chat alert', 'window is minimized', 'system notification', 'another app'],
  'notifications.only-notify-for-longer-turns': ['skip quick turn alerts', 'notify only for long turns', 'fewer notifications'],
  'notifications.silence-chats-opened-by-bots-and-scheduled-jobs': ['silence bot workers', 'mute worker sounds', 'no sound from agent-opened chats', 'stop worker notifications', 'in-app banner', 'push notifications'],
  'notifications.play-sound-on-new-notifications': ['alert', 'audio', 'mute', 'silent', 'notification sound', 'ding', 'turn off notification sound', 'beep'],
  'notifications.play-sounds-only-during-set-hours': ['quiet hours', 'night mode for sounds', 'sound schedule'],
  'notifications.show-a-banner-while-this-window-is-open': ['in-app banner', 'toast', 'popup notification'],
  'notifications.include-remote-crews': ['notifications from other computers', 'remote crew notifications', 'answer remote crews from the bell', 'all crews in one bell'],
  'notifications.smart-notification': ['notifications that wait on me', 'hide noisy notifications', 'only important notifications', 'quieter notifications', 'failed tasks', 'failed scheduled jobs', 'hidden notifications'],
  'notifications.sound-category-agent': ['agent message sound', 'proactive message sound'],
  'notifications.sound-category-all': ['default notification sound', 'fallback sound', 'category-specific override'],
  'notifications.sound-category-approval': ['approval sound', 'question sound', 'needs approval sound'],
  'notifications.sound-category-cron': ['scheduled job sound', 'cron sound', 'reminder sound', 'completions', 'scheduled job completions'],
  'notifications.sound-category-dictation': ['dictation stopped sound', 'dictation interrupted sound', 'dictation stops'],
  'notifications.sound-category-heartbeat': ['heartbeat sound', 'heartbeat result sound', 'task results', 'heartbeat task results'],
  'notifications.sound-category-hook': ['webhook sound', 'hook trigger sound', 'triggers', 'external hook triggers'],
  'notifications.sound-category-skills': ['skill candidate sound', 'new skill sound', 'skill candidates'],
  'notifications.sound-category-subagent': ['subagent done sound', 'worker finished sound', 'completions', 'background subagent completions'],
  'notifications.sound-category-taskrunner': ['task done sound', 'task runner sound', 'completions', 'task runner completions'],
  'notifications.sound-category-turn': ['turn finished sound', 'reply done sound', 'handoff sound'],
  // The lasting way to silence a kind of notification (the keep-or-mute prompt
  // under a new channel's first notification is one-time).
  'notifications.sources': ['mute', 'priority', 'channel', 'per-app', 'silence', 'turn off notifications', 'turn off these notifications', 'mute a notification source', 'stop getting notifications', 'alert on every session close', 'muted', 'muted notifications'],
  'notifications.volume': ['loudness', 'sound level', 'quieter', 'louder'],

  // Privacy
  'privacy.record-metrics': ['metrics', 'local metrics', 'usage metrics', 'telemetry'],
  'privacy.send-anonymous-usage-heartbeat': ['telemetry', 'analytics', 'phone home', 'opt out of tracking', 'usage ping'],

  // Secrets
  'secrets.jira-api-token': ['jira token', 'jira key', 'connect jira'],
  'secrets.wakatime-api-key': ['wakatime key', 'wakatime token', 'coding time tracking'],

  // Security
  'security.ask-me-before-running-tools-set-to-auto-approve-in-a-tool-server-s-settings': ['autoApprove', 'auto approve', 'honour_auto_approve', 'pre-approved tools', 'tools a server marks as safe', 'tools an MCP server pre-approves'],
  'security.bots-missing': ['lost bots', 'bots disappeared', 'restore settings', 'undo settings change', 'put back bots'],
  'security.config-pending': ['config.json edited', 'settings changed outside', 'pending config changes', 'apply config edits'],
  'security.denied-commands': ['deny', 'denylist', 'blocklist', 'blocked commands', 'command rules', 'command blocked'],
  'security.governance-policy': ['policy', 'admin policy', 'security policy', 'governance'],
  'security.how-long-auto-approve-stays-on': ['yolo', 'yolo mode', 'auto-approve', 'auto approve', 'skip permissions', 'dangerously skip permissions', 'permissions', 'ttl', 'duration', 'expiry', 'until shutdown'],
  'security.let-the-agent-s-browser-reach-your-local-network': ['local network access', 'private network', 'private ip', 'intranet api', 'failed to fetch', 'local_network_access'],
  'security.live-security-posture': ['security status', 'posture', 'security check', 'security overview'],
  'security.redact-credentials': ['redaction', 'hide secrets', 'mask tokens', 'redacted links', 'turn off redaction', 'censor passwords'],
  'security.stop-the-agent-from-editing-its-own-permission-rules': ['kiro-cli', 'permissions.yaml', 'permission rules', 'protect_kiro_permission_rules', 'changing its own permission rules'],
  'security.trust-every-third-party-app': ['apps', 'third party', 'auto approve apps', 'trust'],
  'security.trust-this-machine-s-tailnet-name': ['lan', 'network', 'remote', 'expose', 'tailscale', 'origin', 'tailscale name', 'open from another device', 'lan access', 'trusted origin'],
  'security.your-custom-denies': ['my deny rules', 'custom deny regex', 'block a command', 'deny pattern'],

  // Session environments
  'session-environments.coder-url': ['coder server', 'coder address', 'coder deployment url'],
  'session-environments.default-for-new-chats': ['default environment', 'new chats run remotely', 'default workspace'],
  'session-environments.machine-size': ['instance size', 'cpu and memory', 'bigger machine', 'workspace size'],
  'session-environments.secret-name-for-the-token-usually-sprites-token': ['sprites token', 'sprites secret', 'environment token'],
  'session-environments.start-new-chats-on-a-profile': ['environment profile', 'workspace profile', 'start chats remotely'],
  'session-environments.stop-workspaces-when-kiro-crew-shuts-down': ['stop remote workspaces', 'shut down workspaces', 'stop billing on exit'],

  // Shortcuts
  'shortcuts.enable-shortcuts': ['keyboard shortcuts', 'hotkeys', 'key bindings', 'turn off shortcuts'],
  'shortcuts.search-everywhere': ['search shortcut', 'double shift', 'search hotkey'],
  'shortcuts.use-ctrl-not-option-for-chat-1-9': ['switch chats with number keys', 'ctrl 1', 'option 1', 'chat number shortcuts'],

  // Skills
  'skills.auto-generate-skills-from-sessions': ['learn skills', 'skill suggestions', 'make skills from chats', 'auto skills', 'draft skills', 'reusable procedure', 'reusable skill'],
  'skills.extra-skill-paths': ['skill folders', 'load skills from folder', 'custom skills directory', 'duplicate name'],
  'skills.require-approval-before-generated-skills-go-live': ['approve skills', 'review new skills', 'skill approval', 'pending queue', 'publish skills', 'text-only skills', 'automatic refinement'],

  // Voice. Dictation (speech to text) rows come from sttSettings, read-aloud
  // (text to speech) rows from voicePanel; a "-2" id is the second of two
  // settings that share a label.
  'voice.animation-while-recording': ['dictation panel', 'dictation window', 'transcript panel', 'show what i said'],
  'voice.auto-speak-only-replies-to-dictated-messages': ['speak after dictation', 'read aloud after dictation', 'only speak when i dictate', 'quiet when typing', 'silent for typed messages'],
  'voice.auto-speak-responses': ['tts', 'speak', 'read aloud', 'narrate', 'text-to-speech', 'automatic speech', 'auto read', 'read replies aloud', 'speak every answer', 'turn off read aloud'],
  'voice.auto-submit-when-i-finish-speaking': ['send after speaking', 'auto send dictation', 'hands free'],
  'voice.aws-profile-amazon-polly': ['polly profile', 'polly credentials', 'text to speech aws profile'],
  'voice.aws-profile-transcribe': ['transcribe profile', 'transcribe credentials', 'speech to text aws profile'],
  'voice.aws-region-amazon-polly': ['polly region', 'text to speech region'],
  'voice.aws-region-transcribe': ['transcribe region', 'speech to text region'],
  'voice.custom-model-file': ['whisper model file', 'own speech model', 'local model file', 'whisper.cpp'],
  'voice.custom-vocabulary': ['dictation words', 'names dictation gets wrong', 'transcription vocabulary', 'custom words'],
  'voice.decode-threads': ['dictation cpu threads', 'whisper threads', 'transcription speed'],
  'voice.enabled': ['dictation', 'turn on dictation', 'turn off dictation', 'voice input', 'speech to text on'],
  'voice.engine': ['speech engine', 'tts engine', 'read aloud engine'],
  'voice.file-fingerprint-sha-256': ['model checksum', 'sha256', 'verify model file'],
  'voice.hold-the-message-box-to-talk': ['press and hold to talk', 'hold to dictate', 'long press mic'],
  'voice.hold-time': ['long press time', 'hold duration', 'press and hold delay'],
  'voice.how-the-key-works': ['push to talk', 'hold to talk', 'toggle dictation', 'press on off'],
  'voice.language': ['stt', 'dictation', 'microphone', 'whisper', 'transcribe', 'speech-to-text', 'dictation language', 'bcp-47 code'],
  'voice.language-2': ['read aloud language', 'tts language', 'spoken reply language'],
  'voice.microphone': ['mic', 'input device', 'pick a microphone', 'headset mic', 'microphone permission'],
  'voice.mixed-languages': ['code switching', 'two languages in one sentence', 'bilingual dictation'],
  'voice.model': ['speech recognition model', 'whisper model', 'dictation model'],
  'voice.provider': ['dictation provider', 'speech to text service', 'amazon transcribe', 'local whisper'],
  'voice.provider-2': ['text to speech provider', 'amazon polly', 'tts provider', 'built-in voice'],
  'voice.send-when-i-stop-recording': ['send when recording stops', 'auto send voice message'],
  'voice.shortcut-key': ['voice hotkey', 'dictation hotkey', 'push to talk key', 'right option key', 'mic shortcut'],
  'voice.show-words-while-i-speak': ['streaming', 'live transcription', 'words appear as i talk', 'streaming dictation'],
  'voice.slide-to-send-on-the-phone': ['slide up and right to send', 'swipe to send voice', 'mobile voice gesture'],
  'voice.speed': ['speech speed', 'talk faster', 'talk slower', 'reading speed', 'tts speed', 'read aloud speed', 'speech rate'],
  'voice.tap-vs-hold-cutoff': ['tap or hold', 'tap time', 'hold threshold'],
  'voice.tell-the-agent-this-was-dictated': ['mark dictated messages', 'voice message note', 'tell the agent i spoke'],
  'voice.tidy-up-transcripts-with-ai': ['clean up dictation', 'fix transcript', 'remove filler words', 'polish dictation', 'punctuation'],
  'voice.use-a-key-to-start-dictation': ['dictation shortcut', 'turn off the dictation key', 'option key asks for microphone', 'keyboard dictation'],
  'voice.voice': ['voice choice', 'pick a voice', 'speaker voice', 'tts voice', 'read aloud voice', 'narrator voice', 'polly voice'],
}

/**
 * One-word SETTINGS_KEYWORDS entries that find_ui keeps for a setting. find_ui
 * answers a whole one-word question with confidence, so list a word here only
 * when a bare "colors" should mean this setting and nothing else. Every word
 * must also be in that setting's SETTINGS_KEYWORDS list (the generator fails
 * otherwise, and on an unknown id); the other find_ui filters still apply.
 */
export const GUIDE_ONE_WORD_TERMS: Record<string, string[]> = {
  'display.theme': ['colors', 'colours', 'appearance'],
}

/**
 * The name a renamed row had before, as a catalog key, so that a search for the old
 * name finds the row in the reader's own language too. The words above are English.
 */
export const FORMER_NAME_KEYS: Record<string, string> = {
  'computer-use.automatic-screenshots-in-chats': 'settings.formerNames.attach_screenshots',
  'computer-use.controls-read-per-window': 'settings.formerNames.max_tree_nodes',
  // A button the switch replaced, not a rename.
  'computer-use.enable-computer-use': 'settings.formerNames.computer_use_step',
  'developer.keep-a-chat-s-loops-running-through-a-restart': 'settings.formerNames.loop_check_ins',
  // The Remote Crew off card's button, now the Use Remote Crew switch.
  'instances.enable-remote-crew-management': 'pages.settings.instancesPanel.enable_remote_crew_management',
  'voice.animation-while-recording': 'settings.formerNames.dictation_panel',
  'voice.show-words-while-i-speak': 'settings.formerNames.streaming',
  'voice.slide-to-send-on-the-phone': 'settings.formerNames.slide_to_send',
}
