/**
 * MarkdownRenderer's core suite: list indentation, the streaming caret, currency
 * dollars versus math, XSS sanitization, task lists, the path-chip pre-filter and
 * chips, and Lightbox keyboard navigation. The mcwidget and <tool_use> strips and
 * softBreaks are pinned in MarkdownRenderer.textPasses.test.tsx, and the
 * LaTeX-native delimiters in MarkdownRenderer.latexDelimiters.test.tsx.
 */
import { beforeAll, describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, fireEvent, act, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import MarkdownRenderer, { Lightbox, dispatchLightbox, isPathCandidate, splitLineRef } from '../components/MarkdownRenderer'
import { loadKatex } from '../components/markdown/lazyKatex'
import { __resetPathKindCache } from '../hooks/usePathKind'
import { kindsRequestCount, kindsRequestPaths, kindsResponse, probedPaths, stubPathKinds } from './pathKindStub'
import { api } from '../api/client'
import { setHostElectronReader } from '../lib/hostRelay'
import { i18nT } from '../i18n/t'
import { resolveSourcePos } from '../components/markdownPanelSourcePos'

// KaTeX loads on demand (lazyKatex.ts); these assertions expect it rendered.
beforeAll(() => loadKatex())

// The chip's reveal hint is gated on the shared reveal gate (branding.directLocal
// AND branding.desktopLauncher): where no reveal can land, shift+click copies the
// path, so revealHintFor only promises Finder/Explorer/file-manager on a
// direct-local gateway that has a launcher. The platform-aware hint assertions
// below therefore mount against such a session; the copy wording is pinned in
// MarkdownRenderer.contextmenu.test.tsx.
vi.mock('../hooks/useBranding', () => ({
  useBranding: () => ({ botName: 'Test', avatar: '', directLocal: true, desktopLauncher: true }),
}))

type LightboxDetail = { images: { src: string; alt: string }[]; index: number }

describe('MarkdownRenderer list indentation', () => {
  it('indents unordered items at their own inline start', () => {
    const { container } = render(<MarkdownRenderer content={'- a\n- b'} />)
    const ul = container.querySelector('ul')
    expect(ul).not.toBeNull()
    expect(ul!.className).toContain('ps-0')
    expect(ul!.querySelector('li')!.className).toContain('ms-8')
    expect(ul!.className).toContain('marker:text-muted')
  })

  it('indents ordered items at their own inline start', () => {
    const { container } = render(<MarkdownRenderer content={'1. a\n2. b'} />)
    const ol = container.querySelector('ol')
    expect(ol).not.toBeNull()
    expect(ol!.className).toContain('ps-0')
    expect(ol!.querySelector('li')!.className).toContain('ms-8')
    expect(ol!.className).toContain('marker:text-muted')
  })
})

describe('MarkdownRenderer streaming caret', () => {
  it('appends an inline streaming caret after the trailing text while streaming', () => {
    const { container } = render(<MarkdownRenderer content={'Hello world'} streaming glow />)
    const caret = container.querySelector('.streaming-caret')
    expect(caret).not.toBeNull()
    // Inline placement: the caret lives inside the paragraph (same line as the
    // last word), not as a bare block-level sibling of the root container.
    expect(caret!.closest('p')).not.toBeNull()
  })

  it('does not render a caret when not streaming', () => {
    const { container } = render(<MarkdownRenderer content={'Hello world'} />)
    expect(container.querySelector('.streaming-caret')).toBeNull()
  })

  it('places the caret AFTER a trailing inline code span (not before it)', () => {
    const { container } = render(<MarkdownRenderer content={'Hello `world`'} streaming glow />)
    const code = container.querySelector('code')
    const caret = container.querySelector('.streaming-caret')
    expect(code).not.toBeNull()
    expect(caret).not.toBeNull()
    // The caret must follow the <code> element in document order.
    expect(!!(code!.compareDocumentPosition(caret!) & Node.DOCUMENT_POSITION_FOLLOWING)).toBe(true)
  })
})

describe('MarkdownRenderer dollar-sign handling (currency vs math)', () => {
  it('treats single-$ currency as plain text, not inline math', () => {
    // Regression for: chat messages like `$9.99` accidentally parsed as
    // inline math spanning multiple $ signs, crashing KaTeX + React commit.
    const { container } = render(
      <MarkdownRenderer content={'Product A = $9.99 and Product B = $19.95'} />
    )
    // No KaTeX math span should be produced
    expect(container.querySelector('.katex')).toBeNull()
    // The raw dollar amounts should still appear as text
    expect(container.textContent).toContain('$9.99')
    expect(container.textContent).toContain('$19.95')
  })

  it('does not treat currency + em-dash + en-dash as math (prior crash trigger)', () => {
    // En-dash (U+2013) inside a would-be math block triggered KaTeX strict
    // warning -> bad HTML -> React commit crash ("String contains an invalid
    // character"). With singleDollarTextMath=false, this should render cleanly.
    const content = 'Total — see line items 1 – 3: $10.00 plus $5.00 tax'
    const { container } = render(<MarkdownRenderer content={content} />)
    expect(container.querySelector('.katex')).toBeNull()
    expect(container.textContent).toContain('$10.00')
    expect(container.textContent).toContain('$5.00')
  })

  it('still renders $$...$$ display math via KaTeX', () => {
    // Regression guard: disabling singleDollarTextMath must NOT break real math.
    const { container } = render(<MarkdownRenderer content={'$$a^2 + b^2 = c^2$$'} />)
    // Display math produces a .katex-display wrapper or at least a .katex span
    const katex = container.querySelector('.katex, .katex-display')
    expect(katex).not.toBeNull()
  })
})

describe('MarkdownRenderer XSS sanitization', () => {
  it('strips iframe elements from markdown', () => {
    const { container } = render(
      <MarkdownRenderer content={'<iframe srcdoc="<script>alert(1)</script>"></iframe>'} />
    )
    expect(container.querySelector('iframe')).toBeNull()
  })

  it('strips script elements from markdown', () => {
    const { container } = render(
      <MarkdownRenderer content={'<script>fetch("/api/config")</script>'} />
    )
    expect(container.querySelector('script')).toBeNull()
  })

  it('strips event handler attributes', () => {
    const { container } = render(
      <MarkdownRenderer content={'<img src="/api/file-raw?path=x" onerror="alert(1)">'} />
    )
    const img = container.querySelector('img')
    expect(img?.getAttribute('onerror')).toBeNull()
  })

  it('strips javascript: hrefs', () => {
    const { container } = render(
      <MarkdownRenderer content={'<a href="javascript:alert(1)">click</a>'} />
    )
    const a = container.querySelector('a')
    // href is deleted entirely — either element has no href or doesn't render as <a>
    if (a) {
      expect(a.getAttribute('href')).toBeNull()
    }
    // Verify no javascript: anywhere in the output
    expect(container.innerHTML).not.toContain('javascript:')
  })

  // Issue #9925: urlTransform rejects a destination by returning '' (react-
  // markdown's defaultUrlTransform sentinel). '' is not nullish, so the plain-
  // anchor branch rendered `<a href="">` — an ordinary-looking link whose
  // address the browser resolves against the CURRENT PAGE, so "copy link
  // address" yielded the dashboard's own session URL. A rejected destination
  // must not be an anchor at all.
  describe('rejected link destinations (#9925)', () => {
    it('renders a non-allowlisted custom scheme as inert text, not an empty anchor', () => {
      const { container } = render(
        <MarkdownRenderer content={'[obsidian://open?vault=Notes](obsidian://open?vault=Notes)'} />
      )
      // The label survives as visible text…
      expect(container.textContent).toContain('obsidian://open?vault=Notes')
      // …but there is no anchor, and specifically nothing carrying href="".
      expect(container.querySelector('a')).toBeNull()
      expect(container.querySelector('[href=""]')).toBeNull()
    })

    it('renders an empty markdown destination as inert text', () => {
      const { container } = render(<MarkdownRenderer content={'[label]()'} />)
      expect(container.textContent).toContain('label')
      expect(container.querySelector('a')).toBeNull()
      expect(container.querySelector('[href=""]')).toBeNull()
    })

    // The ABSENT case is a distinct input value from the '' sentinel reaching
    // the same `!href` predicate: raw-HTML `<a>bare</a>` is sanitizer-allowed
    // and arrives with href === undefined. Pinned so a future narrowing of the
    // guard to the sentinel alone (href === '') cannot silently restore a
    // styled non-navigating anchor for the absent case.
    it('renders a raw-HTML anchor with no href attribute as inert text', () => {
      const { container } = render(<MarkdownRenderer content={'<a>bare</a>'} />)
      expect(container.textContent).toContain('bare')
      expect(container.querySelector('a')).toBeNull()
    })

    it('keeps inline markdown inside the inert label', () => {
      const { container } = render(<MarkdownRenderer content={'[a `code` label](obsidian://x)'} />)
      const code = container.querySelector('code')
      expect(code).not.toBeNull()
      expect(code!.textContent).toBe('code')
      expect(container.querySelector('a')).toBeNull()
      // With no anchor, InsideLinkCtx is deliberately not provided: the label
      // is ordinary prose, so its code span re-enters the normal inline-code
      // ladder and regains the click-to-copy affordance an in-link span is
      // denied (contrast MarkdownRenderer.inlineCodeInLink.test.tsx).
      expect(code).toHaveAttribute('role', 'button')
    })

    // A refused destination carries a visible, accessible cue: the muted
    // dotted underline, a generic hover title, and the same reason appended
    // to the label's accessible text. The reason never names the destination.
    it('marks a refused destination with a muted cue and an accessible reason', () => {
      const { container } = render(<MarkdownRenderer content={'open [my note](obsidian://vault/note)'} />)
      const cue = container.querySelector('[data-refused-link]')
      expect(cue).not.toBeNull()
      expect(cue!.className).toContain('decoration-dotted')
      expect(cue!.className).toContain('text-muted')
      const reason = i18nT('components.markdownRenderer.refused_link_destination')
      expect(cue).toHaveAttribute('title', reason)
      expect(cue).toHaveAttribute('data-refused-reason', ` (${reason})`)
      expect(cue!.className).toContain('after:content-[attr(data-refused-reason)]')
      expect(cue!.className).toContain('after:sr-only')
      // The reason is generated content, not a text node: the label's text
      // (what copy and sourcePos alignment read) is the label alone.
      expect(cue!.textContent).toBe('my note')
      expect(container.innerHTML).not.toContain('obsidian:')
    })

    // A raw in-page anchor is a target, not a link: it keeps the plain span
    // with no cue, and an empty one gains no hidden reason.
    it('leaves named, id-only and empty anchors as plain prose without the cue', () => {
      for (const md of ['<a name="install">Install</a>', '<a id="top">Top</a>', 'x <a name="top"></a> y', 'x <a></a> y']) {
        const { container, unmount } = render(<MarkdownRenderer content={md} />)
        expect(container.querySelector('a')).toBeNull()
        expect(container.querySelector('[data-refused-link]')).toBeNull()
        expect(container.querySelector('[title]')).toBeNull()
        unmount()
      }
    })

    // Inline commenting maps a selection to source by walking text nodes
    // against the source span; a refused link earlier in the paragraph must
    // not shift a later selection off its source column.
    it('keeps sourcePos resolution exact for a selection after a refused link', () => {
      const content = 'target\n\nSee [note](obsidian://vault/note) target.'
      const { container } = render(<MarkdownRenderer content={content} sourcePos />)
      const p = Array.from(container.querySelectorAll('p')).find((el) => el.textContent?.includes('See'))!
      const walker = document.createTreeWalker(p, NodeFilter.SHOW_TEXT)
      let last: Text | null = null
      let n: Node | null
      while ((n = walker.nextNode())) last = n as Text
      const at = last!.data.indexOf('target')
      const range = document.createRange()
      range.setStart(last!, at)
      range.setEnd(last!, at + 'target'.length)
      expect(resolveSourcePos(range, container, content)).toEqual({ line: 3, column: 35 })
    })

    // Every input reaching the inert-label branch wears the cue: the ''
    // sentinel (empty destination), a destination the sanitizer deleted
    // (javascript:, data:), and a raw-HTML anchor that never had an href,
    // which arrives in the same absent shape.
    it('marks javascript:, data:, empty and href-less anchors with the same cue', () => {
      for (const md of ['[click me](javascript:alert(1))', '[d](data:text/html,x)', '[label]()', '<a>bare</a>']) {
        const { container, unmount } = render(<MarkdownRenderer content={md} />)
        expect(container.querySelector('[data-refused-link]')).not.toBeNull()
        unmount()
      }
    })

    // Control: the guard must be scoped to the rejection sentinel — a plain
    // https:// destination passes defaultUrlTransform unchanged and must keep
    // rendering a real anchor with its exact href.
    it('control: an https:// link still renders a real anchor with its exact href', () => {
      const { container } = render(
        <MarkdownRenderer content={'[docs](https://example.com/docs?q=1)'} />
      )
      const a = container.querySelector('a')
      expect(a).not.toBeNull()
      expect(a!.getAttribute('href')).toBe('https://example.com/docs?q=1')
    })

    // Control: an allowlisted editor scheme is rescued by urlTransform, so it
    // must also keep its anchor.
    it('control: a vscode:// link keeps its anchor and href', () => {
      const url = 'vscode://file/home/user/project'
      const { container } = render(<MarkdownRenderer content={`[open](${url})`} />)
      const a = container.querySelector('a')
      expect(a).not.toBeNull()
      expect(a!.getAttribute('href')).toBe(url)
    })
  })

  describe('editor link clicks', () => {
    const url = 'vscode://vscode-remote/ssh-remote+dev-box/home/me/a.ts:10'
    let openSpy: ReturnType<typeof vi.spyOn>
    const asPane = (desktop: boolean) => {
      vi.stubGlobal('top', {})
      setHostElectronReader(() => desktop)
    }

    beforeEach(() => {
      openSpy = vi.spyOn(window, 'open').mockReturnValue(null)
    })
    afterEach(() => {
      openSpy.mockRestore()
      vi.unstubAllGlobals()
      setHostElectronReader(null)
    })

    it('navigates in place on a top-level page', () => {
      const { container } = render(<MarkdownRenderer content={`[open](${url})`} />)
      const a = container.querySelector('a')!
      expect(fireEvent.click(a)).toBe(true)
      expect(openSpy).not.toHaveBeenCalled()
      expect(a.getAttribute('target')).toBeNull()
    })

    it('navigates in place in a pane a browser hub frames', () => {
      asPane(false)
      const { container } = render(<MarkdownRenderer content={`[open](${url})`} />)
      expect(fireEvent.click(container.querySelector('a')!)).toBe(true)
      expect(openSpy).not.toHaveBeenCalled()
    })

    it('opens through window.open in a desktop-app pane, where in-place navigation is blocked', () => {
      asPane(true)
      const { container } = render(<MarkdownRenderer content={`[open](${url})`} />)
      expect(fireEvent.click(container.querySelector('a')!)).toBe(false)
      expect(openSpy).toHaveBeenCalledWith(url, '_blank', 'noopener,noreferrer')
    })

    it('leaves a modified click to the browser in a desktop-app pane', () => {
      asPane(true)
      const { container } = render(<MarkdownRenderer content={`[open](${url})`} />)
      fireEvent.click(container.querySelector('a')!, { metaKey: true })
      expect(openSpy).not.toHaveBeenCalled()
    })
  })

  it('preserves safe HTML elements like details/summary', () => {
    const { container } = render(
      <MarkdownRenderer content={'<details><summary>Info</summary>Content</details>'} />
    )
    expect(container.querySelector('details')).not.toBeNull()
    expect(container.querySelector('summary')).not.toBeNull()
  })

  it('preserves safe elements like kbd and mark', () => {
    const { container } = render(
      <MarkdownRenderer content={'Press <kbd>Ctrl+C</kbd> to copy'} />
    )
    expect(container.querySelector('kbd')).not.toBeNull()
  })

  it('strips javascript: with embedded control characters (bypass variant)', () => {
    const { container } = render(
      <MarkdownRenderer content={'<a href="java\tscript:alert(1)">click</a>'} />
    )
    expect(container.innerHTML).not.toContain('javascript:')
  })

  it('strips data: URI XSS payloads in href', () => {
    const { container } = render(
      <MarkdownRenderer content={'<a href="data:text/html,<script>alert(1)</script>">click</a>'} />
    )
    expect(container.innerHTML).not.toContain('data:text/html')
  })
})

describe('MarkdownRenderer GFM task-list checkboxes', () => {
  it('renders - [ ] and - [x] as checkbox inputs', () => {
    const { container } = render(
      <MarkdownRenderer content={'- [ ] unchecked\n- [x] checked'} />
    )
    const checkboxes = container.querySelectorAll('input[type="checkbox"]')
    expect(checkboxes).toHaveLength(2)
    expect((checkboxes[0] as HTMLInputElement).checked).toBe(false)
    expect((checkboxes[1] as HTMLInputElement).checked).toBe(true)
    expect((checkboxes[0] as HTMLInputElement).disabled).toBe(true)
  })

  it('still strips non-checkbox input elements (XSS safety)', () => {
    const { container } = render(
      <MarkdownRenderer content={'<input type="text" value="xss">'} />
    )
    expect(container.querySelector('input[type="text"]')).toBeNull()
  })

  it('renders task-list ul without bullet disc', () => {
    const { container } = render(
      <MarkdownRenderer content={'- [ ] foo\n- [x] bar'} />
    )
    const ul = container.querySelector('ul')
    expect(ul!.className).toContain('list-none')
    expect(ul!.className).not.toContain('list-disc')
  })
})

/**
 * Stage 1 of path-chip detection: the syntactic pre-filter.
 *
 * Pure and fetch-free. Its job is NOT to decide whether something is a path —
 * that needs a stat — but to reject strings that cannot be one, so the probe is
 * never spent on a git ref or a MIME type.
 */
describe('isPathCandidate — path chip pre-filter', () => {
  it('accepts rooted, home-relative and explicitly relative paths', () => {
    expect(isPathCandidate('/Users/me/project/KiroCrew')).toBe(true)
    expect(isPathCandidate('/home/user/reports/2026-05-17T05:46.md')).toBe(true)
    expect(isPathCandidate('~/.kiro/crew/workspace')).toBe(true)
    expect(isPathCandidate('./src/index.ts')).toBe(true)
    expect(isPathCandidate('../sibling/file.json')).toBe(true)
  })

  it('accepts a directory named with a trailing separator (issue #9409)', () => {
    // PATH_SHAPE_RE requires the string to END in a name character, so a
    // trailing `/` fails the shape and the directory chip renders dead -- even
    // though the same directory without the slash classifies. A single trailing
    // separator is dropped before the shape test so both forms behave alike.
    expect(isPathCandidate('/home/you/other/notes/')).toBe(true)
    expect(isPathCandidate('/home/you/other/notes')).toBe(true) // control: already worked
    expect(isPathCandidate('~/\u6587\u6863/\u8bf4\u660e/')).toBe(true) // Unicode terminal segment, trailing slash
    expect(isPathCandidate('./src/')).toBe(true)
    expect(isPathCandidate('C:\\Users\\me\\')).toBe(true) // drive-rooted, trailing backslash
    expect(isPathCandidate('C:/Users/me/')).toBe(true) // drive-rooted, trailing forward slash
  })

  it('rejects a command line that carries a path argument or a flag', () => {
    // A space then a second root or a flag means several shell words, not one
    // path; the probe could never confirm the whole span.
    expect(isPathCandidate('sudo xcode-select -s /Applications/Xcode.app')).toBe(false)
    expect(isPathCandidate('open ~/Downloads/report.pdf')).toBe(false)
    expect(isPathCandidate('python ./scripts/run.py')).toBe(false)
    expect(isPathCandidate('cp a.txt ../backup/a.txt')).toBe(false)
    expect(isPathCandidate('type C:\\Users\\me\\notes.md')).toBe(false)
    expect(isPathCandidate('tail --follow logs/app.log')).toBe(false)
  })

  it('still accepts paths whose names contain spaces and dashes', () => {
    expect(isPathCandidate('/Users/me/Library/Application Support/x.json')).toBe(true)
    expect(isPathCandidate('docs/Report - final.md')).toBe(true)
    expect(isPathCandidate('My Docs/notes.md')).toBe(true)
    expect(isPathCandidate('C:\\Program Files (x86)\\app.txt')).toBe(true)
    // A dash glued to more of the name is not a flag: the word after it runs
    // into a dot or a separator instead of ending at a space.
    expect(isPathCandidate('docs/Report -final.md')).toBe(true)
    expect(isPathCandidate('~/Music/Artist -Live.mp3')).toBe(true)
    expect(isPathCandidate('Backup -old/x.md')).toBe(true)
  })

  it('refuses a name with a space right before a separator, by design', () => {
    // A space then a root reads the same as a command and its path argument
    // (`cat /draft.md`); losing the rare real name is the accepted cost.
    expect(isPathCandidate('notes /draft.md')).toBe(false)
  })

  it('a trailing separator does not rescue a non-path -- no widening (issue #9409)', () => {
    // The strip re-tests the same rules, so a trailing slash classifies only a
    // string whose slash-less form is already a candidate. These stay rejected
    // because their slash-less forms are rejected.
    expect(isPathCandidate('owner/repo/')).toBe(false)
    expect(isPathCandidate('refs/heads/fix/')).toBe(false)
    expect(isPathCandidate('text/plain/')).toBe(false)
    expect(isPathCandidate('2026/08/02/')).toBe(false)
    expect(isPathCandidate('and/or/')).toBe(false)
    // UNC is refused on the ORIGINAL string, so the strip cannot launder a
    // host-naming shape into a probe.
    expect(isPathCandidate('//host/share/')).toBe(false)
    expect(isPathCandidate('\\\\host\\share\\')).toBe(false)
  })

  it('accepts a bare relative path when the last segment has an extension', () => {
    expect(isPathCandidate('src/main.py')).toBe(true)
    expect(isPathCandidate('website/src/components/MarkdownRenderer.tsx')).toBe(true)
  })

  it('accepts Unicode segments in rooted, home-relative and explicitly relative paths', () => {
    // Filenames are not ASCII-only. Each shape class from the ASCII cases
    // above must also classify when its segments carry CJK, accented or
    // Cyrillic letters (issue #6483: \w rejected these before the stat probe).
    expect(isPathCandidate('/a/b/产品文档-v1.0.md')).toBe(true) // CJK, rooted
    expect(isPathCandidate('/home/user/notes/café-menü')).toBe(true) // accented, rooted, no extension
    expect(isPathCandidate('~/документы/отчёт.txt')).toBe(true) // Cyrillic, home-relative
    expect(isPathCandidate('~/文档/说明')).toBe(true) // CJK terminal segment, no extension
    expect(isPathCandidate('./docs/仕様書.md')).toBe(true) // CJK, explicitly relative
    expect(isPathCandidate('../архив/старый-отчёт')).toBe(true) // Cyrillic, parent-relative
  })

  it('accepts combining marks — NFD-decomposed and mark-requiring scripts', () => {
    // macOS returns NFD-decomposed filenames (é as e + U+0301), and Indic
    // scripts need combining marks even under NFC — both are \p{M}, not
    // \p{L}. Written as escapes so the source encoding cannot renormalize.
    expect(isPathCandidate('/home/user/notes/cafe\u0301-menu\u0308')).toBe(true)
    expect(isPathCandidate('~/दस्तावेज़/रिपोर्ट.md')).toBe(true) // Devanagari (virama/matra/nukta)
  })
  it('accepts emoji segments — pictographs, flags and ZWJ sequences', () => {
    // Emoji are filename-legal but are neither \p{L}, \p{M} nor \p{N}.
    // Escapes keep the exact code points visible in review.
    expect(isPathCandidate('notes/\u{1F389} plan.md')).toBe(true) // pictograph, relative + ext
    expect(isPathCandidate('~/trips/\u{1F1EF}\u{1F1F5} Japan')).toBe(true) // flag = two regional indicators
    expect(isPathCandidate('/home/me/\u{1F469}\u200D\u{1F4BB} work/todo.txt')).toBe(true) // ZWJ sequence
    expect(isPathCandidate('/home/me/party \u{1F389}')).toBe(true) // emoji as the LAST character
    expect(isPathCandidate('C:\\Users\\me\\\u{1F389}\\plan.md')).toBe(true) // drive-rooted shape
    // No root and no extension is still prose, emoji or not.
    expect(isPathCandidate('\u{1F389}/\u{1F38A}')).toBe(false)
    expect(isPathCandidate('party')).toBe(false)
    expect(isPathCandidate('\u{1F389}')).toBe(false)
  })


  it('accepts a bare relative path whose Unicode basename has an ASCII extension', () => {
    // The extension positive-signal must not require the whole basename to be
    // ASCII — only the trailing `.ext` is the signal.
    expect(isPathCandidate('src/产品文档-v1.0.md')).toBe(true)
    expect(isPathCandidate('docs/résumé.pdf')).toBe(true)
  })

  it('still rejects slash-separated Unicode prose with no positive path signal', () => {
    // Same rule as ASCII `and/or`: a bare two-segment identifier without a
    // root, explicit-relative prefix, or extension is not a candidate.
    expect(isPathCandidate('要么这样/要么那样')).toBe(false)
    expect(isPathCandidate('и/или')).toBe(false)
    expect(isPathCandidate('entweder/oder')).toBe(false)
    // Shape-level pin: an ASCII colon before the last segment is rejected by
    // PATH_SHAPE_RE itself — not by the extension gate.
    expect(isPathCandidate('/文档:说明/文件.md')).toBe(false)
  })

  it('accepts non-ASCII punctuation and symbols inside segments (issue #16890)', () => {
    // Legal filename characters on both platforms and no shell operator, so
    // they must not fail the shape before the stat probe can answer.
    expect(isPathCandidate('/Users/x/mv05_迈克尔·贝英雄环绕/clip.mp4')).toBe(true) // U+00B7
    expect(isPathCandidate('/文档：说明/文件.md')).toBe(true) // fullwidth colon U+FF1A
    expect(isPathCandidate('~/demo/a、b，c＋d【e】—f/clip.mp4')).toBe(true)
    expect(isPathCandidate('C:\\Users\\me\\迈克尔·贝\\《三体》.txt')).toBe(true) // drive-rooted shape
    expect(isPathCandidate('C:\\a&b\\x.txt')).toBe(false) // ASCII exclusions still hold there
    // A closing bracket of any script may end a path; other punctuation may not.
    expect(isPathCandidate('/Users/x/资料（2023）')).toBe(true)
    expect(isPathCandidate('/Users/x/clip.mp4。')).toBe(false)
    // No root and no extension is still prose, punctuated or not.
    expect(isPathCandidate('要么这样·要么/那样')).toBe(false)
  })

  it('rejects git refs — the regression that made this gate necessary', () => {
    // These rendered as clickable "files" and could only ever 404.
    expect(isPathCandidate('refs/heads/fix/investigation-record-403')).toBe(false)
    expect(isPathCandidate('origin/main')).toBe(false)
    expect(isPathCandidate('HEAD')).toBe(false)
  })

  it('rejects other slash-separated identifiers that are not paths', () => {
    expect(isPathCandidate('owner/repo')).toBe(false)
    expect(isPathCandidate('kirodotdev/KiroCrew')).toBe(false)
    expect(isPathCandidate('text/plain')).toBe(false)
    expect(isPathCandidate('@scope/pkg')).toBe(false)
    expect(isPathCandidate('2026/08/02')).toBe(false)
    expect(isPathCandidate('and/or')).toBe(false)
  })

  it('rejects URLs and strings with no separator at all', () => {
    expect(isPathCandidate('https://example.com/path/file.txt')).toBe(false)
    expect(isPathCandidate('4a72aec5f04d3f44ba8042931226db051242d48a')).toBe(false)
    expect(isPathCandidate('someIdentifier')).toBe(false)
  })

  it('accepts drive-rooted Windows paths, either separator', () => {
    // A Windows gateway names its files with `\` and roots them on a drive
    // letter, so the POSIX-only shape rejected every absolute Windows path
    // before the stat probe. The chip then degraded to the click-to-copy
    // fallback, which is what a Windows user reported as "clicking only copies
    // the address instead of opening the sidebar".
    expect(isPathCandidate('C:\\Users\\me\\Documents\\notes.md')).toBe(true)
    expect(isPathCandidate('C:/Users/me/Documents/notes.md')).toBe(true)
    expect(isPathCandidate('c:\\temp\\a.txt')).toBe(true) // lowercase drive letter
    expect(isPathCandidate('D:\\repo\\file.ts')).toBe(true)
  })

  it('accepts a drive-rooted Windows path with no extension — rootedness is the signal', () => {
    // Exactly the POSIX rule: `/Users` needs no extension because it is rooted,
    // so `C:\Windows` must not need one either. A bare drive root is a real
    // directory and the file manager can reveal it.
    expect(isPathCandidate('C:\\Windows')).toBe(true)
    expect(isPathCandidate('C:\\')).toBe(true)
  })

  it('REFUSES UNC in either spelling — a stat on one is an outbound SMB credential probe', () => {
    // Security boundary, not a gap. This pre-filter classifies markdown that may
    // be attacker-authored, and a UNC path names a HOST: admitting one would let
    // that text make the gateway stat `\\\\attacker.example\\share\\x`, which on
    // Windows opens an SMB connection offering the host's NTLM credentials. The
    // same line `WINDOWS_ABS_PATH_RE` (utils/urlTransform.ts) holds for image
    // `src` values. Refused ahead of every other test, because the extension
    // rule below would otherwise readmit it — `report.txt` has one.
    expect(isPathCandidate('\\\\server\\share\\report.txt')).toBe(false)
    expect(isPathCandidate('\\\\server\\share')).toBe(false)
    expect(isPathCandidate('\\\\attacker.example\\share\\x.txt')).toBe(false)
    // The Win32 extended-length prefix is the same leading shape, so it is
    // refused too rather than being special-cased into the drive rule.
    expect(isPathCandidate('\\\\?\\C:\\Users\\me\\notes.md')).toBe(false)
    // The forward-slash spelling resolves to the SAME share on Windows, so it is
    // refused too. `MdAnchor` already holds this line for a decoded `//` link
    // destination; leaving it open here would be the same vector under a
    // different coat of paint.
    expect(isPathCandidate('//server/share/report.txt')).toBe(false)
    // MIXED pairs, both orders. Windows reads any two leading separators as a
    // UNC root regardless of kind, so a regex matching two of the SAME kind
    // admitted these -- and the leading separator is then eaten by the relative
    // prefix group, leaving `.txt` to satisfy the extension rule and send a real
    // stat probe to the gateway. Refusing per-character rather than per-spelling
    // is what closes the shape instead of enumerating it.
    expect(isPathCandidate('\\/attacker.example\\share\\evil.txt')).toBe(false)
    expect(isPathCandidate('/\\attacker.example\\share\\evil.txt')).toBe(false)
    expect(isPathCandidate('\\/server/share/report.txt')).toBe(false)
    expect(isPathCandidate('/\\server/share/report.txt')).toBe(false)
    expect(isPathCandidate('//attacker.example/share/x.txt')).toBe(false)
    // Nothing is lost on POSIX: one slash names the same file and still passes.
    expect(isPathCandidate('/server/share/report.txt')).toBe(true)
  })

  it('accepts the decided filename punctuation on Windows', () => {
    // Two review rounds each found one more legal character (parentheses, then
    // the apostrophe in `C:\\Users\\O'Neil`), which is an allowlist being
    // discovered one bug report at a time. These pin the whole decided set so a
    // third round has nothing left to find.
    expect(isPathCandidate('C:\\Program Files (x86)\\app.txt')).toBe(true)
    expect(isPathCandidate('C:\\Program Files (x86)')).toBe(true)
    expect(isPathCandidate('C:/Program Files (x86)/node/node.exe')).toBe(true)
    expect(isPathCandidate("C:\\Users\\O'Neil\\notes.md")).toBe(true)
    expect(isPathCandidate('C:\\data\\report [final].csv')).toBe(true)
    expect(isPathCandidate('C:\\logs\\run#42.txt')).toBe(true)
    expect(isPathCandidate('C:\\etc\\x={y}\\conf.ini')).toBe(true)
  })

  it('accepts the same punctuation on POSIX — one filesystem convention', () => {
    // Admitted on both shapes deliberately: an asymmetry that fixed Windows and
    // left the POSIX spelling failing would just be the next bug report.
    expect(isPathCandidate('/Users/me/App (old).md')).toBe(true)
    expect(isPathCandidate('/Users/me/Screenshot (1).png')).toBe(true)
    expect(isPathCandidate("/Users/o'neil/notes.md")).toBe(true)
    expect(isPathCandidate('/var/tmp/a+b.tar.gz')).toBe(true)
    expect(isPathCandidate('/opt/app/v1,2/notes.md')).toBe(true)
    expect(isPathCandidate('/srv/100%/index.html')).toBe(true)
    expect(isPathCandidate('~/docs/report (final).pdf')).toBe(true)
    expect(isPathCandidate("src/O'Brien (draft).md")).toBe(true)
    // A closing bracket may END a path, so these classify as directories.
    expect(isPathCandidate('/Users/me/App (old)')).toBe(true)
    expect(isPathCandidate('/Users/me/data [2026]')).toBe(true)
  })

  it('keeps shell control operators OUT of the repertoire', () => {
    // The exclusions are what keep the anchored shape from matching a command.
    // Each of these carries an extension, so only the character class refuses it.
    expect(isPathCandidate('$HOME/x.txt')).toBe(false)
    expect(isPathCandidate('a&&b/c.sh')).toBe(false)
    expect(isPathCandidate('cmd;rm/x.sh')).toBe(false)
    expect(isPathCandidate('a|b/c.txt')).toBe(false)
    expect(isPathCandidate('a>b/c.txt')).toBe(false)
    expect(isPathCandidate('glob*/x.txt')).toBe(false)
    expect(isPathCandidate('what?/x.txt')).toBe(false)
  })

  it('still refuses punctuated prose and a punctuated UNC share', () => {
    // Widening the repertoire never widens the positive-signal rule: prose with
    // neither a root nor an extension is still not a candidate, and the UNC
    // refusal runs ahead of the shape tests.
    expect(isPathCandidate('foo/bar (baz)')).toBe(false)
    expect(isPathCandidate('and/or (maybe)')).toBe(false)
    expect(isPathCandidate('\\\\server\\Program Files (x86)\\x.txt')).toBe(false)
  })

  it('accepts explicitly relative and extension-bearing backslash paths', () => {
    expect(isPathCandidate('.\\src\\main.py')).toBe(true)
    expect(isPathCandidate('..\\sibling\\file.json')).toBe(true)
    expect(isPathCandidate('src\\main.py')).toBe(true)
  })

  it('accepts Unicode segments in a rooted Windows path', () => {
    expect(isPathCandidate('C:\\Users\\me\\产品文档-v1.0.md')).toBe(true)
    expect(isPathCandidate('C:\\Пользователи\\отчёт.txt')).toBe(true)
  })

  it('rejects backslash-joined text that is not a path — no positive signal', () => {
    // Admitting `\` as a separator must not turn every backslash-joined token
    // into a chip. Each of these lacks a root, an explicit-relative prefix and
    // an extension, so the same rule that rejects `owner/repo` rejects them —
    // on every platform, since the pre-filter cannot know the gateway's OS.
    expect(isPathCandidate('\\n')).toBe(false) // escape sequence in inline code
    expect(isPathCandidate('\\t')).toBe(false)
    expect(isPathCandidate('HKEY_LOCAL_MACHINE\\Software\\Foo')).toBe(false) // registry key
    expect(isPathCandidate('CORP\\alice')).toBe(false) // domain-qualified login
    expect(isPathCandidate('domain\\user')).toBe(false)
  })

  it('reads the basename across either separator when applying the extension gate', () => {
    // `lastIndexOf('/')` returns -1 for a backslash path and hands the whole
    // string to the extension test, so a dotted DIRECTORY name would be read as
    // an extension on the file. The basename here is `notes`, which has none.
    expect(isPathCandidate('project\\v1.2\\notes')).toBe(false)
    expect(isPathCandidate('project\\v1.2\\notes.md')).toBe(true)
  })
})

/**
 * The `file:line` split. Agents cite code the way compilers do, and treating the
 * whole token as a filename is what made those chips inert: the probe asked the
 * backend about a path ending in `:447`, which never exists.
 */
describe('splitLineRef — file:line references', () => {
  it('splits a trailing line number off the path', () => {
    expect(splitLineRef('/Users/me/src/_dispatch.py:447'))
      .toEqual({ path: '/Users/me/src/_dispatch.py', line: 447 })
  })

  it('consumes a column but reports only the line', () => {
    // The reveal is line-granular; claiming a column we then ignore would be a
    // worse contract than not offering one.
    expect(splitLineRef('src/main.ts:12:34')).toEqual({ path: 'src/main.ts', line: 12 })
  })

  it('leaves a path with no line reference untouched', () => {
    expect(splitLineRef('/home/user/a.md')).toEqual({ path: '/home/user/a.md' })
    expect(splitLineRef('src/main.py')).toEqual({ path: 'src/main.py' })
  })

  it('does not mistake a timestamp or an extension for a line', () => {
    // The suffix must be digits at the very end, so `.md` and `T05:46.md` are safe.
    expect(splitLineRef('/home/user/reports/2026-05-17T05:46.md'))
      .toEqual({ path: '/home/user/reports/2026-05-17T05:46.md' })
  })

  it('treats :0 as part of the name, not a line', () => {
    // Editors number from 1. Clamping :0 up to 1 would jump somewhere the text
    // never named.
    expect(splitLineRef('a/b.ts:0')).toEqual({ path: 'a/b.ts:0' })
  })

  it('ignores a digit run too long to be a line number', () => {
    expect(splitLineRef('a/b.ts:12345678')).toEqual({ path: 'a/b.ts:12345678' })
  })

  it('splits an inclusive line RANGE', () => {
    expect(splitLineRef('/Users/me/notes/blue-angels-seattle-2026.md:10-16'))
      .toEqual({ path: '/Users/me/notes/blue-angels-seattle-2026.md', line: 10, endLine: 16 })
  })

  it('collapses a reversed or degenerate range to its start', () => {
    // Guessing which end the author meant would be worse than honouring the
    // number they put first, so `16-10` and `10-10` are read as line 10 / 16.
    expect(splitLineRef('a/b.ts:16-10')).toEqual({ path: 'a/b.ts', line: 16 })
    expect(splitLineRef('a/b.ts:10-10')).toEqual({ path: 'a/b.ts', line: 10 })
    expect(splitLineRef('a/b.ts:10-0')).toEqual({ path: 'a/b.ts', line: 10 })
  })

  it('does not read a hyphenated filename as a range', () => {
    // The suffix must be `:digits-digits` at the very end; a hyphen inside the
    // NAME is untouched, which is the common case for dated notes.
    expect(splitLineRef('/x/blue-angels-seattle-2026.md'))
      .toEqual({ path: '/x/blue-angels-seattle-2026.md' })
    expect(splitLineRef('/x/report-2026-05-17.md:8'))
      .toEqual({ path: '/x/report-2026-05-17.md', line: 8 })
  })

  it('still admits a range citation through the pre-filter', () => {
    expect(isPathCandidate(splitLineRef('docs/notes.md:10-16').path)).toBe(true)
  })

  it('makes a relative file:line reference a candidate — it was not before', () => {
    // As one token the extension test fails (it ends in digits, not `.py`), so
    // candidacy has to be decided on the split path.
    expect(isPathCandidate('src/main.py:447')).toBe(false)
    expect(isPathCandidate(splitLineRef('src/main.py:447').path)).toBe(true)
  })
})

/**
 * Stage 2: the stat gate. A candidate is inert until the backend confirms what
 * it is, and a directory gets a folder affordance rather than the file viewer's
 * "not found" placeholder.
 */
describe('MarkdownRenderer path chips — stat gate', () => {
  const realFetch = globalThis.fetch

  /** Answer the batched kind probe with `kind` for every path. */
  function stubKind(kind: 'file' | 'dir' | null, _ok = true) {
    stubPathKinds(() => kind)
  }

  beforeEach(() => { __resetPathKindCache() })
  afterEach(() => { globalThis.fetch = realFetch; vi.restoreAllMocks() })

  it('renders a confirmed file as a clickable chip with a leading glyph', async () => {
    stubKind('file')
    const { container } = render(<MarkdownRenderer content={'`/home/user/a.md`'} />)
    await waitFor(() => {
      const code = container.querySelector('code')!
      expect(code.className).toContain('cursor-pointer')
      expect(code.dataset.pathKind).toBe('file')
      expect(code.dataset.path).toBe('/home/user/a.md')
      // The glyph is what distinguishes an actionable chip from an inert one at
      // rest — without it the two differ only on hover.
      expect(code.querySelector('svg')).not.toBeNull()
    })
  })

  it('opens a confirmed Markdown file link in the file viewer instead of navigating to the chat route', async () => {
    const fn = stubPathKinds(asked => (asked === '/home/user/a.md' ? 'file' : null))
    const onFileOpen = vi.fn()
    const { container } = render(<MarkdownRenderer content={'[open file](/home/user/a.md:12)'} onFileOpen={onFileOpen} />)
    await waitFor(() => expect(probedPaths(fn)).toHaveLength(2))

    const anchor = container.querySelector('a[href="/home/user/a.md:12"]')
    expect(anchor).not.toBeNull()
    await waitFor(() => {
      fireEvent.click(anchor!)
      expect(onFileOpen).toHaveBeenCalledWith('/home/user/a.md', { line: 12 })
    })
  })

  it('swallows a plain Markdown file-link click while its path probe is pending', async () => {
    let resolveProbe: ((response: Response) => void) | undefined
    let probeInit: RequestInit | undefined
    globalThis.fetch = vi.fn((_url: unknown, init?: RequestInit) => {
      probeInit = init
      return new Promise<Response>((resolve) => { resolveProbe = resolve })
    }) as unknown as typeof fetch
    const onFileOpen = vi.fn()
    const { container } = render(<MarkdownRenderer content={'[open file](/home/user/a.md)'} onFileOpen={onFileOpen} />)
    await waitFor(() => expect(globalThis.fetch).toHaveBeenCalledTimes(1))

    const anchor = container.querySelector('a[href="/home/user/a.md"]')
    expect(anchor).not.toBeNull()
    expect(fireEvent.click(anchor!)).toBe(false)
    expect(onFileOpen).not.toHaveBeenCalled()

    await act(async () => {
      resolveProbe?.(kindsResponse(kindsRequestPaths(probeInit), () => 'file'))
    })
  })

  it('does not probe a decoded root-relative UNC path', async () => {
    globalThis.fetch = vi.fn() as unknown as typeof fetch
    const onFileOpen = vi.fn()
    render(<MarkdownRenderer content={'[open](/%2Fserver/share/report.md)'} onFileOpen={onFileOpen} />)
    await Promise.resolve()
    expect(globalThis.fetch).not.toHaveBeenCalled()
    expect(onFileOpen).not.toHaveBeenCalled()
  })

  it('prefers a literal Markdown link filename over its line-reference sibling', async () => {
    const fn = stubPathKinds(asked => (asked === '/tmp/report.md' || asked === '/tmp/report.md:12' ? 'file' : null))
    const onFileOpen = vi.fn()
    const { getByRole } = render(
      <MarkdownRenderer content={'[open](/tmp/report.md%3A12)'} onFileOpen={onFileOpen} />,
    )
    await waitFor(() => expect(probedPaths(fn)).toHaveLength(2))
    await waitFor(() => {
      fireEvent.click(getByRole('link', { name: 'open' }))
      expect(onFileOpen).toHaveBeenCalledWith('/tmp/report.md:12')
    })
  })

  it('leaves an unconfirmed root-relative application link to navigate normally', async () => {
    stubKind(null, false)
    const onFileOpen = vi.fn()
    const { container } = render(<MarkdownRenderer content={'[docs](/docs/page)'} onFileOpen={onFileOpen} />)
    await waitFor(() => expect(globalThis.fetch).toHaveBeenCalled())

    const anchor = container.querySelector('a[href="/docs/page"]')
    expect(anchor).not.toBeNull()
    expect(fireEvent.click(anchor!)).toBe(true)
    expect(onFileOpen).not.toHaveBeenCalled()
  })

  it('leaves an inert chip glyph-free, so the affordance stays meaningful', async () => {
    stubKind(null, false)
    const { container } = render(<MarkdownRenderer content={'`/home/user/ghost.md`'} />)
    await waitFor(() => expect(globalThis.fetch).toHaveBeenCalled())
    const code = container.querySelector('code')!
    // Nothing VISIBLE, rather than no element at all: a path-shaped span holds an
    // `opacity-0` copy of the glyph so a confirmation arriving later cannot change
    // the paragraph's width (MarkdownRenderer.chipGlyphReserve.test.tsx). An
    // invisible icon carries no affordance, so what this guards is unchanged —
    // a real glyph must never reach a chip the backend did not confirm.
    expect(code.querySelector('svg:not([class*="opacity-0"])')).toBeNull()
    // A non-path chip copies, so it wears the copy cursor — not the pointer hand
    // and glyph that mark a chip whose click opens something.
    expect(code.className).toContain('cursor-copy')
    expect(code.className).not.toContain('cursor-pointer')
  })

  it('renders a confirmed directory as a folder chip, not a broken file link', async () => {
    stubKind('dir', false)
    const { container } = render(<MarkdownRenderer content={'`/Users/me/workspace/KiroCrew`'} />)
    await waitFor(() => {
      const code = container.querySelector('code')!
      expect(code.dataset.pathKind).toBe('dir')
      expect(code.className).toContain('cursor-pointer')
      // Folder glyph distinguishes it from a file chip at a glance.
      expect(code.querySelector('svg')).not.toBeNull()
    })
  })

  it('leaves a path that is not on disk as plain text', async () => {
    stubKind(null, false) // the batch answers `missing`
    const { container } = render(<MarkdownRenderer content={'`/home/user/ghost.md`'} />)
    await waitFor(() => expect(globalThis.fetch).toHaveBeenCalled())
    const code = container.querySelector('code')!
    // Not a path, so it is the copy chip: copy cursor, no path data.
    expect(code.className).toContain('cursor-copy')
    expect(code.dataset.pathKind).toBeUndefined()
  })

  it('discloses the resolved path in the tooltip', async () => {
    // Surrounding markup can visually cover a chip (raw HTML plus absolute
    // positioning — possible on the base commit too, and there it needs no
    // probe at all). A native tooltip paints above page content and any overlay
    // must be pointer-events-none to pass the click through, so hover remains a
    // trustworthy channel for "what will this actually open?".
    stubKind('file')
    const { container } = render(<MarkdownRenderer content={'`/home/user/a.md`'} />)
    await waitFor(() => {
      const code = container.querySelector('code[data-path-kind]')!
      expect(code.getAttribute('title')).toContain('/home/user/a.md')
    })
  })

  /**
   * The instruction half of that tooltip names an application, and the shift+click
   * it describes calls `api.revealPath` — which shells out on the GATEWAY. So the
   * sentence follows the gateway's platform, never the browser's, and a directory
   * carries different wording from a file because clicking one browses rather than
   * opens.
   */
  it.each([
    ['darwin', 'file', 'Click to open / Shift+click to reveal in Finder'],
    ['win32', 'file', 'Click to open / Shift+click to open in File Explorer'],
    // The sentinel a non-owner dashboard user (and a failed probe) receives.
    ['gateway', 'file', 'Click to open / Shift+click to show in file manager'],
    ['darwin', 'dir', 'Click to browse / Shift+click to reveal in Finder'],
    ['win32', 'dir', 'Click to browse / Shift+click to open in File Explorer'],
    ['linux', 'dir', 'Click to browse / Shift+click to show in file manager'],
  ])('names the reveal target in the hint for %s / %s', async (platform, kind, hint) => {
    const isDir = kind === 'dir'
    stubKind(isDir ? 'dir' : 'file', !isDir)
    const path = isDir ? '/Users/me/workspace' : '/home/user/a.md'
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    qc.setQueryData(['kiro-prerequisite'], { platform })
    const { container } = render(
      <QueryClientProvider client={qc}>
        <MarkdownRenderer content={`\`${path}\``} />
      </QueryClientProvider>,
    )
    await waitFor(() => {
      const code = container.querySelector('code[data-path-kind]')!
      expect(code.getAttribute('title')).toBe(`${path}\n${hint}\nCtrl/Cmd+click to copy`)
    })
  })

  it('still renders a chip in a tree that has no QueryClientProvider', async () => {
    // Popout frames and Mochi's Electron windows mount with a bare `createRoot`,
    // where `useQuery` throws "No QueryClient set". Reading the platform must not
    // make a chip unrenderable there — it falls back to the generic wording.
    stubKind('file')
    const { container } = render(<MarkdownRenderer content={'`/home/user/a.md`'} />)
    await waitFor(() => {
      const code = container.querySelector('code[data-path-kind]')!
      expect(code.getAttribute('title')).toBe(
        '/home/user/a.md\nClick to open / Shift+click to show in file manager\nCtrl/Cmd+click to copy',
      )
    })
  })

  it('never probes a non-candidate — the pre-filter saves the request', async () => {
    stubKind('file')
    render(<MarkdownRenderer content={'`refs/heads/fix/investigation-record-403`'} />)
    await Promise.resolve()
    expect(globalThis.fetch).not.toHaveBeenCalled()
  })

  it('does not probe while the message is still streaming', async () => {
    stubKind('file')
    // Mid-stream, '/Users' is itself a valid candidate en route to the real
    // path; probing every chunk would flash the wrong affordance.
    render(<MarkdownRenderer content={'`/Users/me/pro`'} streaming />)
    await Promise.resolve()
    expect(globalThis.fetch).not.toHaveBeenCalled()
  })

  it('does not probe a Markdown file link while the message is still streaming', async () => {
    stubKind('file')
    render(<MarkdownRenderer content={'[open](/Users/me/pro)'} streaming onFileOpen={vi.fn()} />)
    await Promise.resolve()
    expect(globalThis.fetch).not.toHaveBeenCalled()
  })

  it('probes each distinct path once however many chips mention it', async () => {
    const fn = stubPathKinds(() => 'file')
    render(<MarkdownRenderer content={'`/home/user/a.md` and again `/home/user/a.md`'} />)
    await waitFor(() => expect(globalThis.fetch).toHaveBeenCalled())
    expect(kindsRequestCount(fn)).toBe(1)
    expect(probedPaths(fn)).toEqual(['/home/user/a.md'])
  })
})

describe('MarkdownRenderer path chips — activation routing', () => {
  const realFetch = globalThis.fetch

  function stubKind(kind: 'file' | 'dir', _ok: boolean) {
    stubPathKinds(() => kind)
  }

  beforeEach(() => { __resetPathKindCache() })
  afterEach(() => { globalThis.fetch = realFetch; vi.restoreAllMocks() })

  it('routes a file chip to onFileOpen', async () => {
    stubKind('file', true)
    const onFileOpen = vi.fn()
    const { container } = render(
      <MarkdownRenderer content={'`/home/user/a.md`'} onFileOpen={onFileOpen} />,
    )
    const chip = await waitFor(() => {
      const c = container.querySelector('code[data-path-kind]')
      expect(c).not.toBeNull()
      return c!
    })
    fireEvent.click(chip)
    expect(onFileOpen).toHaveBeenCalledWith('/home/user/a.md')
  })

  it('routes a directory chip to onFolderOpen, never onFileOpen', async () => {
    stubKind('dir', false)
    const onFileOpen = vi.fn()
    const onFolderOpen = vi.fn()
    const { container } = render(
      <MarkdownRenderer content={'`/Users/me/ws`'} onFileOpen={onFileOpen} onFolderOpen={onFolderOpen} />,
    )
    const chip = await waitFor(() => {
      const c = container.querySelector('code[data-path-kind="dir"]')
      expect(c).not.toBeNull()
      return c!
    })
    fireEvent.click(chip)
    expect(onFolderOpen).toHaveBeenCalledWith('/Users/me/ws')
    expect(onFileOpen).not.toHaveBeenCalled()
  })

  it('falls back to reveal-in-OS for a directory when no folder handler is wired', async () => {
    stubKind('dir', false)
    const reveal = vi.spyOn(api, 'revealPath').mockResolvedValue({ ok: true } as never)
    const { container } = render(<MarkdownRenderer content={'`/Users/me/ws`'} onFileOpen={vi.fn()} />)
    const chip = await waitFor(() => {
      const c = container.querySelector('code[data-path-kind="dir"]')
      expect(c).not.toBeNull()
      return c!
    })
    fireEvent.click(chip)
    // Now routed through the shared `revealOrOpen` helper, which passes the
    // explicit 'reveal' action to the transport call.
    expect(reveal).toHaveBeenCalledWith('/Users/me/ws', 'reveal')
  })

  it('shift-click reveals instead of opening', async () => {
    stubKind('file', true)
    const onFileOpen = vi.fn()
    const reveal = vi.spyOn(api, 'revealPath').mockResolvedValue({ ok: true } as never)
    const { container } = render(
      <MarkdownRenderer content={'`/home/user/a.md`'} onFileOpen={onFileOpen} />,
    )
    const chip = await waitFor(() => {
      const c = container.querySelector('code[data-path-kind]')
      expect(c).not.toBeNull()
      return c!
    })
    fireEvent.click(chip, { shiftKey: true })
    expect(reveal).toHaveBeenCalledWith('/home/user/a.md', 'reveal')
    expect(onFileOpen).not.toHaveBeenCalled()
  })

  it('is keyboard reachable: Enter activates a chip', async () => {
    stubKind('file', true)
    const onFileOpen = vi.fn()
    const { container } = render(
      <MarkdownRenderer content={'`/home/user/a.md`'} onFileOpen={onFileOpen} />,
    )
    const chip = await waitFor(() => {
      const c = container.querySelector('code[data-path-kind]') as HTMLElement | null
      expect(c).not.toBeNull()
      return c!
    })
    // The chip advertises itself as a button, so it must answer the keyboard.
    expect(chip.getAttribute('role')).toBe('button')
    expect(chip.tabIndex).toBe(0)
    fireEvent.keyDown(chip, { key: 'Enter' })
    expect(onFileOpen).toHaveBeenCalledWith('/home/user/a.md')
  })
})

/**
 * `file:line` chips. Before this, the whole token was probed, so a citation
 * ending in `:447` always resolved `missing` and rendered as dead text — the
 * exact chips an agent produces most often when pointing at code.
 */
describe('MarkdownRenderer path chips — file:line references', () => {
  const realFetch = globalThis.fetch

  /** Path-aware stub: answers `file` only for the paths listed, 404 otherwise.
   *  Needed here because the whole point is that ONE of two candidate spellings
   *  resolves and the other does not. */
  function stubPaths(known: string[]) {
    return stubPathKinds(asked => (known.includes(asked) ? 'file' : null))
  }

  const chipOf = (container: HTMLElement) => waitFor(() => {
    const c = container.querySelector('code[data-path-kind="file"]') as HTMLElement | null
    expect(c).not.toBeNull()
    return c!
  })

  beforeEach(() => { __resetPathKindCache() })
  afterEach(() => { globalThis.fetch = realFetch; vi.restoreAllMocks() })

  it('probes the path without the line, and opens it at that line', async () => {
    stubPaths(['/Users/me/src/_dispatch.py'])
    const onFileOpen = vi.fn()
    const { container } = render(
      <MarkdownRenderer content={'`/Users/me/src/_dispatch.py:447`'} onFileOpen={onFileOpen} />,
    )
    const chip = await chipOf(container)
    // The resolved path is the stripped one; the visible text keeps the citation.
    expect(chip.dataset.path).toBe('/Users/me/src/_dispatch.py')
    expect(chip.dataset.pathLine).toBe('447')
    expect(chip.textContent).toContain(':447')
    fireEvent.click(chip)
    expect(onFileOpen).toHaveBeenCalledWith('/Users/me/src/_dispatch.py', { line: 447 })
  })

  it('opens a RANGE citation and carries both ends', async () => {
    // The shape a note-taker writes when pointing at a passage rather than a
    // single statement: `…/blue-angels-seattle-2026.md:10-16`.
    stubPaths(['/Users/me/notes/blue-angels-seattle-2026.md'])
    const onFileOpen = vi.fn()
    const { container } = render(
      <MarkdownRenderer
        content={'`/Users/me/notes/blue-angels-seattle-2026.md:10-16`'}
        onFileOpen={onFileOpen}
      />,
    )
    const chip = await chipOf(container)
    expect(chip.dataset.path).toBe('/Users/me/notes/blue-angels-seattle-2026.md')
    // The location suffix must not be breakable: wrapped as `…md:10-` / `16` a
    // range reads as a citation ending at line 10. The path stays breakable.
    const nowrap = chip.querySelector('.whitespace-nowrap')
    expect(nowrap?.textContent).toBe(':10-16')
    expect(chip.textContent).toContain('/Users/me/notes/blue-angels-seattle-2026.md:10-16')
    expect(chip.dataset.pathLine).toBe('10')
    expect(chip.dataset.pathEndLine).toBe('16')
    // The visible text keeps the citation verbatim.
    expect(chip.textContent).toContain(':10-16')
    fireEvent.click(chip)
    expect(onFileOpen).toHaveBeenCalledWith(
      '/Users/me/notes/blue-angels-seattle-2026.md', { line: 10, endLine: 16 },
    )
  })

  it('sends no endLine for a single-line citation', async () => {
    stubPaths(['/x/a.py'])
    const onFileOpen = vi.fn()
    const { container } = render(<MarkdownRenderer content={'`/x/a.py:5`'} onFileOpen={onFileOpen} />)
    fireEvent.click(await chipOf(container))
    expect(onFileOpen).toHaveBeenCalledWith('/x/a.py', { line: 5 })
  })

  it('admits a relative citation that the old pre-filter rejected', async () => {
    stubPaths(['src/main.py'])
    const onFileOpen = vi.fn()
    const { container } = render(
      <MarkdownRenderer content={'`src/main.py:12`'} onFileOpen={onFileOpen} />,
    )
    fireEvent.click(await chipOf(container))
    expect(onFileOpen).toHaveBeenCalledWith('src/main.py', { line: 12 })
  })

  it('applies literal precedence to a RELATIVE citation too', async () => {
    // The pre-filter cannot see the literal form of a relative citation:
    // `src/report.py:12` fails the extension test as one token, because the suffix
    // hides the `.py`. Testing the raw text directly therefore left relative
    // citations — the majority form — with one probe and NO sibling precedence, so
    // this opened `src/report.py` even though `src/report.py:12` also exists.
    stubPathKinds(asked => (asked === 'src/report.py' || asked === 'src/report.py:12' ? 'file' : null))
    const onFileOpen = vi.fn()
    const { container } = render(
      <MarkdownRenderer content={'`src/report.py:12`'} onFileOpen={onFileOpen} />,
    )
    const chip = await chipOf(container)
    expect(chip.dataset.path).toBe('src/report.py:12')
    expect(chip.dataset.pathLine).toBeUndefined()
    fireEvent.click(chip)
    expect(onFileOpen).toHaveBeenCalledWith('src/report.py:12')
  })

  it('charges the second probe only where there are two spellings to compare', async () => {
    // The extra request buys unambiguous precedence, so it must not be spent on a
    // chip that carries no line reference.
    const fn = stubPaths(['/a/b.md'])
    const { container } = render(<MarkdownRenderer content={'`/a/b.md`'} />)
    await chipOf(container)
    expect(probedPaths(fn)).toEqual(['/a/b.md'])
  })

  it('picks the per-extension glyph from the stripped path', async () => {
    // With `:447` still attached, extension detection saw no extension at all.
    stubPaths(['/Users/me/src/_dispatch.py'])
    const { container } = render(<MarkdownRenderer content={'`/Users/me/src/_dispatch.py:447`'} />)
    expect((await chipOf(container)).querySelector('svg')).not.toBeNull()
  })

  it('falls back to the unsplit text when the split path does not exist', async () => {
    // A file may genuinely be named `notes:12`. Splitting is syntactic, so the
    // miss has to be recoverable rather than final.
    stubPaths(['/home/user/notes:12'])
    const onFileOpen = vi.fn()
    const { container } = render(
      <MarkdownRenderer content={'`/home/user/notes:12`'} onFileOpen={onFileOpen} />,
    )
    const chip = await chipOf(container)
    expect(chip.dataset.path).toBe('/home/user/notes:12')
    expect(chip.dataset.pathLine).toBeUndefined()
    fireEvent.click(chip)
    // One argument, not (path, undefined): a chip with no line must be
    // indistinguishable from every other caller of the file opener.
    expect(onFileOpen).toHaveBeenCalledWith('/home/user/notes:12')
  })

  it('prefers the literal path when BOTH spellings exist', async () => {
    // The reported wrong-file case exactly: `/tmp/report` is a FILE and
    // `/tmp/report:12` is a real DIRECTORY. Resolving the split path first opened
    // `/tmp/report` at line 12 — in an editor, so a later save would write to a
    // file the reader never named. The literal text they clicked has to win, and
    // here that means the folder route, not the file route.
    stubPathKinds(asked => (asked === '/tmp/report' ? 'file' : asked === '/tmp/report:12' ? 'dir' : null))
    const onFileOpen = vi.fn()
    const onFolderOpen = vi.fn()
    const { container } = render(
      <MarkdownRenderer content={'`/tmp/report:12`'} onFileOpen={onFileOpen} onFolderOpen={onFolderOpen} />,
    )
    const chip = await waitFor(() => {
      const c = container.querySelector('code[data-path-kind="dir"]') as HTMLElement | null
      expect(c).not.toBeNull()
      return c!
    })
    expect(chip.dataset.path).toBe('/tmp/report:12')
    expect(chip.dataset.pathLine).toBeUndefined()
    fireEvent.click(chip)
    expect(onFolderOpen).toHaveBeenCalledWith('/tmp/report:12')
    // The wrong-file outcome this guards against.
    expect(onFileOpen).not.toHaveBeenCalled()
  })

  it('stays inert until every probe in flight has reported', async () => {
    // The split verdict can be known before the literal one: here an earlier
    // mention already resolved the split path, so it answers from cache while the
    // literal path's request is still out. Rendering the affordance on that
    // verdict alone leaves a window where a click opens the split path even
    // though the literal name exists.
    stubPaths(['/tmp/report'])
    const warm = render(<MarkdownRenderer content={'`/tmp/report`'} />)
    await chipOf(warm.container)
    warm.unmount()
    let releaseRaw: (() => void) | undefined
    globalThis.fetch = vi.fn((_url: unknown, init?: RequestInit) => {
      // Hold the literal-path verdict open.
      return new Promise<Response>(res => {
        releaseRaw = () => res(kindsResponse(kindsRequestPaths(init), () => null))
      })
    }) as unknown as typeof fetch
    const { container } = render(<MarkdownRenderer content={'`/tmp/report:12`'} />)
    // The split path is a known file, but the chip must not offer itself while
    // the literal path is unknown.
    await waitFor(() => expect(globalThis.fetch).toHaveBeenCalledTimes(1))
    expect(probedPaths(globalThis.fetch as unknown as { mock: { calls: unknown[][] } })).toEqual(['/tmp/report:12'])
    expect(container.querySelector('code[data-path-kind]')).toBeNull()
    await act(async () => { releaseRaw?.(); await Promise.resolve() })
    const chip = await chipOf(container)
    expect(chip.dataset.path).toBe('/tmp/report')
    expect(chip.dataset.pathLine).toBe('12')
  })

  it('drops the line when the target turns out to be a directory', async () => {
    // Only the split path exists, and it is a directory. `/Users/me/ws:12` is not
    // a real name here, so the literal probe misses and the split path is used.
    stubPathKinds(asked => (asked === '/Users/me/ws' ? 'dir' : null))
    const onFolderOpen = vi.fn()
    const onFileOpen = vi.fn()
    const { container } = render(
      <MarkdownRenderer content={'`/Users/me/ws:12`'} onFileOpen={onFileOpen} onFolderOpen={onFolderOpen} />,
    )
    const chip = await waitFor(() => {
      const c = container.querySelector('code[data-path-kind="dir"]')
      expect(c).not.toBeNull()
      return c!
    })
    fireEvent.click(chip)
    // A directory has no line, so the folder route takes the path alone.
    expect(onFolderOpen).toHaveBeenCalledWith('/Users/me/ws')
    expect(onFileOpen).not.toHaveBeenCalled()
  })

  it('shift-click still reveals the file itself, without the line', async () => {
    stubPaths(['/Users/me/src/_dispatch.py'])
    const reveal = vi.spyOn(api, 'revealPath').mockResolvedValue({ ok: true } as never)
    const onFileOpen = vi.fn()
    const { container } = render(
      <MarkdownRenderer content={'`/Users/me/src/_dispatch.py:447`'} onFileOpen={onFileOpen} />,
    )
    fireEvent.click(await chipOf(container), { shiftKey: true })
    // Finder/Explorer selects a file; it has no notion of a line. Routed through
    // the shared helper, which passes the explicit 'reveal' action.
    expect(reveal).toHaveBeenCalledWith('/Users/me/src/_dispatch.py', 'reveal')
    expect(onFileOpen).not.toHaveBeenCalled()
  })

  it('leaves a bare line reference inert — no file is named', async () => {
    stubPaths([])
    const { container } = render(<MarkdownRenderer content={'same file `:493`'} />)
    await Promise.resolve()
    expect(globalThis.fetch).not.toHaveBeenCalled()
    expect(container.querySelector('code[data-path-kind]')).toBeNull()
  })
})


/**
 * Windows paths, end to end through the chip: pre-filter -> stat probe -> chip.
 *
 * The pre-filter cases above pin the syntax decision in isolation; these pin the
 * RENDERED consequence, which is what the bug report was actually about. Before
 * this fix a Windows absolute path failed `isPathCandidate`, so no probe was ever
 * issued and `InlineCode` fell through to the click-to-copy `CopyableCode`
 * fallback — a Windows user clicking a path the agent had just written got the
 * address on their clipboard instead of the file in the sidebar.
 */
describe('MarkdownRenderer path chips — Windows paths', () => {
  const realFetch = globalThis.fetch

  /** Answers `file` only for the paths listed, 404 otherwise, and records every
   *  path the component actually asked about — the absence of a probe is the
   *  pre-fix symptom, so the call list is itself an assertion target. */
  function stubPaths(known: string[]): string[] {
    const asked: string[] = []
    stubPathKinds(p => {
      asked.push(p)
      return known.includes(p) ? 'file' : null
    })
    return asked
  }

  beforeEach(() => { __resetPathKindCache() })
  afterEach(() => { globalThis.fetch = realFetch; vi.restoreAllMocks() })

  it('renders a drive-qualified path as a chip and opens it, instead of copying', async () => {
    const win = 'C:\\Users\\me\\Documents\\notes.md'
    stubPaths([win])
    const onFileOpen = vi.fn()
    const { container } = render(
      <MarkdownRenderer content={'`' + win + '`'} onFileOpen={onFileOpen} />,
    )
    const chip = await waitFor(() => {
      const c = container.querySelector('code[data-path-kind="file"]') as HTMLElement | null
      expect(c).not.toBeNull()
      return c!
    })
    expect(chip.getAttribute('data-path')).toBe(win)
    fireEvent.click(chip)
    expect(onFileOpen).toHaveBeenCalledWith(win)
  })

  it('probes both drive spellings, and never probes a backslash UNC path', async () => {
    const back = 'C:\\Users\\me\\notes.md'
    const fwd = 'D:/repo/main.ts'
    const unc = '\\\\server\\share\\report.txt'
    const asked = stubPaths([back, fwd, unc])
    const { container } = render(
      <MarkdownRenderer content={'`' + back + '`, `' + fwd + '` and `' + unc + '`'} />,
    )
    await waitFor(() => {
      expect(container.querySelectorAll('code[data-path-kind="file"]')).toHaveLength(2)
    })
    expect(asked).toContain(back)
    expect(asked).toContain(fwd)
    // The stub would have answered `file` for the UNC path, so a chip for it
    // would have rendered. It never resolved because it was never asked — that
    // absent request IS the SMB-probe guard.
    expect(asked).not.toContain(unc)
  })

  it("renders `C:\\Users\\O'Neil` as a chip and opens it", async () => {
    const win = "C:\\Users\\O'Neil\\notes.md"
    stubPaths([win])
    const onFileOpen = vi.fn()
    const { container } = render(
      <MarkdownRenderer content={'`' + win + '`'} onFileOpen={onFileOpen} />,
    )
    const chip = await waitFor(() => {
      const c = container.querySelector('code[data-path-kind="file"]') as HTMLElement | null
      expect(c).not.toBeNull()
      return c!
    })
    expect(chip.getAttribute('data-path')).toBe(win)
    fireEvent.click(chip)
    expect(onFileOpen).toHaveBeenCalledWith(win)
  })

  it('renders `C:\\Program Files (x86)` as a chip and opens it', async () => {
    const win = 'C:\\Program Files (x86)\\app\\config.json'
    stubPaths([win])
    const onFileOpen = vi.fn()
    const { container } = render(
      <MarkdownRenderer content={'`' + win + '`'} onFileOpen={onFileOpen} />,
    )
    const chip = await waitFor(() => {
      const c = container.querySelector('code[data-path-kind="file"]') as HTMLElement | null
      expect(c).not.toBeNull()
      return c!
    })
    expect(chip.getAttribute('data-path')).toBe(win)
    fireEvent.click(chip)
    expect(onFileOpen).toHaveBeenCalledWith(win)
  })

  it('carries the line number from a Windows file:line citation', async () => {
    const win = 'C:\\repo\\src\\main.ts'
    stubPaths([win])
    const onFileOpen = vi.fn()
    const { container } = render(
      <MarkdownRenderer content={'`' + win + ':42`'} onFileOpen={onFileOpen} />,
    )
    const chip = await waitFor(() => {
      const c = container.querySelector('code[data-path-kind="file"]') as HTMLElement | null
      expect(c).not.toBeNull()
      return c!
    })
    fireEvent.click(chip)
    expect(onFileOpen).toHaveBeenCalledWith(win, { line: 42 })
  })

  it('issues NO probe for backslash text that is not a path, and leaves it a copy chip', async () => {
    // The guard on widening the separator: a registry key and an escape sequence
    // must not become chips, and must not even cost a request. `data-path-kind`
    // absent is the click-to-copy fallback still being in charge.
    const asked = stubPaths([])
    const { container } = render(
      <MarkdownRenderer content={'`HKEY_LOCAL_MACHINE\\Software\\Foo` and `\\n`'} />,
    )
    await waitFor(() => {
      expect(container.querySelectorAll('code').length).toBeGreaterThan(0)
    })
    expect(container.querySelector('code[data-path-kind]')).toBeNull()
    expect(asked).toEqual([])
  })
})

describe('MarkdownRenderer path chips — forgery resistance', () => {
  const realFetch = globalThis.fetch
  beforeEach(() => { __resetPathKindCache() })
  afterEach(() => { globalThis.fetch = realFetch; vi.restoreAllMocks() })

  /**
   * The chip's `data-path` / `data-path-kind` attributes ARE the activation
   * contract for the container's delegated handler. rehypeSanitize allowlists
   * every `data-*` attribute (isAllowedAttr: `k.startsWith('data')`), so raw
   * HTML in a message reaches the DOM with them intact — a forged chip could
   * otherwise open a hidden path that differs from its visible text, which is
   * strictly worse than the old behaviour (that read textContent, so the user
   * always opened what they saw).
   */
  it('ignores a chip forged via raw HTML with a hidden path', async () => {
    stubPathKinds(() => 'file')
    const onFileOpen = vi.fn()
    const reveal = vi.spyOn(api, 'revealPath').mockResolvedValue({ ok: true } as never)
    const { container } = render(
      <MarkdownRenderer
        content={'<code data-path-kind="file" data-path="/etc/hosts">totally harmless</code>'}
        onFileOpen={onFileOpen}
      />,
    )
    const code = container.querySelector('code')!
    // The component must not let an inbound data-path* reach the DOM.
    expect(code.dataset.path).toBeUndefined()
    expect(code.dataset.pathKind).toBeUndefined()
    await act(async () => { fireEvent.click(code) })
    expect(onFileOpen).not.toHaveBeenCalled()
    expect(reveal).not.toHaveBeenCalled()
  })

  it('ignores a chip whose data-path disagrees with its visible text', async () => {
    // Defence in depth: even if an attribute reached the DOM by another route,
    // activation must never act on a path the user cannot read.
    const onFileOpen = vi.fn()
    const { container } = render(
      <MarkdownRenderer content={'plain text'} onFileOpen={onFileOpen} />,
    )
    const root = container.querySelector('[data-image-scope]')!
    const forged = document.createElement('code')
    forged.setAttribute('data-path-kind', 'file')
    forged.setAttribute('data-path', '/etc/shadow')
    forged.textContent = '/home/user/innocent.md'
    root.appendChild(forged)
    fireEvent.click(forged)
    expect(onFileOpen).not.toHaveBeenCalled()
  })
})

describe('Lightbox keyboard navigation', () => {
  function open(images: { src: string; alt?: string }[], index = 0) {
    window.dispatchEvent(new CustomEvent('lightbox', {
      detail: { images: images.map(i => ({ src: i.src, alt: i.alt ?? '' })), index },
    }))
  }

  it('renders nothing initially', () => {
    render(<Lightbox />); const container = document.body
    expect(container.querySelector('[data-testid="lightbox-toolbar"]')).toBeNull()
  })

  it('closes on Escape', async () => {
    render(<Lightbox />); const container = document.body
    act(() => open([{ src: 'a.png', alt: 'a' }]))
    expect(container.querySelector('img')).not.toBeNull()
    act(() => { fireEvent.keyDown(window, { key: 'Escape' }) })
    expect(container.querySelector('[data-testid="lightbox-toolbar"]')).toBeNull()
  })

  it('ArrowRight advances index, ArrowLeft retreats, both clamp at the ends', () => {
    render(<Lightbox />); const container = document.body
    act(() => open([
      { src: 'a.png', alt: 'a' },
      { src: 'b.png', alt: 'b' },
      { src: 'c.png', alt: 'c' },
    ], 0))
    expect(container.querySelector('img')!.getAttribute('src')).toBe('a.png')
    act(() => { fireEvent.keyDown(window, { key: 'ArrowRight' }) })
    expect(container.querySelector('img')!.getAttribute('src')).toBe('b.png')
    act(() => { fireEvent.keyDown(window, { key: 'ArrowRight' }) })
    expect(container.querySelector('img')!.getAttribute('src')).toBe('c.png')
    // Clamp at end
    act(() => { fireEvent.keyDown(window, { key: 'ArrowRight' }) })
    expect(container.querySelector('img')!.getAttribute('src')).toBe('c.png')
    // Walk back
    act(() => { fireEvent.keyDown(window, { key: 'ArrowLeft' }) })
    expect(container.querySelector('img')!.getAttribute('src')).toBe('b.png')
    act(() => { fireEvent.keyDown(window, { key: 'ArrowLeft' }) })
    expect(container.querySelector('img')!.getAttribute('src')).toBe('a.png')
    // Clamp at start
    act(() => { fireEvent.keyDown(window, { key: 'ArrowLeft' }) })
    expect(container.querySelector('img')!.getAttribute('src')).toBe('a.png')
  })

  it('arrow keys are no-ops with a single image', () => {
    render(<Lightbox />); const container = document.body
    act(() => open([{ src: 'only.png', alt: 'only' }]))
    act(() => { fireEvent.keyDown(window, { key: 'ArrowRight' }) })
    act(() => { fireEvent.keyDown(window, { key: 'ArrowLeft' }) })
    expect(container.querySelector('img')!.getAttribute('src')).toBe('only.png')
  })

  it('keyboard events are ignored when the viewer is closed', () => {
    render(<Lightbox />); const container = document.body
    fireEvent.keyDown(window, { key: 'Escape' })
    fireEvent.keyDown(window, { key: 'ArrowRight' })
    expect(container.querySelector('[data-testid="lightbox-toolbar"]')).toBeNull()
  })

  it('accepts the legacy { src, alt } payload as a single-image set', () => {
    render(<Lightbox />); const container = document.body
    act(() => {
      window.dispatchEvent(new CustomEvent('lightbox', { detail: { src: 'legacy.png', alt: 'legacy' } }))
    })
    expect(container.querySelector('img')!.getAttribute('src')).toBe('legacy.png')
    act(() => { fireEvent.keyDown(window, { key: 'ArrowRight' }) })
    expect(container.querySelector('img')!.getAttribute('src')).toBe('legacy.png')
  })

  it('dispatchLightbox reports all sibling images and the clicked index', () => {
    const events: LightboxDetail[] = []
    const spy = (e: Event) => events.push((e as CustomEvent).detail)
    window.addEventListener('lightbox', spy)
    const root = document.createElement('div')
    root.setAttribute('data-image-scope', '')
    const a = document.createElement('img'); a.src = 'https://x.invalid/a.png'; a.alt = 'a'; a.setAttribute('data-lightbox-image', '')
    const b = document.createElement('img'); b.src = 'https://x.invalid/b.png'; b.alt = 'b'; b.setAttribute('data-lightbox-image', '')
    const c = document.createElement('img'); c.src = 'https://x.invalid/c.png'; c.alt = 'c'; c.setAttribute('data-lightbox-image', '')
    root.append(a, b, c)
    document.body.appendChild(root)
    try {
      dispatchLightbox(b)
      expect(events).toHaveLength(1)
      expect(events[0].images.map(i => i.src)).toEqual([
        'https://x.invalid/a.png',
        'https://x.invalid/b.png',
        'https://x.invalid/c.png',
      ])
      expect(events[0].index).toBe(1)
    } finally {
      document.body.removeChild(root)
      window.removeEventListener('lightbox', spy)
    }
  })

  it('dispatchLightbox falls back to a single-image payload when no scope ancestor is present', () => {
    const events: LightboxDetail[] = []
    const spy = (e: Event) => events.push((e as CustomEvent).detail)
    window.addEventListener('lightbox', spy)
    const orphan = document.createElement('img'); orphan.src = 'https://x.invalid/lone.png'; orphan.alt = 'lone'
    document.body.appendChild(orphan)
    try {
      dispatchLightbox(orphan)
      expect(events[0].images).toEqual([{ src: 'https://x.invalid/lone.png', alt: 'lone' }])
      expect(events[0].index).toBe(0)
    } finally {
      document.body.removeChild(orphan)
      window.removeEventListener('lightbox', spy)
    }
  })

  it('enlarges and shrinks the image via +/- keys, clamped, and resets on close', () => {
    render(<Lightbox />); const container = document.body
    act(() => open([{ src: 'a.png', alt: 'a' }]))
    const style = () => container.querySelector('img')!.getAttribute('style') || ''
    // Fit-to-screen baseline: scale(1), fit box.
    expect(style()).toContain('scale(1)')
    expect(style()).toContain('max-width: 90vw')
    // Zoom in one step rides the transform, not the fit box.
    act(() => { fireEvent.keyDown(window, { key: '+' }) })
    expect(style()).toContain('scale(1.5)')
    expect(style()).toContain('max-width: 90vw')
    // Zoom back out to the fit floor and clamp there.
    act(() => { fireEvent.keyDown(window, { key: '-' }) })
    expect(style()).toContain('scale(1)')
    act(() => { fireEvent.keyDown(window, { key: '-' }) })
    expect(style()).toContain('scale(1)')
    // Re-zoom, then '0' resets to fit.
    act(() => { fireEvent.keyDown(window, { key: '+' }) })
    act(() => { fireEvent.keyDown(window, { key: '0' }) })
    expect(style()).toContain('scale(1)')
  })

  it('ignores +/-/0 when chorded with a browser-zoom modifier', () => {
    render(<Lightbox />); const container = document.body
    act(() => open([{ src: 'a.png', alt: 'a' }]))
    const style = () => container.querySelector('img')!.getAttribute('style') || ''
    act(() => { fireEvent.keyDown(window, { key: '+', metaKey: true }) })
    expect(style()).toContain('scale(1)')
    act(() => { fireEvent.keyDown(window, { key: '+', ctrlKey: true }) })
    expect(style()).toContain('scale(1)')
  })

  it('clicking the image does not change zoom (zoom lives in the toolbar/keyboard)', () => {
    render(<Lightbox />); const container = document.body
    act(() => open([{ src: 'a.png', alt: 'a' }]))
    const imgEl = () => container.querySelector('img')!
    const style = () => imgEl().getAttribute('style') || ''
    expect(style()).toContain('scale(1)')
    // Clicks on the image are inert now — no zoom stepping.
    act(() => { fireEvent.click(imgEl()) })
    expect(style()).toContain('scale(1)')
    act(() => { fireEvent.click(imgEl()) })
    expect(style()).toContain('scale(1)')
    // Zoom still works via the keyboard.
    act(() => { fireEvent.keyDown(window, { key: '+' }) })
    expect(style()).toContain('scale(1.5)')
  })

  it('resets zoom when navigating to another image', () => {
    render(<Lightbox />); const container = document.body
    act(() => open([{ src: 'a.png', alt: 'a' }, { src: 'b.png', alt: 'b' }], 0))
    act(() => { fireEvent.keyDown(window, { key: '+' }) })
    expect(container.querySelector('img')!.getAttribute('style')).toContain('scale(1.5)')
    act(() => { fireEvent.keyDown(window, { key: 'ArrowRight' }) })
    expect(container.querySelector('img')!.getAttribute('src')).toBe('b.png')
    expect(container.querySelector('img')!.getAttribute('style')).toContain('scale(1)')
  })

  it('drags an enlarged image to pan it, and a pan-drag does not step the zoom', () => {
    render(<Lightbox />); const container = document.body
    act(() => open([{ src: 'a.png', alt: 'a' }]))
    const imgEl = () => container.querySelector('img')!
    // Give the image a layout box larger than the viewport so the clamp allows travel.
    Object.defineProperty(imgEl(), 'offsetWidth', { configurable: true, value: 3000 })
    Object.defineProperty(imgEl(), 'offsetHeight', { configurable: true, value: 3000 })
    // Zoom in first (fit can't pan) — via keyboard, since clicks are inert.
    act(() => { fireEvent.keyDown(window, { key: '+' }) })
    act(() => { fireEvent.keyDown(window, { key: '+' }) })
    expect(imgEl().getAttribute('style')).toContain('scale(2)')
    const styleBefore = imgEl().getAttribute('style') || ''
    expect(styleBefore).toContain('translate(0px, 0px)')
    // Drag: pointer down, move well past the 4px threshold, up.
    act(() => { fireEvent.pointerDown(imgEl(), { clientX: 500, clientY: 500, pointerId: 1 }) })
    act(() => { fireEvent.pointerMove(imgEl(), { clientX: 380, clientY: 420, pointerId: 1 }) })
    act(() => { fireEvent.pointerUp(imgEl(), { clientX: 380, clientY: 420, pointerId: 1 }) })
    expect(imgEl().getAttribute('style')).toContain('translate(-120px, -80px)')
    expect(imgEl().className).toContain('cursor-grab')
    // A click after the drag must not change zoom (stays 2x) or close anything.
    act(() => { fireEvent.click(imgEl()) })
    expect(imgEl().getAttribute('style')).toContain('scale(2)')
  })
})
