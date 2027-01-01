/**
 * Registered UI locations on the Sessions (chat) page. One area of
 * `UI_LOCATIONS`; see `../descriptors.ts` for the two-step contract.
 */
import type { UiLocationArea } from '../types'

export const LOCATIONS = {
  'chat.sessions-sidebar-toggle': {
    kind: 'toggle',
    label: { from: 'attr', attr: 'aria-label', key: 'pages.chatPage.show_sessions_sidebar' },
    // Open, the button reads its hide name; the fold-held rail toggle can share it, so it is named here too.
    aliasKeys: ['pages.chatPage.show_sessions', 'pages.chatPage.hide_sessions_sidebar'],
    placements: [{
      surface: 'chat', parent: 'page.chat', entry: 'toolbar',
      requires: [
        { kind: 'viewport', value: 'desktop' },
        { kind: 'condition', id: 'has_open_sessions' },
        { kind: 'condition', id: 'full_dashboard' },
      ],
    }],
  },
  'chat.mobile-sessions-toggle': {
    kind: 'toggle',
    label: { from: 'attr', attr: 'aria-label' },
    placements: [{
      surface: 'chat', parent: 'page.chat', entry: 'header',
      requires: [{ kind: 'viewport', value: 'mobile' }],
    }],
  },
  'chat.older-sessions': {
    kind: 'disclosure',
    aliasKeys: ['pages.chatSidebar.older_sessions'],
    terms: {
      en: [
        'old chats', 'old sessions', 'old conversations', 'past chats', 'past conversations',
        'past sessions', 'previous chats', 'previous conversations', 'previous sessions',
        'closed chats', 'closed sessions', 'chat history', 'conversation history',
        'session history', 'history',
      ],
      'zh-CN': ['历史对话', '历史会话', '历史聊天', '会话历史', '对话历史', '聊天历史', '以前的聊天', '以前的会话', '以前的对话', '过去的对话', '旧会话', '旧聊天', '聊天记录', '历史记录'],
      hi: ['पुरानी चैट', 'पिछली बातचीत', 'पुराने सेशन', 'चैट इतिहास'],
      es: ['chats antiguos', 'conversaciones anteriores', 'historial de chats', 'historial'],
      fr: ['anciennes conversations', 'conversations précédentes', 'sessions précédentes', 'historique des discussions', 'historique'],
      bn: ['পুরনো চ্যাট', 'আগের কথোপকথন', 'চ্যাট ইতিহাস'],
      pt: ['conversas antigas', 'conversas anteriores', 'sessões anteriores', 'histórico de conversas', 'histórico'],
      ru: ['старые чаты', 'прошлые разговоры', 'предыдущие сессии', 'история чатов', 'история'],
      de: ['alte Chats', 'frühere Unterhaltungen', 'frühere Sitzungen', 'Chatverlauf', 'Verlauf'],
      ja: ['過去の会話', '以前のチャット', '古いセッション', 'チャット履歴', '履歴'],
      ko: ['이전 대화', '지난 대화', '채팅 기록', '대화 기록'],
      it: ['chat precedenti', 'conversazioni passate', 'sessioni precedenti', 'cronologia chat', 'cronologia'],
    },
    placements: [
      {
        surface: 'chat', parent: 'page.chat', entry: 'sidebar',
        // With no open sessions the sidebar is forced open and the toggle is not
        // drawn; while it is pinned open the toggle reads "Hide". So the toggle
        // is a step only while the sidebar is collapsed.
        requires: [
          { kind: 'viewport', value: 'desktop' },
          { kind: 'shown_by', location: 'chat.sessions-sidebar-toggle', when: 'sessions_sidebar_collapsed' },
        ],
      },
      {
        surface: 'chat', parent: 'page.chat', entry: 'sidebar',
        requires: [
          { kind: 'viewport', value: 'mobile' },
          { kind: 'shown_by', location: 'chat.mobile-sessions-toggle', when: 'sessions_drawer_closed' },
        ],
      },
    ],
  },
  // The New button in the sessions sidebar header (chat-sidebar/SidebarHeader.tsx). Its visible
  // text switches between "New" and "Creating…" and is hidden in a narrow
  // header, so the label is the static accessible name; "New chat" is its title.
  // Drawn in the sidebar, so it is reached exactly like Older Sessions.
  'chat.new-session': {
    kind: 'button',
    label: { from: 'attr', attr: 'aria-label' },
    aliasKeys: ['pages.chatSidebar.new_chat'],
    terms: {
      en: [
        'new conversation', 'start a conversation', 'start a chat', 'start a new chat', 'begin a chat',
        'create a chat', 'new session', 'create a session', 'open a new chat',
      ],
      'zh-CN': ['新对话', '新聊天', '新建会话', '新建聊天', '开始对话', '开始聊天', '新开对话', '开一个新对话'],
      ja: ['新しい会話', 'チャットを始める'],
      ko: ['새 대화', '대화 시작'],
      es: ['nueva conversación', 'empezar un chat'],
      fr: ['nouvelle conversation', 'démarrer une discussion'],
      de: ['neue Unterhaltung', 'Chat starten'],
      pt: ['nova conversa', 'começar um chat'],
      it: ['nuova conversazione', 'iniziare una chat'],
      ru: ['новый разговор', 'начать чат'],
    },
    placements: [
      {
        surface: 'chat', parent: 'page.chat', entry: 'sidebar',
        requires: [
          { kind: 'viewport', value: 'desktop' },
          { kind: 'shown_by', location: 'chat.sessions-sidebar-toggle', when: 'sessions_sidebar_collapsed' },
        ],
      },
      {
        surface: 'chat', parent: 'page.chat', entry: 'sidebar',
        requires: [
          { kind: 'viewport', value: 'mobile' },
          { kind: 'shown_by', location: 'chat.mobile-sessions-toggle', when: 'sessions_drawer_closed' },
        ],
      },
    ],
  },
  // The chat pane's empty state (ChatEmptyState), drawn only while no session is
  // open there: a different site, label and host from the sidebar button. In a
  // popout whose session was closed elsewhere it reads "Start a new chat here".
  'chat.start-new-chat': {
    kind: 'button',
    label: { from: 'text', key: 'pages.chatPage.start_a_new_chat' },
    terms: {
      en: ['new conversation', 'start a conversation', 'begin a chat', 'create a chat'],
      'zh-CN': ['新对话', '新聊天', '开始对话', '新建对话'],
    },
    placements: [{
      surface: 'chat', parent: 'page.chat', entry: 'content',
      requires: [{ kind: 'condition', id: 'no_active_session' }],
    }],
  },
  // The model chip in the composer's shelf (ContextShelf ModelChip). Its text,
  // title and accessible name are the session's model and effort (runtime
  // data), so the index carries a description of what it is, never a label to
  // quote. Disabled while a response runs ("Stop the current response to
  // switch model"), hence the condition.
  'chat.model-picker': {
    kind: 'button',
    label: { from: 'description', attr: 'aria-label', key: 'uiLocations.description.chat_model_picker' },
    // What a guide's panel calls it: the chip shows the model's own name.
    aliasKeys: ['pages.kiroCrewAgentsPage.model'],
    terms: {
      en: [
        'change the model for this chat', 'change the model', 'switch the model', 'change model', 'switch model',
        'choose a model', 'pick a model', 'model picker', 'select a model', 'which model', 'reasoning effort',
      ],
      'zh-CN': ['换模型', '切换模型', '更换模型', '选择模型', '选模型', '模型选择', '推理强度'],
      ja: ['モデルを変更', 'モデルを切り替え'],
      ko: ['모델 변경', '모델 바꾸기'],
      es: ['cambiar el modelo', 'elegir modelo'],
      fr: ['changer de modèle', 'choisir un modèle'],
      de: ['Modell wechseln', 'Modell ändern'],
      pt: ['mudar o modelo', 'trocar de modelo'],
      it: ['cambiare modello', 'scegliere il modello'],
      ru: ['сменить модель', 'выбрать модель'],
    },
    placements: [{
      surface: 'chat', parent: 'page.chat', entry: 'toolbar',
      requires: [
        { kind: 'condition', id: 'session_open' },
        // The shelf unmounts with a collapsed message box (ChatInput).
        { kind: 'shown_by', location: 'composer.expand', when: 'composer_collapsed' },
        // No `no_response_running`: a pick during a response is taken and
        // applied from the next message (ModelChip), so the chip is never disabled.
      ],
    }],
  },
  // The memory-mode chip (MemoryModeChip), above the composer or on the
  // orchestrator welcome screen: either way only while the open session has no
  // messages yet. Its text depends on the mode ("Choose memory mode", or the
  // way back from incognito/temporary), so it is a description, too.
  'chat.memory-mode': {
    kind: 'button',
    label: { from: 'description', key: 'uiLocations.description.chat_memory_mode' },
    terms: {
      en: [
        'memory mode', 'incognito', 'incognito mode', 'temporary chat', 'private chat',
        "don't remember this chat", 'turn off memory', 'chat without memory',
      ],
      'zh-CN': ['记忆', '记忆模式', '无痕模式', '隐身模式', '临时对话', '不保存记忆', '关闭记忆'],
      ja: ['メモリーモード', 'シークレットモード'],
      ko: ['메모리 모드', '시크릿 모드'],
      es: ['modo de memoria', 'modo incógnito'],
      fr: ['mode mémoire', 'mode incognito'],
      de: ['Gedächtnismodus', 'Inkognito-Modus'],
      pt: ['modo de memória', 'modo anônimo'],
      it: ['modalità memoria', 'modalità in incognito'],
      ru: ['режим памяти', 'режим инкогнито'],
    },
    placements: [{
      surface: 'chat', parent: 'page.chat', entry: 'content',
      requires: [{ kind: 'condition', id: 'empty_session' }],
    }],
  },
  // The session title in the chat header (SessionTitleControl): clicking it
  // opens the inline rename editor. Its text and accessible name are the
  // session's own name, so the index carries a description. The phone's top
  // bar draws the title inside the session menu's trigger instead (rename is a
  // row of that menu there), so this placement is desktop only.
  'chat.session-title': {
    kind: 'button',
    label: { from: 'description', attr: 'aria-label', key: 'uiLocations.description.chat_session_title' },
    terms: {
      en: [
        'rename this chat', 'rename a chat', 'rename the session', 'rename a session', 'change the chat name',
        'give this chat a different name', 'change the session title', 'edit the chat title', 'name this chat',
      ],
      'zh-CN': ['重命名会话', '重命名对话', '给对话改名', '对话改名', '修改会话名称', '修改对话标题', '改会话名字'],
      ja: ['チャットの名前を変更', 'セッション名を変更'],
      ko: ['채팅 이름 바꾸기', '세션 이름 변경'],
      es: ['renombrar el chat', 'cambiar el nombre de la sesión'],
      fr: ['renommer la discussion', 'renommer la session'],
      de: ['Chat umbenennen', 'Sitzung umbenennen'],
      pt: ['renomear o chat', 'renomear a sessão'],
      it: ['rinominare la chat', 'rinominare la sessione'],
      ru: ['переименовать чат', 'переименовать сеанс'],
    },
    placements: [{
      surface: 'chat', parent: 'page.chat', entry: 'header',
      requires: [{ kind: 'viewport', value: 'desktop' }, { kind: 'condition', id: 'session_open' }],
    }],
  },
  // The chat header's side-panel opener (ChatTitleOverlay), drawn only while the panel
  // is closed; the panel's own header carries the close button. Desktop: the
  // phone's top bar replaces this header.
  'chat.side-panel-open': {
    kind: 'toggle',
    label: { from: 'attr', attr: 'aria-label' },
    terms: {
      en: ['open the chat side panel', 'show the chat side panel', 'chat side panel', 'panel on the right of the chat'],
      'zh-CN': ['打开会话侧边面板', '会话侧边面板', '聊天右侧面板'],
    },
    placements: [{
      surface: 'chat', parent: 'page.chat', entry: 'header',
      requires: [
        { kind: 'viewport', value: 'desktop' },
        { kind: 'condition', id: 'session_open' },
        { kind: 'condition', id: 'full_dashboard' },
      ],
    }],
  },
  // The side panel's tab strip "+" (SidePanel): the menu of views a panel tab
  // can show. The same strip is drawn in the Crewmates page's panel, which is
  // not registered here.
  'chat.side-panel.add': {
    kind: 'button',
    label: { from: 'attr', attr: 'aria-label' },
    terms: {
      en: ['add a side panel tab', 'open another panel view', 'side panel views'],
      'zh-CN': ['添加侧边面板标签页', '侧边面板视图'],
    },
    placements: [{
      surface: 'chat', parent: 'page.chat', entry: 'toolbar',
      requires: [{ kind: 'shown_by', location: 'chat.side-panel-open', when: 'side_panel_closed' }],
    }],
  },
  // The "+" menu's Preview row: opens the Preview tab (WebPreviewPanel), a
  // sandboxed frame of a local dev server the person runs. Only the origins in
  // `dashboard.browser_local_origins` open there; the agent never drives it, and
  // its own browser is the live card in the chat. The empty panel's launcher
  // grid offers the same view; not registered.
  'chat.side-panel.browser': {
    kind: 'menu-item',
    terms: {
      en: [
        'preview tab', 'local preview', 'preview my dev server', 'open localhost in the dashboard',
        'see my vite dev server', 'preview a local web server',
      ],
      'zh-CN': ['预览标签', '本地预览', '预览我的开发服务器', '仪表板里打开 localhost'],
      ja: ['プレビュータブ', 'ローカルプレビュー'],
      ko: ['미리보기 탭', '로컬 미리보기'],
      es: ['pestaña de vista previa', 'vista previa local'],
      fr: ['onglet aperçu', 'aperçu local'],
      de: ['Vorschau-Tab', 'lokale Vorschau'],
      pt: ['aba de pré-visualização', 'pré-visualização local'],
      it: ['scheda anteprima', 'anteprima locale'],
      ru: ['вкладка предпросмотра', 'локальный предпросмотр'],
    },
    placements: [{ surface: 'chat', parent: 'chat.side-panel.add', entry: 'menu' }],
  },
  // The "+" menu's Context breakdown row: opens the Context breakdown tab
  // (ContextBreakdownPanel), whose "Steering in this chat" list (ChatSteeringList)
  // names each global, project and folder steering file and whether this chat
  // receives it. People ask for that list, not the tab, hence the steering terms.
  'chat.side-panel.context': {
    kind: 'menu-item',
    terms: {
      en: [
        'steering in this chat', 'steering files in this chat', 'which steering files does this chat use',
        'is my project steering loaded', 'does this chat follow my steering', 'why is a steering file not included',
        'what context did this chat get',
      ],
      'zh-CN': ['此聊天中的 Steering', '这个对话用了哪些 Steering 文件', '项目 Steering 有没有加载'],
      ja: ['このチャットのステアリング', 'プロジェクトのステアリングが読み込まれているか'],
      ko: ['이 채팅의 스티어링', '프로젝트 스티어링이 로드되었는지'],
      es: ['steering en este chat', 'qué archivos de steering usa este chat'],
      fr: ['steering dans ce chat', 'quels fichiers de steering ce chat utilise'],
      de: ['Steering in diesem Chat', 'welche Steering-Dateien dieser Chat nutzt'],
      pt: ['steering neste chat', 'quais arquivos de steering este chat usa'],
      it: ['steering in questa chat', 'quali file di steering usa questa chat'],
      ru: ['steering в этом чате', 'какие файлы steering использует этот чат'],
    },
    placements: [{ surface: 'chat', parent: 'chat.side-panel.add', entry: 'menu' }],
  },
} as const satisfies UiLocationArea
