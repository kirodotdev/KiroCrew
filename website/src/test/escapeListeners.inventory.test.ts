/**
 * Every file with a page-wide (document or window) key listener that handles
 * Escape either answers it through the Escape stack (hooks/useEscapeLayer.ts,
 * issue #25202) or is listed here with a reason.
 *
 * Page-wide Escape listeners that each pick their own phase and target collide:
 * which one gets a press depends on capture vs bubble and registration order,
 * and one press can close two surfaces. The stack gives a press one owner. A new
 * page-wide Escape listener fails here until it registers a layer or is listed.
 *
 * shortcut: a file counts when it has a document/window keydown or keyup
 * listener and mentions Escape anywhere, so a listener added through another
 * target variable is missed, and a file whose Escape lives only in JSX is
 * counted; upgrade to a per-listener scan if that proves too loose.
 */
import { describe, it, expect } from 'vitest'
import { readFileSync, readdirSync } from 'node:fs'
import { join } from 'node:path'

const SRC = join(__dirname, '..')

const GLOBAL_KEY_LISTENER = /\b(?:document|window)\.addEventListener\(\s*['"]key(?:down|up)['"]/
const ON_STACK = /\buseEscapeLayer(?:AfterHandlers)?\b/

/** Page-wide Escape listeners that stay off the stack on purpose. */
const OFF_STACK: Record<string, string> = {
  'hooks/useDialogFocusTrap.ts':
    'dialogs answer Escape on window capture, ahead of the stack, on purpose (#25202 decision: dialogs stay)',
  'components/Modal.tsx':
    'window bubble and skips a defaultPrevented Escape, so a layer that takes the press keeps the modal open',
  'hooks/useKeyboardShortcuts.ts':
    'the speech read-back stop must hear every Escape and never consumes it; it marks the press instead',
  'components/notifications/NotificationBanner.tsx':
    'acts only on an unclaimed press: window bubble, skips a defaultPrevented Escape',
  'pages/ChatSidebar.tsx':
    'its page-wide keydown listener only ends the folder-order hold; it never acts on Escape',
  'pages/chat-sidebar/rename.ts':
    'its page-wide keydown listener only records that the last input was a key; it never acts on Escape',
  'hooks/useCommandPalette.ts':
    'its page-wide keydown listener only opens the palette on its shortcut; it never acts on Escape',
  'hooks/useMenuKeyboard.ts':
    'its page-wide keydown listener only walks and contains menu rows; it never acts on Escape',
  'lib/quietFocusReturn.ts':
    'its page-wide keydown listener only records that the last input was a key; it never acts on Escape',
  'api/qrScan.ts':
    'the camera viewfinder covers the page and claims every key on window capture while open, installed at import ahead of the stack, so nothing under it hears a key',
  'components/FrameLinkChip.tsx':
    'its page-wide listener dismisses the chip on any key outside it and never consumes the press; its own Escape is the chip\'s onKeyDown',
  'components/CommandPalette.tsx':
    'its page-wide keydown listener handles Tab, Backspace and Alt+Enter only; the palette closes on Escape through useListKeyboardNav',
  'hooks/useGlobalHotkey.ts':
    'a shortcut recorder: while recording it must see every key, Escape included, on window capture ahead of the stack, and stops it there, so the press reaches no layer',
  'hooks/usePanelToggleShortcuts.ts':
    'a shortcut recorder: while recording it must see every key, Escape included, on window capture ahead of the stack, and stops it there, so the press reaches no layer',
  'hooks/useQuickSearchShortcut.ts':
    'a shortcut recorder: while recording it must see every key, Escape included, on window capture ahead of the stack, and stops it there, so the press reaches no layer',
  'components/chat-input/keyboard.ts':
    'its page-wide keydown listener only focuses the composer on `/`; its Escape is the prompt box\'s own onKeyDown, handed to the composer\'s gate, whose stack layer lives in ChatInput',
  'components/chat-input/typingLockKeys.ts':
    'its page-wide keydown listener only steers a running turn on the send key; its Escape is the locked prompt box\'s own onKeyDown, handed to the composer\'s gate, whose stack layer lives in ChatInput',
}

/** Listeners that predate the stack. They move onto it when they collide
 *  (#25202); this list may only shrink. */
const PREDATES_STACK = [
  'apps/crew-companion/BreathingOverlay.tsx',
  'apps/crew-companion/ContextMenu.tsx',
  'apps/crew-companion/GalleryPanel.tsx',
  'apps/crew-companion/panel.tsx',
  'apps/dev-fleet/DevFleetPageMenus.tsx',
  'apps/issue-radar/components/PrList.tsx',
  'apps/mochi/src/renderer/ContextMenu.tsx',
  'apps/mochi/src/renderer/PackEditor.tsx',
  'apps/mochi/src/renderer/WatchlistPanel.tsx',
  'components/AgentSelector.tsx',
  'components/AgentSkillsEditor.tsx',
  'components/CommentThreadPopover.tsx',
  'components/ImageCommentLayer.tsx',
  'components/InlineStyledConfirm.tsx',
  'components/InstantTip.tsx',
  'components/MarkdownPanel.tsx',
  'components/SelectionToolbar.tsx',
  'linkPreview/LinkPreviewLayer.tsx',
]

function escapeListeners(): { file: string; onStack: boolean }[] {
  return readdirSync(SRC, { recursive: true, encoding: 'utf8' })
    .map(p => p.split('\\').join('/'))
    .filter(p => /\.tsx?$/.test(p) && !/\.(test|stories)\./.test(p))
    .filter(p => !p.startsWith('test/') && !p.includes('__tests__'))
    .map(file => ({ file, src: readFileSync(join(SRC, file), 'utf8') }))
    .filter(({ src }) => GLOBAL_KEY_LISTENER.test(src) && src.includes('Escape'))
    .map(({ file, src }) => ({ file, onStack: ON_STACK.test(src) }))
}

describe('page-wide Escape listeners go through the Escape stack', () => {
  const found = escapeListeners()
  const listed = new Set([...Object.keys(OFF_STACK), ...PREDATES_STACK])

  it('finds the listeners it is meant to check', () => {
    // useListKeyboardNav keeps a document listener for its arrow keys and
    // answers Escape through the stack; the other two stay off it.
    const live = new Map(found.map(f => [f.file, f.onStack]))
    expect(live.get('hooks/useListKeyboardNav.ts')).toBe(true)
    expect(live.get('hooks/useDialogFocusTrap.ts')).toBe(false)
    expect(live.get('components/Modal.tsx')).toBe(false)
  })

  it('puts every unlisted page-wide Escape listener on the stack', () => {
    const off = found.filter(f => !f.onStack && !listed.has(f.file)).map(f => f.file)
    expect(off, 'answer Escape through useEscapeLayer, or list the file in OFF_STACK with a reason').toEqual([])
  })

  it('lists only files that are still off the stack', () => {
    const live = new Map(found.map(f => [f.file, f.onStack]))
    for (const file of listed) {
      expect(live.has(file), `${file} no longer has a page-wide Escape listener; drop it`).toBe(true)
      expect(live.get(file), `${file} is on the stack now; drop it`).toBe(false)
    }
  })
})
