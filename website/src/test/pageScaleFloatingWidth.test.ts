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
 * no layout, so this pins the class list at source level; one entry per box.
 */
const SRC = resolve(dirname(fileURLToPath(import.meta.url)), '..')

const BOXES: Array<{ file: string; marker: string; widths: string[] }> = [
  { file: 'pages/chat/page/ComposerDockView.tsx', marker: 'ref={agentDropdownRef}', widths: ['min-w-[min(260px,calc(100vw-16px))]', 'max-w-[min(340px,calc(100vw-16px))]'] },
  { file: 'components/ChatPanePickerMenus.tsx', marker: 'gap-0.5 animate-slide-up', widths: ['min-w-[min(260px,calc(100vw-16px))]', 'max-w-[min(340px,calc(100vw-16px))]'] },
  { file: 'components/ChatPanePickerMenus.tsx', marker: 'overflow-hidden animate-slide-up', widths: ['min-w-[min(252px,calc(100vw-16px))]', 'max-w-[min(348px,calc(100vw-16px))]'] },
  { file: 'pages/chat/crew-window/crewWindowAgentMode.tsx', marker: 'ref={dd.dropdownRef}', widths: ['min-w-[min(260px,calc(100vw-16px))]', 'max-w-[min(340px,calc(100vw-16px))]'] },
  { file: 'components/chat-input/attach.tsx', marker: 'animate-slide-up z-[60]', widths: ['w-[min(260px,calc(100vw-16px))]'] },
  { file: 'components/OnboardingFlow.tsx', marker: 'z-[120]', widths: ['w-[min(288px,calc(100vw-24px))]'] },
  { file: 'components/WorkspacePicker.tsx', marker: 'ref={dropRef}', widths: ['w-[min(400px,calc(100vw-16px))]'] },
  { file: 'components/HookSkillsDropdown.tsx', marker: 'ref={dropdownRef}', widths: ['w-[min(18rem,calc(100vw-16px))]'] },
  { file: 'pages/chat/McpInfoButton.tsx', marker: 'ref={popoverRef}', widths: ['min-w-[min(240px,calc(100vw-16px))]', 'max-w-[min(300px,calc(100vw-16px))]'] },
  { file: 'pages/overview/PromptsTab.tsx', marker: 'animate-slide-in-left', widths: ['min-w-[min(220px,calc(100vw-16px))]'] },
  { file: 'components/BusySendButton.tsx', marker: 'shadow-xl p-1.5 animate-slide-up z-[60]', widths: ['w-[min(250px,calc(100vw-16px))]'] },
  { file: 'components/chat-input/ComposerMoreMenu.tsx', marker: 'p-1">', widths: ['w-[min(250px,calc(100vw-26px))]'] },
  { file: 'components/MicSourceMenu.tsx', marker: 'p-[5px] rounded-lg', widths: ['min-w-[min(246px,calc(100vw-16px))]', 'max-w-[min(320px,calc(100vw-16px))]'] },
  { file: 'components/chat-input/CuedScrollBox.tsx', marker: '<DropdownMenuContent ref={setEl}', widths: ['min-w-[min(240px,calc(100vw-16px))]'] },
  { file: 'components/TrustDropdown.tsx', marker: 'max-w-[min(450px,calc(100vw-2rem))]', widths: ['min-w-[min(220px,calc(100vw-16px))]'] },
  { file: 'components/RejectDropdown.tsx', marker: '<DropdownMenuContent side="top"', widths: ['min-w-[min(240px,calc(100vw-16px))]'] },
  { file: 'components/chat-input/SoftConfirmCard.tsx', marker: '<DropdownMenuContent side="top"', widths: ['min-w-[min(240px,calc(100vw-16px))]'] },
  { file: 'components/ApprovalModePicker.tsx', marker: 'className="w-[min(320px', widths: ['w-[min(320px,calc(100vw-16px))]'] },
  { file: 'components/chat-input/ContextShelf.tsx', marker: 'w-[min(13rem', widths: ['w-[min(13rem,calc(100vw-16px))]'] },
  { file: 'components/ui/popover.tsx', marker: "'z-[9999] w-[min(18rem", widths: ['w-[min(18rem,calc(100vw-16px))]'] },
  { file: 'components/MarkdownToc.tsx', marker: 'right-2 -translate-y-1/2', widths: ['w-[min(230px,calc(100vw-16px))]'] },
]

/** The source line that holds `marker` (unique in the file), plus the next one,
 *  which carries the class list when the marker is the element's `ref`. */
function boxSource(file: string, marker: string): string {
  const lines = readFileSync(resolve(SRC, file), 'utf8').split('\n')
  const hits = lines.flatMap((l, i) => (l.includes(marker) ? [i] : []))
  expect(hits, `${file}: marker ${marker} must appear exactly once`).toHaveLength(1)
  return lines.slice(hits[0], hits[0] + 2).join('\n')
}

describe('floating boxes fit a 195px layout viewport (Zoom Level 200%)', () => {
  for (const { file, marker, widths } of BOXES) {
    it(`${file} (${marker})`, () => {
      const box = boxSource(file, marker)
      for (const w of widths) expect(box).toContain(w)
      // No bare fixed width above 195px is left on the box.
      expect(box).not.toMatch(/(?:^|[\s"'`])(?:min-)?w-\[(?:(?:19[6-9]|[2-9]\d\d|\d{4,})px|(?:12\.[2-9]\d*|1[3-9](?:\.\d+)?|[2-9]\d(?:\.\d+)?)rem)\]/)
      expect(box).not.toMatch(/(?:^|[\s"'`])(?:min-)?w-(?:49|[5-9]\d|\d{3})(?=[\s"'`])/)
    })
  }

  it('menus and popovers keep 8px from the screen edge by default', () => {
    for (const f of ['components/ui/dropdown-menu.tsx', 'components/ui/context-menu.tsx', 'components/ui/popover.tsx']) {
      const src = readFileSync(resolve(SRC, f), 'utf8')
      expect(src, f).toContain('collisionPadding = 8')
      expect(src, f).toContain('collisionPadding={collisionPadding}')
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
      expect(src).toContain(`maxHeight: Math.max(0, ${rectName}.top - 12)`)
      const list = src.split('\n').find(l => l.includes('role="listbox"') && l.includes('agent_list'))
      expect(list, `${file}: agent list`).toBeDefined()
      expect(list!).toContain('min-h-0 flex-1 overflow-y-auto')
    })
  }

  it('the busy-send menu clamps its left edge to its capped width', () => {
    const src = readFileSync(resolve(SRC, 'components/BusySendButton.tsx'), 'utf8')
    expect(src).toContain('left: Math.max(8, Math.min(menuRect.right - Math.min(250, window.innerWidth - 16), window.innerWidth - Math.min(250, window.innerWidth - 16) - 8))')
  })

  it('the onboarding bubble keeps Skip and Next on one row and scrolls only its text when the screen is short', () => {
    const src = readFileSync(resolve(SRC, 'components/OnboardingFlow.tsx'), 'utf8')
    expect(src).toContain('maxHeight: Math.max(48, window.innerHeight - popTop - POP_MARGIN_PX - (popChrome ?? POP_CHROME_FALLBACK_PX))')
    expect(src).toContain('ml-auto flex flex-wrap justify-end items-center gap-x-4 gap-y-2 @max-[200px]:gap-x-2 @max-[200px]:gap-y-1.5 whitespace-nowrap')
    expect(src).toContain('flex flex-wrap items-center gap-x-3 gap-y-2 mt-[18px]')
  })

  it('the hook skills box clamps its left edge so it stays on screen', () => {
    const src = readFileSync(resolve(SRC, 'components/HookSkillsDropdown.tsx'), 'utf8')
    expect(src).toContain('left: Math.max(8, Math.min(rect.left, window.innerWidth - Math.min(288, window.innerWidth - 16) - 8))')
  })
})
