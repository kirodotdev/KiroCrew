/** The folder a flat-view session row names in its meta line. The flat lanes draw
 *  no folder rows, so the row itself says where the session is filed. */
import FolderGlyph from '../../components/FolderGlyph'
import { i18nT } from '../../i18n/t'
import type { ChatTag } from '../../types'
import type { FolderLabel } from './rows'

/** The label a row shows, or null. Null when a tag on the row already spells a
 *  top-level folder's name: a project's folder and its tag usually share a name,
 *  and the row would print the same word twice. A nested folder keeps its label,
 *  because two folders of that name under different parents are told apart only by
 *  its path. */
export function shownRowFolder(folder: FolderLabel | null, tags: readonly ChatTag[]): FolderLabel | null {
  const key = folder?.name.trim().toLowerCase() ?? ''
  if (!folder || !key) return null
  if (folder.path !== folder.name) return folder
  // tags.json is hand-editable and its loader checks only the id, so a name
  // may arrive as something other than text.
  return tags.some(t => typeof t.name === 'string' && t.name.trim().toLowerCase() === key) ? null : folder
}

/** A glyph in the folder's own colour, then its name in the meta line's own muted
 *  colour: the tags beside it are tinted text, so an untinted name keeps a folder
 *  from reading as one more tag. Shrinks and ellipsizes before the timestamp does.
 *  The hover title adds the full nested path; the visible name carries the meaning. */
export function RowFolderLabel({ folder, rowIdentity }: { folder: FolderLabel; rowIdentity: string }) {
  return (
    <span
      data-testid={`slot-folder-${rowIdentity}`}
      className="min-w-0 max-w-[45%] truncate font-normal"
      title={i18nT('pages.chatSidebar.in_folder', { path: folder.path })}
    >
      <span aria-hidden data-meta-sep>{'\u00A0·\u00A0'}</span>
      <FolderGlyph color={folder.color} icon={folder.icon} size={10} className="shrink-0 align-[-1px] text-muted" />
      <span>{'\u00A0'}{folder.name}</span>
    </span>
  )
}
