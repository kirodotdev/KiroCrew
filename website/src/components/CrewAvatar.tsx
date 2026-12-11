/**
 * Deterministic avatar for a crew, with an optional per-crew override.
 *
 * By default the seed is the crew name, so a crew keeps the same face forever
 * and two people looking at the same config see the same roster. A crew record
 * may instead pin explicit ghost traits (`avatar: {kind:'ghost', traits}`,
 * authored in the avatar builder); the pinned face is composed through the
 * same style module, so preview === roster === editor. Generation is fully
 * LOCAL — `@dicebear/core` renders the SVG in-process from the `kiroGhost`
 * style definition. Nothing is fetched, so this works offline and no crew name
 * ever leaves the machine (DiceBear's HTTP API is deliberately not used).
 *
 * A crew may instead wear an APPEARANCE PACK (`avatar: {kind:'pack', id}`),
 * whose art is drawn by somebody else and served from the crew appearance
 * library. Any format the library holds renders: `PackAvatar` reads the pack,
 * picks a player per slot — an `<img>` for SVG, `LottieRenderer` for a Lottie
 * document, `SpriteRenderer` for a row of a sprite sheet — and bounds animation
 * to the avatars the viewport actually shows. The built-in `kiro-ghost` pack is
 * the seeded ghost itself and is composed locally.
 *
 * On top of that identity sits a REACTION layer, and it belongs to the ghost
 * alone: `state` picks one of `working` / `done` / `error`, and a ghost plays a
 * built-in MOTION for `done` and `error` — the record's `motions` map names it,
 * or the default does. Identity is never part of it — see
 * `lib/crewAvatarState.ts` — so a reacting crew still reads as the same crew.
 * A picture is static, and a pack brings its own per-state art; for both,
 * `state` only picks which drawing is served. An icon (a shipped pose) has no
 * reactions but does play the ghost's `working` body motion.
 *
 * Rendered as an `<img>` carrying a data URI rather than inlined SVG markup.
 * Two reasons, both load-bearing:
 *  - no `dangerouslySetInnerHTML`, so this stays clear of the frontend-security
 *    rule and there is no HTML-string path to audit;
 *  - inline DiceBear SVGs collide on their internal `id`s when several are on
 *    one page (clip paths resolve to whichever came first, which renders some
 *    styles blank). A data URI is its own document, so the problem cannot
 *    arise and `randomizeIds` is unnecessary.
 *
 * Swapping the art set is a one-line change to STYLE below; nothing outside
 * this file knows which style is in use.
 */
import { useMemo, useState } from 'react'
import { createAvatar } from '@dicebear/core'
import {
  BRAND_PURPLE,
  GHOST_RADIUS_PCT,
  ghostDataUri,
  kiroGhost,
  type KiroGhostTraits,
  type WorkingIntensity,
} from '../lib/kiroGhostAvatar'
import {
  motionFor,
  motionsFrom,
  soundsFrom,
  type AvatarFaceState,
  type AvatarMotions,
  type AvatarSounds,
} from '../lib/crewAvatarState'
import { agentPath } from '../api/agentPath'
import { BUILTIN_PACK_ID } from '../lib/appearancePacks/library'
import {
  DEFAULT_POSE_BG,
  iconMotionVars,
  poseBodyDataUri,
  poseEyesDataUri,
  poseEyeVars,
  poseDataUri,
  resolvePoseBg,
} from '../lib/avatarPoses'
import './crewIconMotion.css'
import PackAvatar from './appearancePacks/PackAvatar'
import { registerModuleStateReset } from '../lib/moduleStateReset'

/** Kiro's own ghost, built on the shipped mark. See `lib/kiroGhostAvatar.ts`. */
const STYLE = kiroGhost

/** The stored per-crew override, as the backend round-trips it.
 *
 * `image` marks an uploaded picture served from the per-crew avatar endpoint;
 * `v` is the upload's cache-busting stamp. `pendingData` and `promote` never
 * persist: `pendingData` is the editor draft's not-yet-uploaded picture (a
 * data URI), and `promote` is the wire-only Save directive that tells the
 * server "this save just staged a fresh upload — commit it" (without it, a
 * leftover staging from an abandoned save must not ride into an unrelated
 * edit).
 *
 * `pack` names an appearance pack from the crew appearance library; the art is
 * served per state from `GET /api/appearances/{id}/slot/{slot}`. Nothing about
 * the pack is copied into the record — `id` is the whole of it.
 *
 * `traits` is OPTIONAL on the ghost tier: `{kind:'ghost', motions}` with no
 * traits is a valid record and means "the name-derived face, plus these
 * reactions". The reaction keys are the GHOST's alone — a picture is static and
 * silent, and a pack carries its own per-state art and audio. */
export type CrewAvatarOverride =
  | { kind: 'ghost'; traits?: KiroGhostTraits; motions?: AvatarMotions; sounds?: AvatarSounds }
  | {
      kind: 'image'
      v?: number
      file?: string
      pendingData?: string
      promote?: boolean
      token?: string
    }
  | { kind: 'pack'; id: string }
  /** The ICON tier — a shipped ghost POSE over a solid background the user
   *  picks. The whole override is `pose` + `bg`: the pose names one of the
   *  hand-drawn silhouettes (`lib/avatarPoses.ts`), `bg` is a `#rrggbb` painted
   *  behind it. No traits, no reactions — the pose is the whole face, and it is
   *  how new crews are built; it does still play the ghost's working body
   *  motion, which moves the pose without changing it. See `iconAvatarFrom`. */
  | { kind: 'icon'; pose: string; bg: string }

const TILE_RE = /^#[0-9a-f]{6}$/

/** Cap on a pack id, mirroring `MAX_PACK_ID_LEN` in `appearance_packs.py`. */
const MAX_PACK_ID_LEN = 64

/**
 * Letters, digits, dash and underscore — the backend's own rule (`safe_pack_id`:
 * `c.isalnum() or c in "-_"`), and `isalnum()` is UNICODE-aware. `\p{L}` and
 * `\p{N}` are what it accepts, so `auróra` and `아우로라` are legal ids that the
 * importer really does install. An ASCII-only class read such a record as "no
 * override", and the first unrelated save then wrote `{}` over it — the exact
 * data loss this component's pack tier exists to stop.
 */
const PACK_ID_RE = /^[\p{L}\p{N}_-]+$/u

/**
 * Interpret a crew record's `avatar` field as an appearance-pack override.
 * Returns the pack id, or `null` when the field is absent, junk, another tier,
 * or names an id the library could not hold. Total for the same reason as
 * `ghostTraitsFrom`: roster rows carry the field untyped.
 *
 * A rejected id resolves to "no override", which renders the name-derived
 * ghost — the same thing an absent pack already shows.
 */
export function packAvatarFrom(avatar: unknown): { id: string } | null {
  if (!avatar || typeof avatar !== 'object') return null
  const a = avatar as Record<string, unknown>
  if (a.kind !== 'pack' || typeof a.id !== 'string') return null
  // Trimmed, because the backend trims before it stores or resolves: the pack it
  // holds for `" aurora "` is `aurora`, so that is the id the slot URL must name.
  const id = a.id.trim()
  // Code POINTS, not UTF-16 units, so an astral character counts as the one
  // character the backend counts it as.
  if (!id || [...id].length > MAX_PACK_ID_LEN || !PACK_ID_RE.test(id)) return null
  return { id }
}

/**
 * Interpret a crew record's `avatar` field as an ICON override — a shipped pose
 * over a solid background. Returns the resolved pose id and `#rrggbb`, or `null`
 * when the field is absent, junk, or another tier. Total for the same reason as
 * `ghostTraitsFrom`: roster rows carry the field untyped.
 *
 * The pose and colour are returned RAW, exactly as stored — resolution to a
 * drawable pose / legal colour happens only at RENDER (`poseDataUri`, which
 * resolves internally). Returning the raw value is load-bearing for
 * forward-compat: the editor seeds its draft from this reader and an unrelated
 * save ships that draft back, so resolving here would rewrite a pose a newer
 * client wrote (`pose-99`) down to the default and permanently lose it on the
 * next model-change save — the exact wipe `_safe_avatar` keeps the raw pose to
 * avoid. A record whose `pose` is not a string at all is not an icon override
 * and returns null, so an unrelated save cannot read it as one.
 */
export function iconAvatarFrom(avatar: unknown): { pose: string; bg: string } | null {
  if (!avatar || typeof avatar !== 'object') return null
  const a = avatar as Record<string, unknown>
  if (a.kind !== 'icon' || typeof a.pose !== 'string' || !a.pose) return null
  return {
    // Raw, not resolved — see the forward-compat note above. `bg` falls back to
    // the default only when absent/non-string (a record with no colour), which
    // is a real "no colour stored" case, not a value being rewritten; a present
    // string rides through verbatim and `poseDataUri` pins it at render.
    pose: a.pose,
    bg: typeof a.bg === 'string' && a.bg ? a.bg : DEFAULT_POSE_BG,
  }
}

/**
 * Interpret a crew record's `avatar` field as an uploaded-picture override.
 * Returns the image descriptor, or `null` when the field is absent, junk, or
 * a ghost override. Total for the same reason as `ghostTraitsFrom`: roster
 * rows carry the field untyped.
 */
export function imageAvatarFrom(
  avatar: unknown,
): { v?: number; pendingData?: string } | null {
  if (!avatar || typeof avatar !== 'object') return null
  const a = avatar as Record<string, unknown>
  if (a.kind !== 'image') return null
  return {
    v: typeof a.v === 'number' ? a.v : undefined,
    pendingData: typeof a.pendingData === 'string' ? a.pendingData : undefined,
  }
}

/**
 * Interpret a crew record's `avatar` field. Returns the PINNED traits, or
 * `null` for "no pinned face" (absent, `{}`, junk, or a ghost override that
 * carries only reactions — the backend collapses junk to `{}`, but this stays
 * total because MembersPage rows carry the field untyped). Null is the answer
 * a caller needs: it distinguishes "this crew chose a face" from "use the
 * name-derived one", which is what the editor's dirty check and this
 * component's cache both key on. Resolving null to the seeded face is the
 * RENDERER's job, one function down.
 *
 * Unknown trait options are kept verbatim: `compose` resolves them to "absent"
 * (`EYES[k] ?? ''`), which is the same forgiveness the backend applies, so an
 * old client renders a face saved by a newer vocabulary without crashing.
 */
export function ghostTraitsFrom(avatar: unknown): KiroGhostTraits | null {
  if (!avatar || typeof avatar !== 'object') return null
  const a = avatar as Record<string, unknown>
  if (a.kind !== 'ghost' || !a.traits || typeof a.traits !== 'object') return null
  const t = a.traits as Record<string, unknown>
  const s = (k: string) => (typeof t[k] === 'string' ? (t[k] as string) : '')
  const tile = s('tile')
  return {
    eyes: s('eyes'),
    brows: s('brows'),
    mouth: s('mouth'),
    accessory: s('accessory'),
    prop: s('prop'),
    blush: !!t.blush,
    flip: !!t.flip,
    // The tile is interpolated into SVG markup, so anything but a hex color
    // falls back to the brand tile rather than reaching the string template.
    tile: TILE_RE.test(tile) ? tile : BRAND_PURPLE,
  }
}

/**
 * Does this record wear a customized face? The SAME coercion the renderer
 * applies, so "default" here means exactly "the name-derived ghost renders".
 * Callers must not test the raw field: the backend stores `{}` for no
 * override, and `{}` is truthy.
 */
export function hasAvatarOverride(avatar: unknown): boolean {
  return (
    ghostTraitsFrom(avatar) !== null ||
    imageAvatarFrom(avatar) !== null ||
    packAvatarFrom(avatar) !== null ||
    iconAvatarFrom(avatar) !== null
  )
}

/**
 * The stored `avatar` value when NO reader here claims it — a tier a newer
 * client wrote, or a pack id this build cannot parse — and `null` otherwise
 * (including for `{}`, which already means "no override").
 *
 * This is what lets a save PRESERVE a record it does not understand. The crew
 * editor's payload is `draft ?? {}`, so an unrecognised record is erased by the
 * first unrelated edit — and that wipe is a property of the enumeration, not of
 * any one tier: adding a third reader would only leave the fourth tier to be
 * broken the same way. Carrying the raw value through retires the whole class.
 */
export function unclaimedAvatarFrom(avatar: unknown): Record<string, unknown> | null {
  if (!avatar || typeof avatar !== 'object' || Array.isArray(avatar)) return null
  const raw = avatar as Record<string, unknown>
  if (!Object.keys(raw).length) return null
  // The KIND is the discriminator, not which keys happen to parse. A record
  // that NAMES a tier no reader above claimed describes a face this build
  // cannot reproduce, and that is true whether the tier is one a newer client
  // invented (`hologram`) or one of ours carrying a payload we reject (a pack
  // id past the id rule). It has to be decided here rather than left to the
  // three readers: a reader asked only whether it can see a reaction map would
  // answer "mine" about `{kind:'hologram', sounds:{done:'chime'}}` on the
  // strength of the chime, the record would read as understood, and the
  // hologram would be dropped by the next unrelated save — the very wipe the
  // passthrough exists to retire, surviving for every unknown tier that
  // happens to carry a reaction. The reaction readers are ghost-gated now, so
  // they cannot make that mistake either, and the kind check keeps holding the
  // class shut for a tier that carries no reaction at all.
  //
  // `ghost` is the one named kind that does not count as a tier claim: with no
  // pinned traits it IS the name-derived default every reader agrees on, so
  // `{kind:'ghost', sounds:{…}}` is a fully-understood reactions-on-default
  // record and must keep falling through to the readers below.
  const kind = typeof raw.kind === 'string' ? raw.kind.trim() : ''
  if (kind && kind !== 'ghost' && !hasAvatarOverride(avatar)) return raw
  if (hasAvatarOverride(avatar) || motionsFrom(avatar) || soundsFrom(avatar)) return null
  return raw
}

/**
 * Generated data URIs for NAME-SEEDED avatars only, keyed by seed + working
 * intensity + reaction (NUL-joined so the parts cannot collide with a seed
 * containing the tier word). Module-level rather than per-component so a crew's
 * avatar is generated once per session even though it is rendered in both the
 * roster card and the editor panel; a crew has at most five entries (still,
 * subtle, full, and one reaction per reacting state). Pinned-trait faces are
 * deliberately NOT cached here: the builder generates a fresh trait combination
 * on every picker click, so a trait-keyed entry would accumulate one encoded
 * SVG per click for the life of the tab. The component's own useMemo covers the
 * pinned path.
 *
 * The reaction is safe to key on for the seeded path because it comes off the
 * record rather than off a picker: a crew's own motion names are fixed, so the
 * entry count is bounded by the states, not by clicks.
 */
const CACHE = new Map<string, string>()

/**
 * The name-derived traits per seed. Deriving them runs a full DiceBear draw,
 * and the expression path needs them on every render of an unpinned crew that
 * is reacting, so the draw is done once per seed. A COPY is handed out: the
 * builder spreads what it gets, and one caller mutating a shared record would
 * silently change every other crew card drawn from the same seed.
 */
const SEEDED_TRAITS = new Map<string, KiroGhostTraits>()

/** Test seam: no image or traits drawn yet, as at load. */
function __resetAvatarCachesForTests(): void {
  CACHE.clear()
  SEEDED_TRAITS.clear()
}
registerModuleStateReset(__resetAvatarCachesForTests)

export interface CrewAvatarProps {
  /** Crew name — the identity of the image when no override is pinned. */
  seed: string
  /**
   * The crew record's `avatar` field, verbatim. Accepted untyped because some
   * surfaces (member roster rows) carry the backend dataclass loosely; the
   * coercion lives here so call sites stay one-liners.
   */
  avatar?: unknown
  /** Rendered edge length in px. */
  size?: number
  /**
   * Which reaction to render. `idle` (the default) is the resting face.
   * `working` animates through the eye-bound working variant; `done` and
   * `error` play the ghost's built-in motion for that state.
   */
  state?: AvatarFaceState
  /** Animate the ghost as "at work". `subtle` for dense lists, `full` for a
   *  single-avatar surface. Identity is untouched — the working variant only
   *  moves what the face drew — so omitting it is a lossless still frame.
   *
   *  Kept alongside `state` for back-compat: set on its own it MEANS
   *  `state: 'working'`, and alongside `state` it only chooses the intensity
   *  of the working animation. */
  working?: WorkingIntensity
  /** Fired when served art fails to load — an uploaded picture, or a pack that
   *  cannot be read or draws nothing — before the seeded-ghost fallback renders.
   *  Surfaces the failure where a bare fallback would read as "saved fine": the
   *  editor shows an inline warning through it, naming which tier failed. */
  onImageError?: () => void
  className?: string
}

export default function CrewAvatar({
  seed,
  avatar,
  size = 40,
  state,
  working,
  onImageError,
  className = '',
}: CrewAvatarProps) {
  const traits = useMemo(() => ghostTraitsFrom(avatar), [avatar])
  const image = useMemo(() => imageAvatarFrom(avatar), [avatar])
  const pack = useMemo(() => packAvatarFrom(avatar), [avatar])
  const icon = useMemo(() => iconAvatarFrom(avatar), [avatar])
  // An explicit `state` wins; a bare `working` is the older spelling of it.
  const shownState: AvatarFaceState = state ?? (working ? 'working' : 'idle')
  // The built-in pack IS the name-derived ghost, and its art ships in this
  // bundle rather than being served — so it takes the ghost path below and
  // fetches nothing. Every other pack is art this build cannot compose, drawn by
  // `PackAvatar`, which resolves the same fallback chain the slot route does, so
  // a pack that draws only `idle` still answers every state.
  const packId = pack && pack.id !== BUILTIN_PACK_ID ? pack.id : null
  // A reaction is the ghost's: `motionsFrom` is ghost-gated, and the tier guard
  // repeats that here so the DEFAULT motion cannot reach a served tier either —
  // the ghost drawn as a broken picture's fallback is a still face, not a crew
  // reporting a turn it never ran. An icon has no reaction layer either, so it
  // is excluded here too (its working motion is not a reaction — see the icon
  // branch below). Sounds are the other half of the reaction
  // layer and are deliberately NOT this component's business: they belong to
  // the state hook.
  const motions = useMemo(
    () => (image || packId || icon ? null : motionsFrom(avatar)),
    [avatar, image, packId, icon],
  )
  // Memo-stable so it cannot churn the src memo below.
  const reaction = useMemo(
    () => (image || packId || icon ? null : motionFor(motions, shownState)),
    [motions, shownState, image, packId, icon],
  )
  const intensity = shownState === 'working' ? (working ?? 'subtle') : undefined
  // An uploaded picture that fails to load (file deleted out-of-band, stale
  // record) falls back to the name-derived ghost rather than the browser's
  // broken-image glyph. Keyed by the src so a REPLACED picture gets a fresh
  // chance instead of inheriting the previous file's failure.
  const [failedSrc, setFailedSrc] = useState<string | null>(null)
  const src = useMemo(() => {
    // Pinned traits render fresh (see the CACHE comment); useMemo already
    // dedupes re-renders of one mounted instance. Intensity and reaction are
    // render parameters of the same compose() path, so a customized face
    // animates and reacts exactly like a seeded one.
    if (traits) return ghostDataUri(traits, intensity, reaction)
    const key = [seed, intensity ?? '', reaction ? `${reaction.state}:${reaction.name}` : ''].join(
      '\u0000',
    )
    const hit = CACHE.get(key)
    if (hit) return hit
    // A reaction resolves the seeded traits and composes them directly: the
    // DiceBear style takes the working intensity as an option, and giving it a
    // motion option too would make a render parameter look like a trait.
    //
    // The tile color is part of the style rather than a `backgroundColor` list,
    // so that it is drawn from the same seeded stream as every other trait.
    const uri = reaction
      ? ghostDataUri(seededTraits(seed), intensity, reaction)
      : createAvatar(STYLE, {
          seed,
          radius: GHOST_RADIUS_PCT,
          working: intensity,
        }).toDataUri()
    CACHE.set(key, uri)
    return uri
  }, [seed, traits, reaction, intensity])

  // The editor draft's not-yet-uploaded picture previews directly; a saved
  // one is served by the authenticated API (same-origin cookie auth), with
  // the upload stamp as the cache-buster so a replaced face shows up without
  // waiting out the browser cache.
  const imageSrc = image
    ? (image.pendingData ??
      `${agentPath(seed, '/avatar')}${image.v ? `?v=${image.v}` : ''}`)
    : null
  const ghost = (
    <img
      src={src}
      // Decorative: the crew name is always rendered as text next to it, so
      // announcing the avatar too would just repeat it.
      alt=""
      aria-hidden="true"
      width={size}
      height={size}
      style={{ width: size, height: size }}
      className={`shrink-0 rounded-full border border-border bg-bg-elevated ${className}`}
    />
  )

  // The ICON tier: a shipped pose over a solid background, composed locally into
  // a data URI exactly like a pinned-trait ghost — nothing is fetched, so there
  // is no load-failure path and no fallback to latch. It wins over the served
  // tiers because a record is only ever one kind; the readers are exclusive.
  //
  // It takes WORKING, not the reaction: a pose has no reaction layer (`motions`
  // is nulled for it above), but "at work" is body motion that only moves the
  // drawing, and a crew that is working must read as working on every tier
  // that composes its own art. The `working` intensity is the ghost's knob and
  // is not forwarded: a pose has one amplitude (`avatarPoses.ICON_WORKING`).
  // `done` / `error` with no reaction draw the still frame.
  //
  // The working icon is NOT an animated SVG. The tile is this element's own
  // background and stays still. Two still images, the silhouette and its eyes,
  // are moved by page CSS (`crewIconMotion.css`): the body chain moves both, and
  // the eyes add their own blink and glance, like the ghost tier. An animation
  // inside an image's SVG is re-rastered every frame, and iOS Safari re-rastered
  // it in pieces, so the head, the tail and one eye drew out of step. A still
  // raster moved by transforms is never repainted in parts.
  // Both icon branches paint the same tile behind the art, so the still frame
  // and the moving one match before the image has decoded.
  const iconTile = icon ? resolvePoseBg(icon.bg) : undefined
  if (icon && shownState === 'working') {
    return (
      <span
        aria-hidden="true"
        data-testid="crew-icon-motion"
        style={{
          ...iconMotionVars(),
          width: size,
          height: size,
          backgroundColor: iconTile,
        }}
        className={`crew-icon-motion shrink-0 rounded-full border border-border ${className}`}
      >
        <span className="crew-icon-fit">
          <span className="crew-icon-sway">
            <span className="crew-icon-bob">
              <span className="crew-icon-sq">
                <img src={poseBodyDataUri(icon.pose)} alt="" width={size} height={size} />
                <span className="crew-icon-eyes" data-testid="crew-icon-eyes">
                  <span className="crew-icon-look">
                    <span className="crew-icon-blink" style={poseEyeVars(icon.pose)}>
                      <img src={poseEyesDataUri(icon.pose)} alt="" width={size} height={size} />
                    </span>
                  </span>
                </span>
              </span>
            </span>
          </span>
        </span>
      </span>
    )
  }
  if (icon) {
    return (
      <img
        src={poseDataUri(icon.pose, icon.bg)}
        alt=""
        aria-hidden="true"
        width={size}
        height={size}
        style={{ width: size, height: size, backgroundColor: iconTile }}
        className={`shrink-0 rounded-full border border-border ${className}`}
      />
    )
  }

  // The pack tier. NOT latched the way the picture tier is: `PackAvatar` owns
  // the read, and a read that failed (a gateway blip) is refetched on the next
  // focus, reconnect or Library invalidation — but only while the component
  // that asked is still mounted to receive the answer. So the ghost goes IN as
  // the fallback and `PackAvatar` draws it in place; unmounting it here would
  // make every blip a ghost until the record names a different pack. A renderer
  // failure is reset inside `PackAvatar` when the id or the art changes, which
  // is the same fresh chance the picture tier's src key gives.
  if (packId) {
    return (
      <PackAvatar
        id={packId}
        state={shownState}
        size={size}
        className={className}
        onError={onImageError}
        fallback={ghost}
      />
    )
  }

  // A picture is art this component did not compose either, fetched from the
  // authenticated API and falling back to the seeded ghost when it does not
  // load. The two served tiers are exclusive, and a record carrying neither
  // leaves both null and takes the ghost path.
  if (imageSrc && failedSrc !== imageSrc) {
    return (
      <img
        src={imageSrc}
        alt=""
        aria-hidden="true"
        width={size}
        height={size}
        style={{ width: size, height: size }}
        onError={() => {
          setFailedSrc(imageSrc)
          onImageError?.()
        }}
        // object-cover: the client crops square before upload, but an old or
        // hand-placed file may not be — cover keeps the tile's rhythm either way.
        className={`shrink-0 rounded-full border border-border bg-bg-elevated object-cover ${className}`}
      />
    )
  }

  return ghost
}

/**
 * The element that draws an avatar's frame (its border and round corner) inside
 * `host`. A working icon draws its frame on the motion root, and the image inside
 * it has none; every other tier draws it on its one image. The root is listed
 * first because `querySelector` returns the first match in document order.
 */
export function avatarFrameIn(host: ParentNode): HTMLElement | null {
  return host.querySelector<HTMLElement>('[data-testid="crew-icon-motion"], img')
}

/** The name-derived traits for a seed — the builder's pre-fill, its "reset to
 *  default" preview, and the base an expression overlays when the crew pinned
 *  no face of its own. Same draw the roster made, read back out. */
export function seededTraits(seed: string): KiroGhostTraits {
  const hit = SEEDED_TRAITS.get(seed)
  if (hit) return { ...hit }
  const extra = createAvatar(STYLE, { seed, radius: GHOST_RADIUS_PCT }).toJson().extra
  const drawn = ghostTraitsFrom({ kind: 'ghost', traits: extra }) as KiroGhostTraits
  SEEDED_TRAITS.set(seed, drawn)
  return { ...drawn }
}
