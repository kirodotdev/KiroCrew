/**
 * Why a change card offers no Undo, in the reader's language, from the gateway's
 * `undo_unavailable_reason` code. A pending card shows a known reason above its
 * buttons, so the person reads it before the press; a finished card shows any
 * reason, a code this build does not know as the generic line.
 */
import { i18nT } from '../i18n/t'

/** The line for a reason this build knows, or null. */
export function knownUndoUnavailableText(reason: string | null | undefined): string | null {
  switch (reason) {
    case 'overwrites_existing': return i18nT('components.changeCards.undo_unavailable_overwrites')
    case 'skill_files_not_kept': return i18nT('components.changeCards.undo_unavailable_skill_files')
    case 'registry_keeps_no_earlier_version': return i18nT('components.changeCards.undo_unavailable_no_earlier_version')
    case 'registry_offers_another_version': return i18nT('components.changeCards.undo_unavailable_other_version')
    case 'not_from_a_registry': return i18nT('components.changeCards.undo_unavailable_not_from_registry')
    default: return null
  }
}

/** The line for any reason: a known one's own words, else the generic line. */
export function undoUnavailableText(reason: string): string {
  return knownUndoUnavailableText(reason) ?? i18nT('components.changeCards.undo_unavailable')
}
