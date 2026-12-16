/**
 * A Bot's avatar, from its stored record to the builder's draft and from an
 * applied draft back to the `avatar` field of `PUT /api/agents/{name}`.
 *
 * Two hosts save an avatar: the crew editor (Apply, then Save changes) and the
 * Profile card's face (Apply saves). Both read and write the record through
 * these two functions, so a tier, a picture upload or a retired reaction key is
 * handled the same way on either path.
 */
import { api } from '../../api/client'
import { i18nT } from '../../i18n/t'
import {
  ghostTraitsFrom,
  iconAvatarFrom,
  imageAvatarFrom,
  packAvatarFrom,
  unclaimedAvatarFrom,
  type CrewAvatarOverride,
} from '../CrewAvatar'
import { motionsFrom, soundsFrom, type RetiredCarry } from '../../lib/crewAvatarState'

/** The builder's draft for a stored record, and the record a host must send
 *  back untouched when no reader claims it. */
export function avatarDraftFrom(stored: unknown): {
  draft: CrewAvatarOverride | null
  passthrough: Record<string, unknown> | null
} {
  // Normalized through the same coercion the renderer applies, so the dirty
  // check compares like with like (a junk stored value reads as "no
  // override" everywhere).
  const storedTraits = ghostTraitsFrom(stored)
  const storedImage = imageAvatarFrom(stored)
  const storedPack = packAvatarFrom(stored)
  const storedIcon = iconAvatarFrom(stored)
  // The reaction layer is the ghost's, and rides on a ghost that pins nothing:
  // a record with no traits that carries motions or sounds is still an
  // override ("the name-derived face, plus these reactions"). Both readers are
  // ghost-gated, so a picture or a pack record yields no reactions here.
  const storedMotions = motionsFrom(stored)
  const storedSounds = soundsFrom(stored)
  const reactions = {
    ...(storedMotions ? { motions: storedMotions } : {}),
    ...(storedSounds ? { sounds: storedSounds } : {}),
  }
  // A record NO reader claimed is owned WHOLE by the passthrough, reactions
  // included, so it gets no draft at all. Synthesizing `{kind:'ghost',
  // …reactions}` for it looks harmless and is not: `avatarPayloadFor` prefers a
  // draft over the passthrough, so the lifted reaction layer would go back as
  // a GHOST record and the tier it was lifted out of would be dropped — by
  // exactly the unrelated save the passthrough exists to survive. The builder's
  // Apply is the only thing allowed to overrule such a record.
  const passthrough = unclaimedAvatarFrom(stored)
  const draft: CrewAvatarOverride | null = passthrough
    ? null
    : storedTraits
      ? { kind: 'ghost', traits: storedTraits, ...reactions }
      : storedIcon
        ? { kind: 'icon', pose: storedIcon.pose, bg: storedIcon.bg }
        : storedImage
          ? { kind: 'image', v: storedImage.v }
          : storedPack
            ? { kind: 'pack', id: storedPack.id }
            : Object.keys(reactions).length
              ? { kind: 'ghost', ...reactions }
              : null
  return { draft, passthrough }
}

/** The `avatar` value a save sends, or the error that stops the save.
 *
 *  A picture picked in this opening (`pendingData`) is staged first; the PUT
 *  then promotes it with the staging token. `reset` sends `null` (the
 *  name-derived face). `retiredCarry` hands back the reaction keys the stored
 *  record keeps for its own tier, so a save does not drop them. */
export async function avatarPayloadFor(
  name: string,
  draft: CrewAvatarOverride | null,
  { reset, passthrough, retiredCarry }: {
    reset: boolean
    passthrough: Record<string, unknown> | null
    retiredCarry: RetiredCarry | null
  },
): Promise<{ payload: CrewAvatarOverride | Record<string, unknown> | null } | { error: string }> {
  let payload: CrewAvatarOverride | Record<string, unknown> | null = reset
    ? null
    : (draft ?? passthrough ?? {})
  if (draft?.kind === 'image') {
    let stagedToken: string | null = null
    if (draft.pendingData) {
      try {
        const comma = draft.pendingData.indexOf(',')
        const mime = /data:([^;,]+)/.exec(draft.pendingData)?.[1] ?? 'image/png'
        const bin = atob(draft.pendingData.slice(comma + 1))
        const bytes = new Uint8Array(bin.length)
        for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i)
        const up = await api.uploadCrewAvatar(name, new Blob([bytes], { type: mime }))
        if (!up.ok || !up.token) {
          return { error: up.error || i18nT('pages.kiroCrewAgentsPage.failed_to_update_agent') }
        }
        stagedToken = up.token
      } catch (e) {
        // eslint-disable-next-line no-console -- the only record of WHY a staged upload failed once the banner shows the localized string
        console.warn('avatar upload failed', e)
        return { error: i18nT('pages.kiroCrewAgentsPage.failed_to_update_agent') }
      }
    }
    payload = stagedToken
      ? { kind: 'image', promote: true, token: stagedToken }
      : { kind: 'image' }
  }
  if (retiredCarry && !reset && payload && typeof payload === 'object') {
    const outgoing = payload as { kind?: unknown }
    if (outgoing.kind === retiredCarry.kind) {
      payload = { ...payload, ...retiredCarry.keys }
    }
  }
  return { payload }
}
