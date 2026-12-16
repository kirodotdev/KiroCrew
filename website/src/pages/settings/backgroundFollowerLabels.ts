/**
 * Option labels for a model or effort picker whose unset value follows the
 * Background role. The unset option always reads "Same as Background", and the
 * parenthesis names what actually runs.
 *
 * The caller passes the model and effort the gateway resolves for that unset
 * picker, so this module only words them and never rebuilds the resolution
 * ladder: a template pin or a backend switch would make a browser copy name a
 * model that does not run. `undefined` is an answer still on its way, and the
 * label then names nothing rather than guessing.
 */
import { effortLabel } from '../../lib/effort'
import { i18nT } from '../../i18n/t'

/** The stored model value of an unset pin. */
const UNSET_MODEL = 'auto'
/** The stored effort value of an unset pin. */
const UNSET_EFFORT = ''

function unsetModelLabel(inheritedModel: string | undefined): string {
  if (inheritedModel === undefined) return i18nT('pages.settings.chatPanel.same_as_background')
  if (inheritedModel === '' || inheritedModel === UNSET_MODEL) return i18nT('pages.settings.chatPanel.same_as_background_auto')
  return i18nT('pages.settings.chatPanel.same_as_background_model', { model: inheritedModel })
}

function unsetEffortLabel(inheritedEffort: string | undefined): string {
  if (inheritedEffort === undefined) return i18nT('pages.settings.chatPanel.same_as_background')
  if (inheritedEffort === UNSET_EFFORT) return i18nT('pages.settings.chatPanel.same_as_background_model_default')
  return i18nT('pages.settings.chatPanel.same_as_background_effort', { effort: effortLabel(inheritedEffort) })
}

/**
 * `options` with the unset model labelled by `inheritedModel`, the model an unset
 * pin runs on (`''`: the backend picks); other ids as they are.
 */
export function sameAsBackgroundModelLabels(options: readonly string[], inheritedModel: string | undefined): string[] {
  const unsetLabel = unsetModelLabel(inheritedModel)
  return options.map(m => (m === UNSET_MODEL ? unsetLabel : m))
}

/**
 * `levels` labelled, the unset level by `inheritedEffort`, the effort an unset
 * pin runs at (`''`: the model's own default).
 */
export function sameAsBackgroundEffortLabels(levels: readonly string[], inheritedEffort: string | undefined): string[] {
  const unsetLabel = unsetEffortLabel(inheritedEffort)
  return levels.map(l => (l === UNSET_EFFORT ? unsetLabel : effortLabel(l)))
}
