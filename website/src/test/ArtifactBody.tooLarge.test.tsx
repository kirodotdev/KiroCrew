import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'
import type { Artifact } from '../types'
import { ApiError } from '../api/apiError'

// The gateway refuses a document over its per-document cap with 413 `too_large`.
// The same document is refused on every retry, so the viewer must not offer
// Retry for it: it says the artifact is too large to show here and offers the
// file itself instead.

const SLUG = 'big-report'
const HTML_CONTENT = '<p>a very large report</p>'

vi.mock('../hooks/useTheme', () => ({
  useTheme: () => ({ theme: 'dark', colorTheme: 'default', themeVersion: 0 }),
}))

vi.mock('../hooks/useCommentBridge', () => ({
  useCommentBridge: () => ({ scrollToAnchor: vi.fn() }),
}))

// The frame's document carries the height reporter; the downloaded export does
// not, and stands in here as the html behind a marker for the CSP buildSrcdoc adds.
const EXPORT_MARK = '<meta http-equiv="Content-Security-Policy" content="connect-src \'none\'">'
vi.mock('../lib/widgetSrcdoc', () => ({
  AGENT_PAGE_SANDBOX: 'allow-scripts',
  THEME_VAR_NAMES: [] as string[],
  readThemeVars: () => ({}) as Record<string, string>,
  buildSrcdoc: (opts: { html: string; includeHeightReporter?: boolean }) =>
    opts.includeHeightReporter ? opts.html : EXPORT_MARK + opts.html,
}))

vi.mock('../hooks/useFrameAliveRecovery', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../hooks/useFrameAliveRecovery')>()),
  useFrameAliveRecovery: () => {},
}))

const mintSpy = vi.fn()
vi.mock('../api/client', () => ({
  api: { sandboxDocUrl: (html: string) => mintSpy(html) },
  ApiError: class extends Error {},
}))

const saveSpy = vi.fn()
vi.mock('../utils/download', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../utils/download')>()),
  saveBlob: (blob: Blob, name: string) => saveSpy(blob, name),
}))

import { ArtifactBodyIframe } from '../components/ArtifactBody'

function makeArtifact(content: string): Artifact {
  return { slug: SLUG, name: 'Big report', kind: 'html', content } as unknown as Artifact
}

describe('ArtifactBodyIframe on a document the gateway refuses as too large', () => {
  beforeEach(() => {
    mintSpy.mockReset()
    saveSpy.mockReset()
    saveSpy.mockResolvedValue(undefined)
  })

  it('says it is too large and offers a CSP-bearing Download instead of Retry', async () => {
    mintSpy.mockRejectedValue(
      new ApiError(413, 'document too large', '{"error": "document too large", "code": "too_large"}'),
    )
    render(<ArtifactBodyIframe artifact={makeArtifact(HTML_CONTENT)} slug={SLUG} />)

    expect(await screen.findByText(/too large to show here/i)).toBeTruthy()
    expect(screen.queryByRole('button', { name: /retry/i })).toBeNull()

    fireEvent.click(screen.getByRole('button', { name: /download/i }))
    expect(saveSpy).toHaveBeenCalledTimes(1)
    const [blob, name] = saveSpy.mock.calls[0] as [Blob, string]
    expect(name).toBe(`${SLUG}.html`)
    // The toolbar's export, not the raw content: a downloaded report keeps its CSP.
    expect(await blob.text()).toBe(EXPORT_MARK + HTML_CONTENT)
    expect(mintSpy).toHaveBeenCalledTimes(1)
  })

  it('keeps Retry for a mint that failed for another reason', async () => {
    mintSpy.mockRejectedValue(new ApiError(503, 'too many documents in flight', '{"code": "stash_full"}'))
    render(<ArtifactBodyIframe artifact={makeArtifact(HTML_CONTENT)} slug={SLUG} />)

    expect(await screen.findByRole('button', { name: /retry/i })).toBeTruthy()
    expect(screen.queryByText(/too large to show here/i)).toBeNull()
  })
})
