import { describe, it, expect } from 'vitest'
import { readFileSync } from 'node:fs'
import { resolve, dirname } from 'node:path'
import { fileURLToPath } from 'node:url'

/**
 * Zoom Level on a touch browser (utils/viewportScale.ts) lays the page out on a
 * viewport the screen width divided by the factor: 195 CSS px at 200% on a 390px
 * phone. A floating box with a fixed width or min-width above that runs off the
 * screen edge, and the shell's scroll lock leaves no way to reach the cut part.
 *
 * Each box below opens on a phone and was authored wider than 195px. Each one's
 * width is now `min(<authored>, <screen less a gutter>)`, so it keeps its authored
 * size where it fits and shrinks to the screen where it does not. happy-dom does
 * no layout, so this pins the class list at source level; one entry per box,
 * found by its capped width.
 */
const SRC = resolve(dirname(fileURLToPath(import.meta.url)), '..')

const BOXES: Array<{ file: string; widths: string[] }> = [
  { file: 'pages/chat/page/ComposerDockView.tsx', widths: ['min-w-[min(260px,calc(100vw-16px))]', 'max-w-[min(340px,calc(100vw-16px))]'] },
  { file: 'components/ChatPanePickerMenus.tsx', widths: ['min-w-[min(260px,calc(100vw-16px))]', 'max-w-[min(340px,calc(100vw-16px))]'] },
  { file: 'components/ChatPanePickerMenus.tsx', widths: ['min-w-[min(252px,calc(100vw-16px))]', 'max-w-[min(348px,calc(100vw-16px))]'] },
  { file: 'pages/chat/crew-window/crewWindowAgentMode.tsx', widths: ['min-w-[min(260px,calc(100vw-16px))]', 'max-w-[min(340px,calc(100vw-16px))]'] },
  { file: 'components/chat-input/attach.tsx', widths: ['w-[min(260px,calc(100vw-16px))]'] },
  { file: 'components/OnboardingFlow.tsx', widths: ['w-[min(288px,calc(100vw-24px))]'] },
  { file: 'components/WorkspacePicker.tsx', widths: ['w-[min(400px,calc(100vw-16px))]'] },
  { file: 'components/HookSkillsDropdown.tsx', widths: ['w-[min(18rem,calc(100vw-16px))]'] },
  { file: 'pages/chat/McpInfoButton.tsx', widths: ['min-w-[min(240px,calc(100vw-16px))]', 'max-w-[min(300px,calc(100vw-16px))]'] },
  { file: 'pages/overview/PromptsTab.tsx', widths: ['min-w-[min(220px,calc(100vw-16px))]'] },
  { file: 'components/BusySendButton.tsx', widths: ['w-[min(250px,calc(100vw-16px))]'] },
  { file: 'components/chat-input/ComposerMoreMenu.tsx', widths: ['w-[min(250px,calc(100vw-26px))]'] },
  { file: 'components/MicSourceMenu.tsx', widths: ['min-w-[min(246px,calc(100vw-16px))]', 'max-w-[min(320px,calc(100vw-16px))]'] },
  { file: 'components/chat-input/CuedScrollBox.tsx', widths: ['min-w-[min(240px,calc(100vw-16px))]'] },
  { file: 'components/TrustDropdown.tsx', widths: ['min-w-[min(220px,calc(100vw-16px))]'] },
  { file: 'components/RejectDropdown.tsx', widths: ['min-w-[min(240px,calc(100vw-16px))]'] },
  { file: 'components/chat-input/SoftConfirmCard.tsx', widths: ['min-w-[min(240px,calc(100vw-16px))]'] },
  { file: 'components/ApprovalModePicker.tsx', widths: ['w-[min(320px,calc(100vw-16px))]'] },
  { file: 'components/chat-input/ContextShelf.tsx', widths: ['w-[min(13rem,calc(100vw-16px))]'] },
  { file: 'components/ui/popover.tsx', widths: ['w-[min(18rem,calc(100vw-16px))]'] },
  { file: 'components/MarkdownToc.tsx', widths: ['w-[min(230px,calc(100vw-16px))]'] },
]

/** Every source line that carries the box's first capped width. Found by the
 *  width class itself, not by a neighbouring class, so reordering a box's other
 *  classes cannot break the lookup. Each box keeps its width classes on one
 *  source line, which is what the no-fixed-width check reads. */
function boxLines(file: string, widths: string[]): string[] {
  const lines = readFileSync(resolve(SRC, file), 'utf8').split('\n')
  const hits = lines.filter(l => l.includes(widths[0]))
  expect(hits.length, `${file}: no line carries ${widths[0]}`).toBeGreaterThan(0)
  return hits
}

describe('floating boxes fit a 195px layout viewport (Zoom Level 200%)', () => {
  for (const { file, widths } of BOXES) {
    it(`${file} (${widths[0]})`, () => {
      for (const box of boxLines(file, widths)) {
        for (const w of widths) expect(box).toContain(w)
        // No bare fixed width above 195px is left on the box.
        expect(box).not.toMatch(/(?:^|[\s"'`])(?:min-)?w-\[(?:(?:19[6-9]|[2-9]\d\d|\d{4,})px|(?:12\.[2-9]\d*|1[3-9](?:\.\d+)?|[2-9]\d(?:\.\d+)?)rem)\]/)
        expect(box).not.toMatch(/(?:^|[\s"'`])(?:min-)?w-(?:49|[5-9]\d|\d{3})(?=[\s"'`])/)
      }
    })
  }

  it('menus and popovers keep 8px from the screen edge by default', () => {
    for (const f of ['components/ui/dropdown-menu.tsx', 'components/ui/context-menu.tsx', 'components/ui/popover.tsx']) {
      const src = readFileSync(resolve(SRC, f), 'utf8')
      expect(src, f).toMatch(/collisionPadding\s*=\s*8\b/)
      expect(src, f).toMatch(/collisionPadding=\{collisionPadding\}/)
    }
  })

  // At 200% a 390x844 phone in portrait has 422 CSS px of height; the agent
  // pickers open above their chip, so without a cap their filter row ran above
  // the screen. Each caps its height to the room above the chip, and the list
  // (not the filter) shrinks and scrolls.
  for (const [file, rectName] of [
    ['pages/chat/page/ComposerDockView.tsx', 'agentBtnRect'],
    ['components/ChatPanePickerMenus.tsx', 'agentBtnRect'],
    ['pages/chat/crew-window/crewWindowAgentMode.tsx', 'rect'],
  ] as const) {
    it(`${file}: the agent picker fits the room above its chip`, () => {
      const src = readFileSync(resolve(SRC, file), 'utf8')
      // The height comes from the chip's top, whatever the margin.
      expect(src).toMatch(new RegExp(`maxHeight:[^}\\n]*\\b${rectName}\\.top\\b`))
      const list = src.split('\n').find(l => l.includes('role="listbox"') && l.includes('agent_list'))
      expect(list, `${file}: agent list`).toBeDefined()
      for (const cls of ['min-h-0', 'flex-1', 'overflow-y-auto']) expect(list!.split(/[\s"'`]+/)).toContain(cls)
    })
  }

  // The busy-send menu's and hook skills box's left edges are tested by behaviour
  // (BusySendButton.menuKeyboard.test.tsx, HookSkillsDropdown.narrowScreen.test.tsx),
  // and the tour card's height and button row in OnboardingFlow.test.tsx.
})
