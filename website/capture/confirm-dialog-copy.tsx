/**
 * Evidence for the confirm-dialog copy pass (#5243).
 *
 * THE PROBLEM: the confirm bodies were written for a title-less OS sheet, so
 * under the themed dialog (#5242) the title's question was asked twice — the
 * second time in caps ("Destroy site?" over "DESTROY 'blog'? …").
 *
 * The scene mounts the REAL useConfirm() dialog (ConfirmDialog.tsx) with the
 * REAL i18n keys and interpolation, so the frame photographs the shipped markup
 * and strings:
 *
 *   ?scene=deploy-destroy — pages.artifactDeployPage.destroy_title /
 *     destroy_confirm / destroy_button, the deploy page's destructive
 *     confirm (ArtifactDeployPage.tsx destroy mutation).
 */
import { useEffect } from 'react'
import { createRoot } from 'react-dom/client'

import { useConfirm } from '../src/components/ConfirmDialog'
import { initI18n } from '../src/i18n'
import { i18nT } from '../src/i18n/t'
import { applyFallbackTheme } from '../src/apps/mochi/src/shared/themes'
import '../src/index.css'

document.documentElement.setAttribute('data-theme', 'kiro-dark')
applyFallbackTheme()
initI18n('en')

/** Realistic operands so the frame reads like production, not lorem ipsum. */
const SITE = 'blog'
const BUCKET = 'kc-site-blog-8f3a'
const DISTRIBUTION = 'E2ABCDEF123'

function Scene() {
  const { confirm, confirmDialog } = useConfirm()
  useEffect(() => {
    void confirm({
      title: i18nT('pages.artifactDeployPage.destroy_title'),
      body: i18nT('pages.artifactDeployPage.destroy_confirm', {
        name: SITE, bucket: BUCKET, distribution: DISTRIBUTION,
      }),
      confirmLabel: i18nT('pages.artifactDeployPage.destroy_button'),
    })
  }, [confirm])
  return (
    <div data-capture-root style={{ width: 520, height: 360, background: 'var(--bg)', color: 'var(--text)' }}>
      {confirmDialog}
    </div>
  )
}

createRoot(document.getElementById('root')!).render(<Scene />)
