import { useEffect, useState } from 'react'
import { assembleSkillContent, type SkillFormData } from '../../components/SkillForm'
import type { ConfirmOptions } from '../../components/ConfirmDialog'
import { i18nT } from '../../i18n/t'

/** What the Create form opens with. */
export const EMPTY_FORM: SkillFormData = { name: '', category: '', description: '', triggers: '', tags: '', always: false, body: '' }

const EMPTY_CONTENT = assembleSkillContent(EMPTY_FORM)

/**
 * The Skills tab's Create and Edit forms share one `formData`, and every exit
 * that closes a form (the Create modal's Cancel and X, the editor's Cancel, a
 * row click, Create New Skill over an open editor) would drop it. This hook
 * says whether either form holds typed work and asks before such an exit goes
 * ahead, with the Prompts tab's question.
 */
export function useSkillDraftGuard(
  formData: SkillFormData,
  detailEditing: boolean,
  confirm: (opts: ConfirmOptions) => Promise<boolean>,
) {
  // The form as the editor opened it, assembled the way Save assembles it, so
  // "changed" means typed over rather than "differs from the file's raw text".
  const [editBaseline, setEditBaseline] = useState('')
  const editDirty = detailEditing && assembleSkillContent(formData) !== editBaseline
  // The Create form always opens empty, so any typed text is typed work, the raw
  // markdown editor's included (it writes only `raw`). The `always` switch alone is not.
  // Category is the skill's folder, not file content, so assembly leaves it out.
  const createDirty = formData.category !== ''
    || assembleSkillContent({ ...formData, always: false }) !== EMPTY_CONTENT

  // A reload or a tab close destroys the same edit; beforeunload is all the platform offers.
  useEffect(() => {
    if (!editDirty) return
    const warn = (e: BeforeUnloadEvent) => { e.preventDefault(); e.returnValue = '' }
    window.addEventListener('beforeunload', warn)
    return () => window.removeEventListener('beforeunload', warn)
  }, [editDirty])

  /** Record what the editor opened with; returns it for `setFormData`. */
  const seedEdit = (seeded: SkillFormData) => {
    setEditBaseline(assembleSkillContent(seeded))
    return seeded
  }

  /** Run `leave` at once when `dirty` is false, else only after the user picks Discard. */
  const leaveDraft = (dirty: boolean, leave: () => void) => {
    if (!dirty) { leave(); return }
    void confirm({
      title: i18nT('pages.overview.promptsTab.discard_unsaved_changes'),
      confirmLabel: i18nT('pages.overview.mcpTab.discard'),
    }).then(ok => { if (ok) leave() })
  }

  return { editDirty, createDirty, seedEdit, leaveDraft }
}
