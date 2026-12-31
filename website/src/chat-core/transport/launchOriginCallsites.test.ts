/**
 * Call-site ratchet for `launchOrigin`, the mark a send of software-written text carries.
 *
 * Text that software wrote and sends without the person typing it goes out with
 * `launchOrigin: 'software'` (`launch_origin` on `POST /api/chat`), so the gateway
 * sends it as context and a picture it names stays a path. Every other send is the
 * person's own words: they typed it, or read the exact text and pressed the control.
 *
 * A site is a `sendTurn(` call, an `api.sendChat(` call, a composer `send(` call
 * that passes `isolated` (its fourth argument is anything but `false`), or a raw
 * POST to the chat endpoint. Each is one of:
 *
 * - LAUNCH -- the call passes or forwards the mark.
 * - PERSON -- it does not; the file's reason says why that send is the person's.
 *
 * The table pins both counts per file, so a new site fails here until someone
 * decides which kind it is.
 *
 * A send can also be staged instead of sent: `stagePendingSend(text)`, or a `/chat`
 * address with `autoSend=1`, hands text to the routed chat's auto-send intake, and
 * a `mc:compose-send` event hands it to the page's send. Neither can carry the mark:
 * the intake sends staged text as the composer's own send, and the page's send of an
 * event's text passes none. So text the person did not type is sent with
 * `launchOrigin` instead, or launched with the App SDK's `openChat`, whose intake
 * marks it. The second table pins every staging site per file, with why it needs
 * no mark: the person sees the exact text before it goes, or the text cannot name a
 * picture, or it is an unmarked launch, listed so it is not taken for either.
 */
import { describe, expect, it } from 'vitest'
import { readFileSync, readdirSync, statSync } from 'node:fs'
import { join } from 'node:path'
import ts from 'typescript'

type Counts = { launch: number; person: number; reason: string }

const PINNED: Record<string, Counts> = {
  'src/api/client/chat.ts': { launch: 1, person: 0, reason: 'the dashboard wire under `api.sendChat`: forwards `launch_origin` when its caller passes one' },
  'src/api/decisionCards.ts': { launch: 0, person: 1, reason: 'a decision card’s answer: the person presses the answer the card labels, and the gateway takes the words from the stored card and marks the turn card-origin, never a person’s turn' },
  'src/app-sdk/ChatEmbed.tsx': { launch: 0, person: 1, reason: 'the embed’s own composer: the person types and presses Send' },
  'src/app-sdk/appSendWire.ts': { launch: 1, person: 0, reason: 'the app-sdk wire: forwards `launch_origin` when its caller passes one, and the embed composer passes none' },
  'src/app-sdk/hostSessions.ts': { launch: 1, person: 0, reason: '`send` posts text no person typed into a listed session' },
  'src/app-sdk/useChatSession.ts': { launch: 1, person: 0, reason: 'the seed of the session the hook creates, which no person typed' },
  'src/apps/mochi/panel/panelBridge.ts': { launch: 0, person: 1, reason: 'the panel’s composer: the person types and presses Send' },
  'src/chat-core/transport/sendTurn.ts': { launch: 1, person: 2, reason: 'the default dashboard wire: a send with `launchOrigin` takes the branch that forwards it, and the other two serve sends that carry none' },
  'src/components/crew/MateWorkerQuestions.tsx': { launch: 0, person: 1, reason: 'the person’s answer to a worker’s question' },
  'src/components/notifications/RemoteInboxAnswer.tsx': { launch: 0, person: 1, reason: 'the person’s answer to a remote crew’s question in the bell' },
  'src/components/useChatPaneSend.ts': { launch: 0, person: 3, reason: 'a chat pane’s composer: the typed send, the steer and the follow-up the person sends' },
  'src/hooks/useBrowserLive.ts': { launch: 0, person: 1, reason: 'the note the person types when handing the browser back' },
  'src/hooks/useMemberDocumentComments.ts': { launch: 0, person: 1, reason: 'the comments the person wrote, submitted by them' },
  'src/pages/ChatPage.tsx': { launch: 0, person: 1, reason: 'a card’s Start (`mc:compose-send`): the person reads and edits the text, then presses Start' },
  'src/pages/chat-sidebar/BroadcastPanel.tsx': { launch: 0, person: 1, reason: 'a broadcast the person types' },
  'src/pages/chat-sidebar/NeedsMeHoverCard.tsx': { launch: 0, person: 1, reason: 'the reply the person types in the hover card' },
  'src/pages/chat/ChatHeaderMenu.tsx': { launch: 0, person: 1, reason: 'the sign-in sentence the person sends from the menu, which the gateway reads only from a person’s own message' },
  'src/pages/chat/ChatInput.tsx': { launch: 0, person: 1, reason: 'the side question the person types; its wire posts to the side endpoint' },
  'src/pages/chat/SideChat.tsx': { launch: 0, person: 1, reason: 'Side Chat’s composer; its wire posts to the side endpoint' },
  'src/pages/chat/command-center/AttentionCard.tsx': { launch: 0, person: 1, reason: 'the person’s answer to a question card' },
  'src/pages/chat/crew-window/CrewChatWindow.tsx': { launch: 0, person: 1, reason: 'a crew window’s composer' },
  'src/pages/chat/page/ComposerDockView.tsx': { launch: 0, person: 1, reason: 'the context popover’s Compact now: the person presses the button that names what it does, which sends the chat’s own `/compact`' },
  'src/pages/chat/page/composerSend.ts': { launch: 1, person: 0, reason: 'the composer’s send: forwards `launchOrigin` only on an isolated send whose caller passes it, and a typed send passes none' },
  'src/pages/chat/page/launchIntake.ts': { launch: 1, person: 0, reason: 'the armed launch the routed chat sends, staged here or forwarded from a pop-out' },
  'src/pages/chat/page/turnActions.ts': { launch: 0, person: 1, reason: 'the composer’s steer' },
  'src/pages/desktop-agent/useDesktopAgentPanel.ts': { launch: 0, person: 2, reason: 'the request the person types or speaks in the desktop agent panel, and the words or card answer they give it to steer the running turn' },
  'src/pages/members/MembersPageProfile.tsx': { launch: 0, person: 1, reason: 'the opening message the person writes in the New goal modal' },
  'src/pages/members/sendCardReply.ts': { launch: 0, person: 2, reason: 'a Dashboard card’s reply: the person clicks the button the card labels, and the card’s own route decides what its text may do' },
  'src/pages/useArtifactDetailPageCompanion.ts': { launch: 0, person: 1, reason: 'the artifact comments the person wrote, submitted by them' },
  'src/pages/useChatPageSlotSwitches.ts': { launch: 1, person: 0, reason: 'a follow-up card’s one-click Start' },
  'src/shell/topbar/requestFeature.ts': { launch: 0, person: 1, reason: 'a fixed catalog line; the tracker’s instructions go as pending context' },
}

/** A file's staging sites: `stagePendingSend(` calls, `/chat` addresses that add
 *  `autoSend=1`, and `mc:compose-send` events it dispatches. */
type Staged = { stage: number; autoSendUrl: number; composeSend: number }
type StagedRow = Staged & { why: 'seen' | 'no picture' | 'unmarked launch'; reason: string }

const STAGED: Record<string, StagedRow> = {
  'src/components/chat/GrillCard.tsx': { stage: 0, autoSendUrl: 0, composeSend: 1, why: 'seen', reason: 'a discussion card: the person reads and edits its fields, then presses Start or No thanks' },
  'src/components/commandBar/useCommandBarOverlayActivation.ts': { stage: 1, autoSendUrl: 1, composeSend: 0, why: 'seen', reason: 'a command with an argument: the person reads the resolved text under Will send and presses Enter' },
  'src/components/milestones/useMilestones.ts': { stage: 1, autoSendUrl: 1, composeSend: 0, why: 'no picture', reason: 'a direct-send starter: a shipped catalog prompt that names no path' },
  'src/pages/chat/McpSignInNeededNotice.tsx': { stage: 0, autoSendUrl: 0, composeSend: 1, why: 'seen', reason: 'the person presses the Sign in button that names its server, which sends the catalog sign-in sentence' },
  'src/pages/overview/PromptsTab.tsx': { stage: 0, autoSendUrl: 2, composeSend: 0, why: 'no picture', reason: 'Send to: only the prompt’s `@name` goes out, which cannot name a picture; the gateway expands it as it does a typed `@name`' },
}

/** The event a card dispatches to hand its text to the page's send. */
const COMPOSE_SEND = 'mc:compose-send'
/** A `/chat` address that asks the routed chat to send its staged text. */
const AUTO_SEND_URL = /[?&]autoSend=/

const SRC = join(__dirname, '..', '..')
/** The chat endpoint, as a raw POST spells it. */
const CHAT_POST = /^\/?api\/chat(\?ws=1)?$/
/** What a site that passes or forwards the mark says. */
const CARRIES = /\blaunchOrigin\b|\blaunch_origin\b|'software'/

function* walk(dir: string): Generator<string> {
  for (const name of readdirSync(dir)) {
    const p = join(dir, name)
    if (statSync(p).isDirectory()) {
      if (name !== 'test' && name !== '__mocks__') yield* walk(p)
      continue
    }
    if (/\.(ts|tsx)$/.test(name) && !/\.(test|stories)\./.test(name)) yield p
  }
}

function parse(file: string, source: string): ts.SourceFile {
  return ts.createSourceFile(file, source, ts.ScriptTarget.Latest, true, file.endsWith('.tsx') ? ts.ScriptKind.TSX : ts.ScriptKind.TS)
}

function classify(file: string, source: string): { launch: number; person: number } {
  const sf = parse(file, source)
  const isChatPath = (node: ts.Node | undefined): boolean =>
    !!node && (ts.isStringLiteral(node) || ts.isNoSubstitutionTemplateLiteral(node)) && CHAT_POST.test(node.text)
  // A path held in a constant (`const APP_SEND_PATH = '/api/chat?ws=1'`) is the POST's too.
  const chatPathNames = new Set<string>()
  const collect = (node: ts.Node) => {
    if (ts.isVariableDeclaration(node) && ts.isIdentifier(node.name) && isChatPath(node.initializer)) chatPathNames.add(node.name.text)
    ts.forEachChild(node, collect)
  }
  collect(sf)
  const counts = { launch: 0, person: 0 }
  const count = (site: ts.Node) => {
    if (CARRIES.test(site.getText(sf))) counts.launch++
    else counts.person++
  }
  const visit = (node: ts.Node) => {
    if (ts.isCallExpression(node)) {
      const callee = node.expression
      const [first, , , isolated] = node.arguments
      if (ts.isIdentifier(callee) && callee.text === 'sendTurn') count(node)
      else if (ts.isPropertyAccessExpression(callee) && callee.name.text === 'sendChat') count(node)
      else if (ts.isIdentifier(callee) && callee.text === 'send' && isolated && isolated.kind !== ts.SyntaxKind.FalseKeyword) count(node)
      else if (isChatPath(first) || (first && ts.isIdentifier(first) && chatPathNames.has(first.text))) count(node)
    } else if (ts.isPropertyAssignment(node) && ts.isIdentifier(node.name) && node.name.text === 'path' && isChatPath(node.initializer)) {
      // A request built as `{ path, body }` and posted elsewhere.
      count(node.parent)
    }
    ts.forEachChild(node, visit)
  }
  visit(sf)
  return counts
}

/** Names bound to the `mc:compose-send` literal anywhere (`COMPOSE_SEND_EVENT`). */
function composeSendNames(sources: Map<string, string>): Set<string> {
  const names = new Set<string>()
  for (const [file, source] of sources) {
    if (!source.includes(COMPOSE_SEND)) continue
    const visit = (node: ts.Node) => {
      if (ts.isVariableDeclaration(node) && ts.isIdentifier(node.name) && node.initializer
        && ts.isStringLiteralLike(node.initializer) && node.initializer.text === COMPOSE_SEND) names.add(node.name.text)
      ts.forEachChild(node, visit)
    }
    visit(parse(file, source))
  }
  return names
}

function stagedSites(file: string, source: string, composeNames: Set<string>): Staged {
  const sf = parse(file, source)
  // An import under another name (`stagePendingSend as stage`) is the same call.
  const stageNames = new Set(['stagePendingSend'])
  const eventNames = new Set(composeNames)
  const aliases = (node: ts.Node) => {
    if (ts.isImportSpecifier(node) && node.propertyName) {
      if (node.propertyName.text === 'stagePendingSend') stageNames.add(node.name.text)
      if (composeNames.has(node.propertyName.text)) eventNames.add(node.name.text)
    }
    ts.forEachChild(node, aliases)
  }
  aliases(sf)
  const counts: Staged = { stage: 0, autoSendUrl: 0, composeSend: 0 }
  const isComposeSend = (node: ts.Node | undefined): boolean =>
    !!node && ((ts.isStringLiteralLike(node) && node.text === COMPOSE_SEND) || (ts.isIdentifier(node) && eventNames.has(node.text))
      || (ts.isPropertyAccessExpression(node) && eventNames.has(node.name.text)))
  const visit = (node: ts.Node) => {
    if (ts.isCallExpression(node)) {
      const callee = node.expression
      const [key, value] = node.arguments
      if ((ts.isIdentifier(callee) && stageNames.has(callee.text)) || (ts.isPropertyAccessExpression(callee) && callee.name.text === 'stagePendingSend')) counts.stage++
      // `params.set('autoSend', '1')` adds the flag to an address built in parts.
      if (ts.isPropertyAccessExpression(callee) && ['set', 'append'].includes(callee.name.text)
        && key && ts.isStringLiteralLike(key) && key.text === 'autoSend' && value) counts.autoSendUrl++
    } else if (ts.isNewExpression(node) && ts.isIdentifier(node.expression) && ['CustomEvent', 'Event'].includes(node.expression.text)
      && isComposeSend(node.arguments?.[0])) {
      counts.composeSend++
    } else if (ts.isStringLiteralLike(node) && AUTO_SEND_URL.test(node.text)) {
      counts.autoSendUrl++
    } else if ((ts.isTemplateHead(node) || ts.isTemplateMiddle(node) || ts.isTemplateTail(node)) && AUTO_SEND_URL.test(node.text)) {
      counts.autoSendUrl++
    } else if (ts.isPropertyAssignment(node) && ts.isIdentifier(node.name) && node.name.text === 'autoSend'
      && ts.isStringLiteralLike(node.initializer)) {
      // `new URLSearchParams({ autoSend: '1' })`; a launch intent's boolean is not an address.
      counts.autoSendUrl++
    }
    ts.forEachChild(node, visit)
  }
  visit(sf)
  return counts
}

describe('launchOrigin call-site ratchet', () => {
  it('every send that reaches POST /api/chat is classified: software text marked, or the person’s', () => {
    const seen: Record<string, { launch: number; person: number }> = {}
    for (const file of walk(SRC)) {
      const source = readFileSync(file, 'utf-8')
      if (!/sendTurn\(|sendChat\(|\bsend\(|api\/chat/.test(source)) continue
      const counts = classify(file, source)
      if (counts.launch + counts.person === 0) continue
      seen['src/' + file.slice(SRC.length + 1).replaceAll('\\', '/')] = counts
    }
    const expected = Object.fromEntries(
      Object.entries(PINNED).map(([f, { reason: _reason, ...c }]) => [f, c]),
    )
    // One deep equal: a new file, a moved site, or a site that stops carrying the
    // mark all surface here with the file name in the diff.
    expect(Object.fromEntries(Object.entries(seen).sort(([a], [b]) => a.localeCompare(b))))
      .toEqual(Object.fromEntries(Object.entries(expected).sort(([a], [b]) => a.localeCompare(b))))
  })

  it('every staged send is listed with why it needs no mark: seen, no picture, or an unmarked launch', () => {
    const sources = new Map<string, string>()
    for (const file of walk(SRC)) sources.set(file, readFileSync(file, 'utf-8'))
    const composeNames = composeSendNames(sources)
    const seen: Record<string, Staged> = {}
    for (const [file, source] of sources) {
      if (!/stagePendingSend|autoSend|mc:compose-send/.test(source) && ![...composeNames].some(n => source.includes(n))) continue
      const counts = stagedSites(file, source, composeNames)
      if (counts.stage + counts.autoSendUrl + counts.composeSend === 0) continue
      seen['src/' + file.slice(SRC.length + 1).replaceAll('\\', '/')] = counts
    }
    const expected = Object.fromEntries(
      Object.entries(STAGED).map(([f, { why: _why, reason: _reason, ...c }]) => [f, c]),
    )
    expect(Object.fromEntries(Object.entries(seen).sort(([a], [b]) => a.localeCompare(b))))
      .toEqual(Object.fromEntries(Object.entries(expected).sort(([a], [b]) => a.localeCompare(b))))
  })
})
