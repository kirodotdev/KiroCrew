/**
 * chat-core P5-e contract: the virtualized transcript is ONE unit that every
 * non-page host mounts, not a per-host copy. Source-text guards, in the style
 * of the transport contract and the scroll-shell recipe: jsdom cannot see a
 * scroller's cost, but it can see which module owns it.
 */
import { existsSync, readFileSync } from 'node:fs'
import { resolve } from 'node:path'

const read = (rel: string) => readFileSync(resolve(__dirname, rel), 'utf8')

const HOSTS = {
  ChatPane: read('../components/ChatPane.tsx'),
  SideChat: read('../pages/chat/SideChat.tsx'),
  ChatEmbed: read('../app-sdk/ChatEmbed.tsx'),
}

/** What the "nothing of its own" pins read: ChatPane with the owner modules its
 *  code lives in, the other hosts as they are. */
const OWN_CODE: Record<keyof typeof HOSTS, string> = {
  ...HOSTS,
  ChatPane: [HOSTS.ChatPane, ...[
    'ChatPanePickerMenus.tsx',
    'ChatPaneProps.ts',
    'ChatPaneTranscript.tsx',
    'useChatPaneDraft.ts',
    'useChatPanePickers.ts',
    'useChatPaneSend.ts',
    'useChatPaneTurnControl.ts',
    'useChatPaneUploads.ts',
  ].map(f => read(`../components/${f}`))].join('\n'),
}

describe('chat-core transcript contract', () => {
  it('every non-page host mounts ChatMessageList with the transcript wiring instead of its own scroller', () => {
    // The hook the hosts used to wear is gone with its last consumer.
    expect(existsSync(resolve(__dirname, '../app-sdk/useChatScrollFollow.ts'))).toBe(false)
    for (const [name, src] of Object.entries(HOSTS)) {
      expect(src, `${name} mounts the transcript`).toContain('transcript={{')
      expect(OWN_CODE[name as keyof typeof HOSTS], `${name} has no follow hook of its own`).not.toContain('useChatScrollFollow')
      expect(OWN_CODE[name as keyof typeof HOSTS], `${name} has no transcript scroll div of its own`).not.toMatch(/className="[^"]*overflow-y-auto[^"]*"[^>]*>\s*\n?\s*<div ref=\{follow\.contentRef\}/)
    }
  })

  it('the embed and the pane mount their list and earlier bar with the hand-off off', () => {
    // Both hold state the hand-off's navigation would drop: the embed's whole
    // composer, the pane's staged message quote.
    for (const name of ['ChatEmbed', 'ChatPane'] as const) {
      expect(HOSTS[name], `${name} turns the list's hand-off off`).toMatch(/<ChatMessageList\b[^>]*?\bhandOff=\{false\}/s)
    }
    expect(HOSTS.ChatPane).toContain('onLoad: loadOlder, handOff: false }')
    expect(HOSTS.ChatPane).toContain('onLoad: loadOlderPane, handOff: false }')
  })

  it('each host partitions the height/anchor caches under its own prefix', () => {
    expect(HOSTS.ChatPane).toContain('sessionId: topDown ? `pane:${slotKey}:topdown` : `pane:${slotKey}`')
    expect(HOSTS.SideChat).toContain('sessionId: `side:${slot}`')
    expect(HOSTS.ChatEmbed).toContain('sessionId: `embed:${slotKey}`')
  })

  it('ChatEmbed polls a bounded page and pages earlier history through the transcript bar', () => {
    // The read goes through the embed's transport, whose read path is built
    // by the incremental-read helper, still bounded by `limit`.
    expect(HOSTS.ChatEmbed).toContain('transport.readPage(key, lim, ')
    expect(read('../app-sdk/appKitTransport.ts')).toContain('api.get<Page>(embedReadPath(slot, limit, sent))')
    expect(read('../app-sdk/embedIncrementalRead.ts')).toContain("'?limit=' + limit")
    expect(HOSTS.ChatEmbed).toContain('earlier: { hasMore: canWiden')
    // A rejected widen keeps the settled page on screen and offers a retry.
    expect(HOSTS.ChatEmbed).toContain('const shown = slotData ?? settled')
    expect(HOSTS.ChatEmbed).toContain('onLoad: widenFailed ? retryWiden : widen, handOff: false')
    // A failed FIRST read is an error with a retry, never the empty-session copy.
    expect(HOSTS.ChatEmbed).toContain('testId="chat-embed-load-error"')
    // Placeholder rows survive a widen of the SAME slot only.
    expect(HOSTS.ChatEmbed).toContain("(prevQuery.queryKey as unknown[])[1] === slotKey ? prev : undefined")
  })

  it('VirtualTranscript composes the page virtualizer, the shared shell and the row-identity builders', () => {
    const src = read('../chat-core/transcript/VirtualTranscript.tsx')
    expect(src).toContain("from '../../hooks/virtualizer/useVirtualChat'")
    expect(src).toContain("from '../../pages/chat/TranscriptScrollShell'")
    expect(src).toContain("from './rowKeys'")
    // The page's overlay-header band is the page's; hosts must not reserve it.
    expect(src).toContain('headerSpacer={false}')
    // A top-follow mount tells the shell where its live edge is, so a side-panel
    // slide holds a reader at scrollTop 0. It places its own paging bar, so it
    // does not hand the shell `historyAtBottom`, which would swap the slots again.
    expect(src).toContain('liveEdgeAtTop={topDown}')
    expect(src).not.toContain('historyAtBottom={')
    // Rows are the same measured, indexed blocks the page mounts.
    expect(src).toContain('if (!vi.mounted) return null')
    expect(src).toContain('ref={virt.measureRef(vi.index)}')
    expect(src).toContain('data-display-index={vi.index}')
  })

  it('the page keeps its row-identity import path through a re-export of the chat-core module', () => {
    const page = read('../pages/chat/ChatPageMessageContent.tsx')
    expect(page).toContain("} from '../../chat-core/transcript/rowKeys'")
    const keys = read('../chat-core/transcript/rowKeys.ts')
    for (const name of ['msgIdentityKey', 'turnLeadKey', 'virtualKeyFor', 'uniqueRowKeys', 'stableAnchorIdFor', 'anchorAltIdFor']) {
      expect(keys, name).toContain(`export function ${name}(`)
      expect(page, `page re-exports ${name}`).toContain(name)
    }
  })

  it('ChatMessageList is the SDK seam: a transcript prop that mounts VirtualTranscript, else the bare fragment', () => {
    const list = read('../app-sdk/ChatMessageList.tsx')
    expect(list).toContain("from '../chat-core/transcript/VirtualTranscript'")
    expect(list).toContain('transcript?: TranscriptMount')
    expect(list).toContain('if (transcript) {')
    expect(list).toContain('{displayItems.map(renderDisplayItem)}')
  })
})
