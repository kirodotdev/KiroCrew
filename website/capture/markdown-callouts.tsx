/**
 * Isolated capture entry for GFM alert callouts and the Markdown theme hooks
 * (theme Markdown styles RFC, phase 1).
 *
 * The same document renders twice: on the left as the Markdown file preview
 * (ContentRenderer with `themeScope`, as MarkdownPanel wires it) and on the
 * right as a chat reply (MarkdownRenderer, as AssistantMessage draws it).
 *
 * Theme comes from the query string: ?theme=dark|light
 */
import { createRoot } from 'react-dom/client'
import { initI18n } from '../src/i18n/all'
import MarkdownRenderer from '../src/components/MarkdownRenderer'
import { ContentRenderer } from '../src/components/ContentRenderer'
import '../src/index.css'

const params = new URLSearchParams(location.search)
const theme = params.get('theme') || 'light'
document.documentElement.setAttribute('data-theme', theme === 'light' ? 'kiro-light' : 'kiro-dark')
document.documentElement.setAttribute('data-mode', theme === 'light' ? 'light' : 'dark')

const MD = `## Release notes

### Read \`/home/user/project/CHANGELOG.md\` first

**Then follow \`/home/user/project/RELEASE.md\` step by step.**

> [!NOTE]
> Highlights information users should take into account.

> [!TIP]
> Optional information to help a user be more successful.

> [!IMPORTANT]
> Crucial information necessary for users to succeed.

> [!WARNING]
> Critical content demanding immediate user attention.

> [!CAUTION]
> Negative potential consequences of an action.

> [!FOO]
> An unknown kind stays a plain quote.

<div class="mc-markdown mc-md-chrome">Authored scope classes are removed.</div>
`

function Harness() {
  return (
    <div className="min-h-screen bg-bg text-text p-6 grid grid-cols-2 gap-6" style={{ maxWidth: 1180 }}>
      <section data-testid="preview">
        <p className="mb-2 text-sm text-muted">File preview</p>
        <ContentRenderer
          isRichType={false}
          fileType="markdown"
          filePath="/home/user/project/RELEASE.md"
          content={MD}
          editing={false}
          lang="markdown"
          lineNums={false}
          wordWrap
          onChange={() => {}}
          previewRef={{ current: null }}
          displayContent={MD}
          isMarkdown
          themeScope
        />
      </section>
      <section data-testid="chat">
        <p className="mb-2 text-sm text-muted">Chat reply</p>
        <div className="msg-content text-sm leading-relaxed">
          <MarkdownRenderer content={MD} messageTs="1" slotKey="capture" />
        </div>
      </section>
    </div>
  )
}

initI18n('en')
createRoot(document.getElementById('root')!).render(<Harness />)
