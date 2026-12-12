/**
 * A paragraph around styled names as one translated message (#33210).
 *
 * The Dev Fleet how-to paragraph wove the bold action names (Pull + Build,
 * Pod, Rebase, Prune) between catalog fragments. No language could order that
 * paragraph its own way: Japanese, Korean, Hindi and Bengali read it in
 * English word order. It is now one message that carries the styled parts as
 * `<Trans>` markup. The two Issue Radar timeline sentences fixed with it left
 * with that app's page for its own repository.
 */
import fs from 'node:fs'
import path from 'node:path'
import { describe, expect, it } from 'vitest'

// `/all` registers every authored catalog; `../i18n` registers English only.
import { i18next } from '../i18n/all'

const SRC = path.resolve(__dirname, '..')
const LANGS = ['de', 'es', 'fr', 'it', 'pt', 'ru', 'ja', 'ko', 'zh-CN', 'hi', 'bn', 'uk']
const HOW = 'pages.devFleetPage.row_actions_how_to'
const t = (lng: string, key: string) => i18next.getFixedT(lng)(key) as string

describe('styled-name whole sentences', () => {
  it('keeps the English text the same', () => {
    expect(t('en', HOW)).toBe(
      'Each row below is a git worktree discovered from the main checkout. Use <pull/> on the main row to fast-forward it from origin and rebuild (then restart the gateway to apply). <pod/> boots any worktree as an isolated throwaway gateway so you can QA a feature branch without touching your live instance. <rebase/> moves a feature branch onto the latest main, and <prune/> safely removes worktrees whose PR has already merged.',
    )
  })

  it('carries every styled part exactly once in every shipped language', () => {
    for (const lng of LANGS) {
      for (const tag of ['<pull/>', '<pod/>', '<rebase/>', '<prune/>']) {
        expect(t(lng, HOW).split(tag), `${lng} ${tag}`).toHaveLength(2)
      }
      expect(t(lng, HOW)).not.toBe(t('en', HOW))
    }
  })

  it('no longer glues these sentences from parts', () => {
    const notices = fs.readFileSync(path.join(SRC, 'apps/dev-fleet/DevFleetPageNotices.tsx'), 'utf8')
    expect(notices).not.toContain("devFleetPage.each_row_below_is_a_git_worktree_discovered_from'")
    expect(notices).not.toContain("devFleetPage.safely_removes_worktrees_whose_pr_has_already_me'")
  })
})
