/**
 * Shared content rendering primitives — used by both the file viewer
 * (`MarkdownPanel`) and the artifact detail page. Decouples the
 * type-dispatch + Pierre code editor from the file-specific chrome
 * (overflow menu, save-to-disk, file watch) so artifact pages can render
 * markdown / text / json / svg without iframing them.
 *
 * Exports:
 *   - `ContentRenderer` — the type-dispatch body. Picks ImageViewer /
 *     CsvViewer / JsonViewer / HtmlViewer / PdfViewer / PierreEditor /
 *     MarkdownRenderer / PierreCode based on `fileType` + `editing`.
 *   - `CodeEditor` — Pierre-based editor for editable text content.
 *   - `extOf`, `langFor`, `wrapCode`, `MD_EXTS` — shared helpers used by
 *     both consumers to compute `displayContent` / `isMarkdown` etc.
 */
import { Fragment, memo, useMemo } from 'react'
import MarkdownRenderer, { BasePathCtx } from './MarkdownRenderer'
import { splitFrontmatter } from './markdown/frontmatter'
import { FrontmatterCard } from './markdown/FrontmatterCard'
import { ImageViewer, CsvViewer, JsonViewer, JsonlViewer, HtmlViewer, PdfViewer, OfficeViewer, SheetViewer, SvgViewer, ExcalidrawViewer, MediaPlayer } from './FileRenderers'
import { PierreCode, type PierreEditorHandle } from '../pierre'
import { CodeEditor } from './CodeEditor'

export { CodeEditor } from './CodeEditor'

import { i18nT } from '../i18n/t'
import { highlightLanguageForExtension } from '../utils/highlightLanguages'
import { useLanguageGeneration } from '../i18n/useLanguageGeneration'

export const MD_EXTS = new Set(['.md', '.markdown', '.mdx', '.txt', ''])

/** Whether the preview renders markdown. False only for a `.txt` file, which
 *  opens in the preview but whose author never wrote markdown: each line of the
 *  file is a line, a blank line stays blank, and a line that starts with `#` or
 *  `-` is text, not a heading or a list item. So its preview shows the text as
 *  written instead of parsing it, each line stamped with its `data-sourcepos`
 *  so comments and Edit land on the line the reader was on. It has no
 *  frontmatter strip either, so the strip, its layout and its comment anchors
 *  all follow this one check. A missing-file placeholder is host-authored
 *  markdown, including for `.txt`. */
export function rendersMarkdownPreview(filePath: string | undefined, placeholder = false): boolean {
  return placeholder || !filePath || extOf(filePath) !== '.txt'
}

export function extOf(fp: string): string {
  const i = fp.lastIndexOf('.')
  return i >= 0 ? fp.slice(i).toLowerCase() : ''
}

export function wrapCode(content: string, ext: string): string {
  const lang = ext.replace('.', '')
  return '~~~' + lang + '\n' + content + '\n~~~'
}

export function langFor(ext: string): string {
  const map: Record<string, string> = {
    '.ts': 'typescript', '.tsx': 'typescript', '.js': 'javascript', '.jsx': 'javascript',
    '.py': 'python', '.json': 'json', '.yaml': 'yaml', '.yml': 'yaml',
    '.sh': 'bash', '.css': 'css', '.html': 'html', '.md': 'markdown',
    '.rs': 'rust', '.go': 'go', '.java': 'java', '.kt': 'kotlin',
    '.rb': 'ruby', '.sql': 'sql', '.xml': 'xml', '.toml': 'ini', '.cfg': 'ini',
  }
  // An edition extension is passed on as its token (`.foo` -> `foo`), not as the
  // language id: fenceLanguage then checks the core tables before edition
  // languages, so a core extension the edition also claims stays core.
  return map[ext] || (highlightLanguageForExtension(ext) ? ext.slice(1) : 'plaintext')
}

/**
 * Type-dispatching content renderer. Used by both the file viewer (with
 * `filePath` for image/pdf URL construction) and the artifact detail page
 * (which passes only `content` for markdown/text/json/svg artifacts).
 *
 * Image and PDF rendering require a `filePath` because they fetch raw
 * bytes via `/api/file-raw?path=`. Markdown, csv, json, html, code, and
 * the Pierre editor work entirely from `content` and don't need a path.
 */
export const ContentRenderer = memo(function ContentRenderer({
  isRichType: richTypeProp, richSource = false, truncated = false, placeholder = false, fileType, filePath, content, editing,
  lang, lineNums, wordWrap, onChange, onSave,
  previewRef, displayContent, isMarkdown,
  markdownClassName, previewStyle, flush, editorRef, diffBase, diffSplit, diffExpandUnchanged, onLiveDiffDegraded,
  onFileOpen, onFolderOpen, frontmatterStrip = false, themeScope = false,
}: {
  isRichType: boolean
  /** Show a markdown file's leading YAML frontmatter as a metadata strip.
   *  Only the file panel turns it on: its comments know the strip's part and
   *  key; other surfaces (artifacts, the Drive dialog, session docs) restore
   *  comments by text alone, so they keep the block as plain markdown. */
  frontmatterStrip?: boolean
  /** A text-backed rich type (json, csv, ...) shown as its source: the code
   *  editor replaces its viewer. Only meaningful with `editing`. */
  richSource?: boolean
  /** `content` is a cut prefix of the file (the read hit its cap). A json or
   *  excalidraw file is then shown as its source: half a document does not
   *  parse, and its viewer would call a valid file broken. */
  truncated?: boolean
  /** `content` is the host's "file not found" sentence, written as markdown,
   *  not the file: it is drawn as markdown even for a `.txt` path. */
  placeholder?: boolean
  fileType: string
  /** Required for `image` / `pdf` (URL construction). Optional otherwise. */
  filePath?: string
  /** Where a path chip in the markdown preview opens a file or folder. Absent, a
   *  chip falls back to revealing the path on the host. */
  onFileOpen?: (path: string, opts?: { line?: number; endLine?: number }) => void
  onFolderOpen?: (path: string) => void
  content: string
  editing: boolean
  lang: string
  lineNums: boolean
  wordWrap: boolean
  onChange: (v: string) => void
  /** Cmd/Ctrl+S inside the editor surface. */
  onSave?: () => void
  previewRef: React.RefObject<HTMLElement | null>
  displayContent: string
  isMarkdown: boolean
  markdownClassName?: string
  previewStyle?: React.CSSProperties
  /** Drop the rounded border boxes around the editor / code views — used when
   *  the host surface (side-panel tab body) already frames the content. */
  flush?: boolean
  /** Imperative reveal/focus handle for the editing surface — how a host jumps
   *  to a cited line (only live on the `editing` branch). */
  editorRef?: React.Ref<PierreEditorHandle>
  /** Live-diff editing baseline for the code-editor branch (`null` = new
   *  file). `undefined` renders the plain editor. */
  diffBase?: string | null
  /** Live-diff surface: show unchanged regions instead of folding them. */
  diffExpandUnchanged?: boolean
  /** Split vs unified layout for the live-diff editing surface. */
  diffSplit?: boolean
  /** Live-diff editing only: whether the code editor dropped its live diff
   *  for being over the inline budget (see `PierreEditorImpl`). */
  onLiveDiffDegraded?: (degraded: boolean) => void
  /** The Markdown file preview (MarkdownPanel) only: the rendered document is
   *  the `mc-markdown` theme scope. An artifact (ArtifactBody) never sets it. */
  themeScope?: boolean
}) {
  useLanguageGeneration() // memo() bails out of the provider-level repaint; subscribe directly
  const codeFile = useMemo(
    () => ({ name: filePath?.split('/').pop() || `file.${lang}`, contents: content }),
    [filePath, lang, content],
  )
  const codeOptions = useMemo(
    () => ({
      disableLineNumbers: !lineNums,
      overflow: (wordWrap ? 'wrap' : 'scroll') as 'wrap' | 'scroll',
    }),
    [lineNums, wordWrap],
  )
  const isRichType = richTypeProp && !(truncated && (fileType === 'json' || fileType === 'excalidraw'))
  const viewer = isRichType && !(richSource && editing)
  // File panel only (`frontmatterStrip`): split a leading YAML frontmatter block
  // so it renders as a metadata strip instead of a GFM thematic break + setext
  // heading. Run only for the markdown preview that shows the strip, so a YAML
  // file or a file being edited is never parsed for it.
  const showsPreview = frontmatterStrip && !isRichType && !editing && isMarkdown
  const frontmatter = useMemo(
    () => (showsPreview ? splitFrontmatter(displayContent) : { entries: [], body: displayContent, hasFrontmatter: false }),
    [showsPreview, displayContent],
  )
  const inner = (
    <>
      {isRichType && fileType === 'image' && filePath && <ImageViewer filePath={filePath} />}
      {isRichType && fileType === 'svg' && (
        editing ? (
          <div data-testid="svg-edit-split" className="flex h-full min-h-0 flex-col gap-2">
            <div className="flex shrink-0 flex-wrap items-baseline gap-x-2 gap-y-1 text-[12px]">
              <span className="font-medium text-accent">
                {i18nT('components.contentRenderer.editing_svg')}
              </span>
              <span className="text-muted">
                {i18nT('components.contentRenderer.changes_update_svg_preview_as_you_type')}
              </span>
            </div>
            <div
              className="grid min-h-0 flex-1 gap-3"
              style={{
                gridTemplateColumns: 'repeat(auto-fit, minmax(min(100%, 360px), 1fr))',
                gridAutoRows: 'minmax(220px, 1fr)',
              }}
            >
              <section
                aria-label={i18nT('components.markdownPanel.preview')}
                className="flex min-h-0 flex-col gap-1.5"
              >
                <div className="text-[11px] font-medium uppercase tracking-wider text-muted">
                  {i18nT('components.markdownPanel.preview')}
                </div>
                <div className="min-h-0 flex-1">
                  <SvgViewer content={content} />
                </div>
              </section>
              <section
                aria-label={i18nT('components.contentRenderer.svg_source_code')}
                className="flex min-h-0 flex-col gap-1.5"
              >
                <div className="text-[11px] font-medium uppercase tracking-wider text-muted">
                  {i18nT('components.contentRenderer.svg_source_code')}
                </div>
                <div className="min-h-0 flex-1">
                  <CodeEditor
                    content={content}
                    lang="xml"
                    lineNums={lineNums}
                    wordWrap={wordWrap}
                    onChange={onChange}
                    onSave={onSave}
                    flush={flush}
                    filePath={filePath}
                  />
                </div>
              </section>
            </div>
          </div>
        ) : <SvgViewer content={content} />
      )}
      {viewer && fileType === 'csv' && <CsvViewer content={content} filePath={filePath ?? ''} />}
      {viewer && fileType === 'json' && <JsonViewer content={content} />}
      {viewer && fileType === 'jsonl' && <JsonlViewer content={content} truncated={truncated} />}
      {viewer && fileType === 'html' && <HtmlViewer content={content} />}
      {isRichType && fileType === 'pdf' && filePath && <PdfViewer filePath={filePath} />}
      {isRichType && fileType === 'sheet' && filePath && <SheetViewer filePath={filePath} />}
      {isRichType && fileType === 'office' && filePath && <OfficeViewer filePath={filePath} />}
      {isRichType && fileType === 'video' && filePath && <MediaPlayer filePath={filePath} kind="video" />}
      {isRichType && fileType === 'audio' && filePath && <MediaPlayer filePath={filePath} kind="audio" />}
      {viewer && fileType === 'excalidraw' && <ExcalidrawViewer content={content} />}
      {(!isRichType || richSource) && editing && (
        <CodeEditor
          content={content}
          lang={lang}
          lineNums={lineNums}
          wordWrap={wordWrap}
          onChange={onChange}
          onSave={onSave}
          flush={flush}
          editorRef={editorRef}
          filePath={filePath}
          diffBase={diffBase}
          diffSplit={diffSplit}
          diffExpandUnchanged={diffExpandUnchanged}
          onLiveDiffDegraded={onLiveDiffDegraded}
        />
      )}
      {!isRichType && !editing && isMarkdown && (
        // The strip lives INSIDE `previewRef`: comment capture and highlight lookup
        // measure text offsets under it, so a comment on strip text anchors like any
        // other. Collapsing hides the rows without unmounting them (FrontmatterCard),
        // which keeps every stored offset stable.
        <div ref={previewRef as React.RefObject<HTMLDivElement>} data-hl-scope="" className={markdownClassName ?? 'msg-content text-sm leading-relaxed'}>
          {!rendersMarkdownPreview(filePath, placeholder) ? (
            // `unicode-bidi: plaintext`: each line picks its own direction, so a
            // right-to-left line keeps its punctuation at its end.
            <div data-testid="plain-text-preview" className="whitespace-pre-wrap break-words [unicode-bidi:plaintext]">
              {displayContent.split('\n').map((line, i) => (
                <Fragment key={i}>
                  {i > 0 && '\n'}
                  <span data-sourcepos={`${i + 1}:1-${i + 1}:${line.length + 1}`}>{line}</span>
                </Fragment>
              ))}
            </div>
          ) : (
            <>
              {frontmatter.hasFrontmatter && <FrontmatterCard entries={frontmatter.entries} />}
              <BasePathCtx.Provider value={filePath || null}>
                <MarkdownRenderer content={frontmatter.body} sourcePos onFileOpen={onFileOpen} onFolderOpen={onFolderOpen} themeScope={themeScope} />
              </BasePathCtx.Provider>
            </>
          )}
        </div>
      )}
      {!isRichType && !editing && !isMarkdown && (
        <div
          ref={previewRef as React.RefObject<HTMLDivElement>}
          data-hl-scope=""
          className={`relative w-full h-full overflow-hidden ${flush ? '' : 'border border-border rounded-md'}`}
        >
          {/* previewRef is a QUERY root only (TreeWalker / selection
              containment for find and the comment flow), never scrolled, so it
              sits on this box while Pierre owns the scroller — which is what
              lets it window rows instead of rendering one per line. */}
          <PierreCode
            file={codeFile}
            langHint={lang}
            options={codeOptions}
            scrollClassName="absolute inset-0 overflow-auto pierre-surface"
          />
        </div>
      )}
    </>
  )
  // `data-chat-scope`: every previewStyle names `--mc-content-width`, and
  // cli-mode.css anchors its chat rules on this attribute (see its header).
  return previewStyle ? <div className="h-full" style={previewStyle} data-chat-scope="">{inner}</div> : inner
})
