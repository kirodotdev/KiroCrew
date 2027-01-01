import { useState, useEffect, useLayoutEffect, useCallback, useContext, useRef } from 'react'
import { OverlayPortal, useLocalCrewHidden } from './overlayRoot'
import { useNavigate } from 'react-router-dom'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { ArrowRight, Check, Monitor, Sun, Moon } from 'lucide-react'
import { useTheme, type ModePreference, type ColorTheme } from '../hooks/useTheme'
import { useThemeSheetsPrewarm } from '../hooks/themeSheetsPrewarm'
import { GhostWithArm } from '../assets/onboarding/GhostIcons'
import { Btn, SendBtn } from './ui'
import { SettingsToggle } from './settings'
import { useLiquidGlass } from '../hooks/useLiquidGlass'
import { LIQUID_GLASS_STORAGE_KEY, liquidGlassSeeded, markLiquidGlassSeeded } from '../utils/liquidGlass'
import { LookPreview } from './LookPreview'
import ErrorNotice from './ErrorNotice'
import { useGuardedLeave, useIsCurrentUrl } from './NavigationLeaveGuard'
import OnboardingChapterShell, { OnboardingShellContext } from './OnboardingChapterShell'
import { apiErrorCode, CONFIG_UNREADABLE_CODE, configUnreadableAnswersMessage, saveFailureText } from '../api/apiError'
import { api, type KasBundleStatus } from '../api/client'
import { capRoleOther, clampRoleOther } from '../lib/userProfile'
import { ROLE_SLUGS, TECH_SLUGS } from '../lib/profileOptions'
import {
  safeGetItem, safeGetSessionItem, safeRemoveItem, safeRemoveSessionItem, safeSetItem, safeSetSessionItem,
} from '../utils/safeStorage'

import { i18nT } from '../i18n/t'
import { joinSentences } from '../i18n/format'
import { useDocumentImeLatch, useImeGuard } from '../hooks/useImeGuard'
import { ESCAPE_PRIORITY, useEscapeLayer } from '../hooks/useEscapeLayer'
import { escapeFromAnotherDialog } from './chat-input/escapeOwners'
import { RadioChipGroup, radioChip } from './RadioChipGroup'
import { builtInEngineOn } from './FirstRunSignInHold'
import { useScrollEdgesY } from '../hooks/useScrollEdges'
/**
 * First-run onboarding flow (5 steps) — the Customize chapter plus the feature
 * tour. It is the LAST of the two first-run chapters: Import setup runs first,
 * then this.
 *   1. Pick your look   — centered modal, reuses the real theme picker.
 *   2. About you        — centered modal: role + technical comfort. Persisted
 *                         to dashboard.user_role / dashboard.user_technical_level
 *                         and injected into the agent prompt ([USER PROFILE]
 *                         block in context.py) so responses match the user's
 *                         background. Also editable in Settings > General.
 *   3. Schedule intro   — popover anchored to the Schedule nav item.
 *   4. Apps intro       — popover anchored to the App Store nav item.
 *   5. Sessions intro   — popover anchored to the Chat nav item, and the end of
 *                         first-run: its primary reads "Done" and finishes.
 *
 * Triggers:
 *   - First launch: App passes `initialOpen` (from the un-onboarded state).
 *   - Manual: the `/onboarding` slash command dispatches a global
 *     `mc-start-onboarding` event, which reopens the flow anytime.
 *
 * Theming for steps 2-5 is automatic: picking a theme in step 1 calls the
 * real `setColorTheme` / `setTheme`, which re-skins the whole app (including
 * these popovers) live via CSS custom properties.
 *
 * Every step except the last tour popover has a Skip that dismisses the flow and
 * marks the user onboarded. Skipping still persists any profile answers already
 * selected — the user gave the information; losing it on Skip would be
 * surprising.
 */

interface PopStep {
  navId: string
  route: string
}

// Steps 3-5 anchor to real left-rail nav items (see `data-onboarding-nav`
// on <NavItem> in shell/nav/navRow.tsx). The client's Sessions surface is the Chat rail
// item (navId 'chat').
/** The edge fades on the step 3-5 text box: MORE_BELOW_MASK's shape (0.35
 *  floor) with a 32px ramp instead of 20px, so the whole line at the cut dims.
 *  Every ramp is held to 40% of the box: a short box (Zoom Level 200% on a
 *  small phone) keeps its fade, the only sign that the text scrolls, and still
 *  shows clear text above it. The top fade shows once the reader has scrolled,
 *  so a cut first line does not read as the start of the text. */
const POP_TEXT_MASK_BELOW =
  '[mask-image:linear-gradient(to_bottom,black_calc(100%-min(32px,40%)),color-mix(in_srgb,black_35%,transparent))] [-webkit-mask-image:linear-gradient(to_bottom,black_calc(100%-min(32px,40%)),color-mix(in_srgb,black_35%,transparent))]'
const POP_TEXT_MASK_ABOVE =
  '[mask-image:linear-gradient(to_bottom,color-mix(in_srgb,black_35%,transparent),black_min(32px,40%))] [-webkit-mask-image:linear-gradient(to_bottom,color-mix(in_srgb,black_35%,transparent),black_min(32px,40%))]'
// Both edges at once: each ramp is held to 40% of the box, so a short box keeps
// a band of full-opacity text between the two fades.
/** The card's height outside its text box (padding, border, action row) before
 *  the first measure. */
const POP_CHROME_FALLBACK_PX = 150
/** The margin the card keeps from the visible page's edges. */
const POP_MARGIN_PX = 12
/** Body lines the card must show without scrolling beside its target. */
const POP_MIN_BODY_LINES = 3
/** The bottom fade's full ramp (the masks below cap it at 32px). */
const POP_FADE_PX = 32
const POP_TEXT_MASK_BOTH =
  '[mask-image:linear-gradient(to_bottom,color-mix(in_srgb,black_35%,transparent),black_min(32px,40%),black_calc(100%-min(32px,40%)),color-mix(in_srgb,black_35%,transparent))] [-webkit-mask-image:linear-gradient(to_bottom,color-mix(in_srgb,black_35%,transparent),black_min(32px,40%),black_calc(100%-min(32px,40%)),color-mix(in_srgb,black_35%,transparent))]'

const POPS: Record<number, PopStep> = {
  3: { navId: 'schedule', route: '/schedule' },
  4: { navId: 'apps', route: '/apps' },
  5: { navId: 'chat', route: '/chat' },
}

/**
 * Catalog KEYS for the step 3-5 popover copy, keyed by step number.
 *
 * Held apart from `POPS` and as flat `Record`s of full literal keys, indexed
 * inline at the `i18nT()` call, because that is the only shape
 * `scripts/check-i18n-keys.mjs` can resolve statically — nested inside `POPS` and
 * read as `i18nT(pop.titleKey)` the gate cannot see the key at all, and a key it
 * cannot resolve is a key it cannot verify exists. Keys rather than strings
 * because these tables are built at module load, where an `i18nT()` call would
 * freeze the boot language; the lookup runs during render.
 *
 * Keyed by `navId` rather than by step number: the gate refuses an object whose
 * property names are numeric literals (`resolveObjectLiteral` accepts only
 * identifier / string names), and the surface a popover describes is the stable
 * thing about it — inserting a step should not renumber its copy.
 */
const POP_TITLE_KEY: Record<string, string> = {
  schedule: 'components.onboardingFlow.pop_schedule_title',
  apps: 'components.onboardingFlow.pop_apps_title',
  chat: 'components.onboardingFlow.pop_chat_title',
}
const POP_BODY_KEY: Record<string, string> = {
  schedule: 'components.onboardingFlow.pop_schedule_body',
  apps: 'components.onboardingFlow.pop_apps_body',
  chat: 'components.onboardingFlow.pop_chat_body',
}

/** Catalog key for each button of the look step's mode switch. Scheduled is
 *  offered in Settings only: it needs two times, which first run does not ask for. */
const MODE_LABEL_KEYS: Record<Exclude<ModePreference, 'schedule'>, string> = {
  system: 'components.onboardingFlow.mode_system',
  light: 'components.onboardingFlow.mode_light',
  dark: 'components.onboardingFlow.mode_dark',
}

// Steps 1-2 are the centered Customize modals; 3-5 are the anchored tour
// popovers. Popovers 3-4 show "Next"; popover 5 is the last step of first-run,
// so it shows "Done", drops its Skip, and finishes the flow.
const LAST_STEP = 5

/**
 * The step a first-run tour has reached, kept in the browser so a reload
 * resumes it. `mc-onboarded` is written only when the tour ends, so without
 * this a reload anywhere in steps 2-5 reopened the flow at step 1 and the user
 * met "Pick your look" again on every reload until they reached "Done".
 * Kept twice: in sessionStorage, so a reload returns to this tab's own step
 * whatever another tab does, and in localStorage for a tab that has none yet.
 * Removed when the flow ends and whenever the user becomes onboarded by any
 * path; ignored once `mc-onboarded` is set, so a
 * `/onboarding` replay never resumes a stale step.
 */
const TOUR_STEP_KEY = 'mc-onboarding-step'

function alreadyOnboarded(): boolean {
  return safeGetItem('mc-onboarded') !== null
}

function resumedStep(): number {
  if (alreadyOnboarded()) return 1
  const saved = Number(safeGetSessionItem(TOUR_STEP_KEY) ?? safeGetItem(TOUR_STEP_KEY))
  return Number.isInteger(saved) && saved >= 1 && saved <= LAST_STEP ? saved : 1
}

/**
 * The step-2 answers picked on first run but not saved to config yet, kept so a
 * reload that resumes step 2 also brings back what was selected there. In
 * sessionStorage: a reload keeps it, and no other tab can overwrite or remove
 * this tab's answers. Holds only the fields the user changed, so the saved
 * config still fills the others. Removed once the answers are saved and
 * wherever the step is.
 */
const PROFILE_DRAFT_KEY = 'mc-onboarding-profile'

interface ProfileDraft { role?: string; other?: string; tech?: string }

function readProfileDraft(): ProfileDraft {
  if (alreadyOnboarded()) return {}
  try {
    const saved = JSON.parse(safeGetSessionItem(PROFILE_DRAFT_KEY) ?? '{}') as Record<string, unknown> | null
    const draft: ProfileDraft = {}
    const role = ROLE_SLUGS.find(slug => slug === saved?.role)
    const tech = TECH_SLUGS.find(slug => slug === saved?.tech)
    if (role) draft.role = role
    if (tech) draft.tech = tech
    if (typeof saved?.other === 'string') draft.other = capRoleOther(saved.other)
    return draft
  } catch {
    return {}
  }
}

/** Whether this tab holds step-2 answers that were not saved yet: finishing first run would drop them. */
export const hasUnsavedProfile = () => Object.keys(readProfileDraft()).length > 0

/** Forget where the first run was: its step and its unsaved answers. */
function clearTourProgress(): void {
  safeRemoveItem(TOUR_STEP_KEY)
  safeRemoveSessionItem(TOUR_STEP_KEY)
  safeRemoveSessionItem(PROFILE_DRAFT_KEY)
}

// Step-2 profile options. Values are the slugs accepted by the
// dashboard.user_role / dashboard.user_technical_level enums in the config
// PATCH allowlist (handlers/core.py) and mapped to prompt descriptions in
// context.py — keep all three in sync.
const ROLE_OPTIONS: ReadonlyArray<{ value: string }> = ROLE_SLUGS.map(value => ({ value }))
const TECH_OPTIONS: ReadonlyArray<{ value: string }> = TECH_SLUGS.map(value => ({ value }))

/**
 * Catalog KEY for each chip's visible text, keyed by the enum slug above. Flat
 * and indexed inline at the `i18nT()` call for the same static-resolution reason
 * as `POP_TITLE_KEY`; the slug in `value` is persisted config and stays verbatim.
 */
const ROLE_LABEL_KEY: Record<string, string> = {
  developer: 'components.onboardingFlow.role_developer',
  designer: 'components.onboardingFlow.role_designer',
  'product-manager': 'components.onboardingFlow.role_product_manager',
  'data-ml': 'components.onboardingFlow.role_data_ml',
  'it-ops': 'components.onboardingFlow.role_it_ops',
  other: 'components.onboardingFlow.role_other',
}
const TECH_LABEL_KEY: Record<string, string> = {
  codes: 'components.onboardingFlow.tech_codes',
  'somewhat-technical': 'components.onboardingFlow.tech_somewhat',
  'non-technical': 'components.onboardingFlow.tech_non_technical',
}

type ProfileConfig = {
  dashboard?: { user_role?: string; user_role_other?: string; user_technical_level?: string }
}

const RING_SHADOW = '0 20px 50px rgba(0,0,0,.42), 0 0 0 4px var(--accent-subtle)'
// 20% opacity tint of the active theme accent — used for selected states.
const ACCENT_20 = 'color-mix(in srgb, var(--accent) 20%, transparent)'


/**
 * The same Translucent panels switch as Settings -> Display -> View
 * (`useLiquidGlass`, browser-local `mc-liquid-glass`): the glass/solid choice
 * is part of "the look", so it is offered where the mode and the theme are,
 * and flipping it re-skins the app (and the preview beside it) live.
 *
 * Its own component, mounted only while step 1 is on screen, for two reasons
 * that both come from `OnboardingFlow` staying mounted for the whole life of
 * the dashboard (`shell/boot/firstRun.tsx` keeps it so `/onboarding` can
 * reopen it): `useLiquidGlass` reads the store once at mount, so a hook living
 * in the always-mounted parent would show a stale state on a reopen after the
 * user changed the setting in Settings; and the fresh-install seed below must
 * run only when the first-run step actually opens, never on every dashboard
 * boot. `anchor={false}`: a copy of the Settings row, so a deep link to the
 * setting still lands on the panel's row.
 */
function TranslucentPanelsRow({ seedOnForFreshInstall }: {
  /** True on the first-run tour (`initialOpen`), false on a `/onboarding`
   *  reopen. Off is stored as the ABSENT key (`utils/liquidGlass.ts`), so an
   *  absent key alone cannot tell a fresh install from a user who turned the
   *  glass off: only the first-run step may read it as "never chosen", and
   *  only ONCE per browser -- `LIQUID_GLASS_SEEDED_KEY` records that the
   *  default was offered, so a user who turns it off and then comes Back from
   *  step 2 or reloads before finishing the tour finds it still off. */
  seedOnForFreshInstall: boolean
}) {
  const { liquidGlass, setLiquidGlass } = useLiquidGlass()
  useEffect(() => {
    if (!seedOnForFreshInstall || liquidGlassSeeded()) return
    // A user who finished onboarding on a build before the marker existed has
    // no marker and may have the glass off (absent key); a `/onboarding` replay
    // routes through the import chapter and re-opens this step with
    // `initialOpen`, which alone cannot tell them from a fresh install. Their
    // onboarded flag can.
    let onboarded = false
    try { onboarded = localStorage.getItem('mc-onboarded') !== null } catch { /* blocked store */ }
    if (onboarded) return
    markLiquidGlassSeeded()
    let absent = false
    try { absent = localStorage.getItem(LIQUID_GLASS_STORAGE_KEY) === null } catch { /* blocked store: leave as is */ }
    if (absent) setLiquidGlass(true)
  }, [seedOnForFreshInstall, setLiquidGlass])
  return (
    <div className="mt-2.5 rounded-[10px] border border-border px-3">
      <SettingsToggle
        anchor={false}
        label={i18nT('pages.settings.displayPanel.translucent_panels')}
        // One sentence: the Settings row's full description runs five lines
        // beside the preview, and the preview carries the rest here.
        description={i18nT('components.onboardingFlow.translucent_panels_short_desc')}
        checked={liquidGlass}
        onChange={setLiquidGlass}
      />
    </div>
  )
}

export default function OnboardingFlow({
  initialOpen,
  onComplete,
  onSkipAll,
}: {
  initialOpen: boolean
  onComplete: () => void
  // Abandoning the tour early — "Skip all", a popover's "Skip", or Escape. Kept
  // apart from onComplete so a host can tell the two exits apart. Falls back to
  // onComplete when the host does not distinguish the two.
  onSkipAll?: () => void
}) {
  const ime = useImeGuard()
  const navigate = useNavigate()
  const guardedLeave = useGuardedLeave()
  const isCurrentUrl = useIsCurrentUrl()
  const {
    colorTheme,
    setColorTheme,
    allThemes,
    preference: modePref,
    setTheme: setModePref,
    onboarded,
    prewarmThemeSheets,
  } = useTheme()
  const [open, setOpen] = useState(initialOpen)
  const [step, setStep] = useState(() => (initialOpen ? resumedStep() : 1))
  // Step 1 is the look picker: ready the installed packs once it is idle.
  useThemeSheetsPrewarm(open && step === 1 ? prewarmThemeSheets : undefined)
  // The gateway's word, the one the chat's sign-in prompt reads, read only for the
  // tour's last card: "your agent is ready" is untrue while it says a new chat
  // would fail for lack of a Kiro sign-in.
  const kasBundle = useQuery<KasBundleStatus>({
    queryKey: ['kas-bundle'],
    queryFn: () => api.kasBundleStatus(),
    enabled: POPS[step]?.navId === 'chat',
    retry: false,
    // Stale at once, so reaching the card refetches past an answer cached earlier.
    staleTime: 0,
  })
  const kiroSignInNeeded = kasBundle.data?.chat_needs_sign_in === true
  const [coords, setCoords] = useState<{ left: number; top: number } | null>(null)
  // The step 3-5 text box scrolls on a short screen, and its scrollbar hides at
  // rest: a fade at its bottom edge says there is more to read. Remeasured
  // after every render on purpose: the step, the sign-in state and the policy
  // copy all swap its text, and the capped box itself never changes size.
  const [attachPopText, popTextEdges, remeasurePopText] = useScrollEdgesY<HTMLDivElement>()
  useEffect(remeasurePopText)
  const popTextOverflows = popTextEdges.top || popTextEdges.bottom
  // The text box's cap comes from the card itself: the card's height less the
  // text box's is what the padding and the action row take. Measured after each
  // render; it does not depend on the cap, so setting it cannot loop.
  //
  // Beside its target the card has the room below the target's top. When that
  // room cannot show the heading and three full body lines (or the whole body,
  // if shorter), the card stops fitting beside the target: it takes the visible
  // page's full height from the top (`popFull`), may cover the target, and drops
  // the mascot and the progress dots. The test uses the anchored top, the
  // heading's height, the body's line height and the padding and action row
  // measured in the anchored layout, none of which the full layout changes, so
  // the choice cannot flip back and forth.
  const popCardRef = useRef<HTMLDivElement>(null)
  const [popChrome, setPopChrome] = useState<number | null>(null)
  const [popFull, setPopFull] = useState(false)
  const anchoredChrome = useRef<number | null>(null)
  const anchoredTop = coords?.top ?? null
  const measurePopCard = useCallback(() => {
    const card = popCardRef.current
    const text = card?.querySelector<HTMLElement>('[data-testid="onboarding-pop-text"]')
    if (!card || !text) return
    const chrome = Math.ceil(card.offsetHeight - text.offsetHeight)
    if (chrome > 0) setPopChrome(prev => (prev === chrome ? prev : chrome))
    if (chrome > 0 && !popFull) anchoredChrome.current = chrome
    const heading = text.querySelector('h3')
    const body = text.querySelector('p')
    if (!heading || !body || anchoredTop === null || chrome <= 0) return
    const bodyStyle = getComputedStyle(body)
    const line = parseFloat(bodyStyle.lineHeight) || 21
    const lines = Math.ceil(POP_MIN_BODY_LINES * line)
    const bodyHeight = body.scrollHeight || Infinity
    // A longer body scrolls, and its bottom fade dims the last line shown: count it.
    const need = heading.offsetHeight + (parseFloat(bodyStyle.marginTop) || 0)
      + Math.min(bodyHeight, lines) + (bodyHeight > lines ? POP_FADE_PX : 0)
    const room = window.innerHeight - anchoredTop - POP_MARGIN_PX - (anchoredChrome.current ?? chrome)
    const full = heading.offsetHeight > 0 && room < need
    setPopFull(prev => (prev === full ? prev : full))
  }, [anchoredTop, popFull])
  // A new step or target position decides again from the anchored layout: the
  // last step's chrome (say a Skip row that wrapped) must not keep this one full.
  useLayoutEffect(() => {
    anchoredChrome.current = null
    setPopFull(false)
  }, [step, anchoredTop])
  useLayoutEffect(measurePopCard)
  // The focus trap queries the dialog element. Inside a persistent shell host
  // the dialog is host-owned, so use its ref; standalone we own it locally.
  const shellHost = useContext(OnboardingShellContext)
  const localDialogRef = useRef<HTMLDivElement>(null)
  const dialogRef = shellHost?.dialogRef ?? localDialogRef
  // Which dialog step already received its initial focus (see the trap effect).
  // Reset on close so reopening focuses again.
  const initialFocusKeyRef = useRef('')
  // True while this open came from first run (`initialOpen`), false for a
  // `/onboarding` replay: only first run saves its step for a reload.
  const firstRunTour = useRef(false)
  // Shared IME latch for the modal-step Tab trap below (steps 1-2 only, like
  // the trap itself): a Tab that lands during an IME composition (or its
  // post-`compositionend` window) is choosing a candidate, not leaving the
  // field, so the trap must decline it instead of yanking focus and aborting
  // the composition (`useDialogFocusTrap` is the reference consumer of the
  // same seam).
  const imeLatch = useDocumentImeLatch(open && step <= 2)

  // ── Step-2 profile state ──────────────────────────────────────────────────
  const [role, setRole] = useState('')
  // Free text behind "Other". Kept in state even while another chip is
  // selected, so toggling away and back does not lose what the user typed —
  // but only PERSISTED while role === 'other' (see persistProfile).
  const [roleOther, setRoleOther] = useState('')
  const roleOtherRef = useRef<HTMLInputElement>(null)
  const [techLevel, setTechLevel] = useState('')
  const [savingProfile, setSavingProfile] = useState(false)
  const [profileSaveError, setProfileSaveError] = useState(false)
  // The first refusal of the last failed save: its code picks the notice's
  // sentence (a config.json that does not parse says so and links the note).
  const profileSaveFailure = useRef<unknown>(null)
  // Armed after a dismissal-save fails; the next Skip/Escape discards
  // explicitly. Reset on reopen and on any successful save.
  const skipDiscardArmed = useRef(false)
  // The fields the user changed, before a reload or since: the server-seed
  // effect leaves these alone and fills the others.
  const editedProfile = useRef<ProfileDraft>({})
  // The saved answers, so persistProfile can skip unchanged fields (no config
  // churn / SEL noise).
  const initialProfile = useRef<{ role: string; other: string; tech: string }>({
    role: '',
    other: '',
    tech: '',
  })

  const qc = useQueryClient()
  // Preselect previously saved answers (matters for `/onboarding` replays).
  // Shares the app-wide config query; on true first-run it resolves to ''.
  const { data: cfgData, dataUpdatedAt, isError } = useQuery<ProfileConfig>({
    queryKey: ['kirocrewConfig'],
    queryFn: () => api.kirocrewConfig(),
    enabled: open,
    staleTime: 60_000,
  })
  useEffect(() => {
    if (!open || !cfgData) return
    const edited = editedProfile.current
    // The baseline follows every read, a changed field's too: Continue or Skip
    // must compare the pick with what is saved now, not when it was made.
    const saved = {
      role: cfgData.dashboard?.user_role ?? '',
      other: cfgData.dashboard?.user_role_other ?? '',
      tech: cfgData.dashboard?.user_technical_level ?? '',
    }
    initialProfile.current = saved
    if (edited.role === undefined) setRole(saved.role)
    if (edited.other === undefined) setRoleOther(saved.other)
    if (edited.tech === undefined) setTechLevel(saved.tech)
    // dataUpdatedAt: a read equal to the last one keeps cfgData's identity.
  }, [open, cfgData, dataUpdatedAt])

  // Keep only these edits; every other field shows its last known saved answer.
  const keepOnlyEdits = useCallback((edits: ProfileDraft) => {
    editedProfile.current = edits
    setRole(edits.role ?? initialProfile.current.role)
    setRoleOther(edits.other ?? initialProfile.current.other)
    setTechLevel(edits.tech ?? initialProfile.current.tech)
  }, [])

  // Every step-2 edit goes through here, so none can miss the reload draft.
  const editProfile = (change: ProfileDraft) => {
    editedProfile.current = { ...editedProfile.current, ...change }
    if (change.role !== undefined) setRole(change.role)
    if (change.other !== undefined) setRoleOther(change.other)
    if (change.tech !== undefined) setTechLevel(change.tech)
    if (firstRunTour.current && !alreadyOnboarded()) {
      safeSetSessionItem(PROFILE_DRAFT_KEY, JSON.stringify({ ...readProfileDraft(), ...change }))
    }
  }

  // Picking "Other" reveals an input the user must reach; focusing it turns the
  // reveal into a continuation of the same gesture instead of a second hunt for
  // the field. Runs on the transition INTO 'other' only, so re-renders from
  // typing don't steal the caret back to the start.
  useEffect(() => {
    if (step === 2 && role === 'other') roleOtherRef.current?.focus()
  }, [step, role])

  // Persist changed profile answers. Returns true when every changed field
  // was written. The baseline (initialProfile) advances PER FIELD and only
  // after its PATCH resolves — a failed write is never treated as persisted
  // (GPT review finding), so a retry re-attempts exactly the failed fields.
  // Step-2 Next awaits this and blocks on failure; finish() calls it
  // best-effort so Skip/Escape never trap the user in the modal.
  const persistProfile = useCallback(async (): Promise<boolean> => {
    const cur = initialProfile.current
    const jobs: Array<{ key: 'role' | 'other' | 'tech'; value: string; p: Promise<unknown> }> = []
    if (role !== cur.role) {
      jobs.push({ key: 'role', value: role, p: api.patchConfig('dashboard.user_role', role) })
    }
    // Persisted whenever it changed, INDEPENDENTLY of which chip is selected.
    // Deliberately not cleared when the user picks a real role: clearing means
    // a second PATCH that can succeed while the role PATCH fails, which would
    // leave the server holding `user_role=other` with its description deleted —
    // the answer silently thrown away. The value is inert instead: context.py
    // reads it ONLY while `user_role == 'other'` (see `_role_description`), so
    // a retained value can never contradict the picked role, and toggling back
    // to "Other" restores what the user typed.
    const otherValue = clampRoleOther(roleOther)
    // Text the user emptied is sent even when it equals the baseline: a blank
    // baseline can also mean the saved text is not known.
    const emptied = otherValue === '' && editedProfile.current.other !== undefined
    if (otherValue !== cur.other || emptied) {
      jobs.push({
        key: 'other',
        value: otherValue,
        p: api.patchConfig('dashboard.user_role_other', otherValue),
      })
    }
    if (techLevel !== cur.tech) {
      jobs.push({
        key: 'tech',
        value: techLevel,
        p: api.patchConfig('dashboard.user_technical_level', techLevel),
      })
    }
    if (jobs.length === 0) return true
    const results = await Promise.allSettled(jobs.map(j => j.p))
    let ok = true
    const unsaved: ProfileDraft = {}
    profileSaveFailure.current = null
    results.forEach((r, i) => {
      if (r.status === 'fulfilled') {
        initialProfile.current = { ...initialProfile.current, [jobs[i].key]: jobs[i].value }
      } else {
        if (ok) profileSaveFailure.current = r.reason
        ok = false
        // As typed: the PATCH value is trimmed, and the user may go on typing.
        unsaved[jobs[i].key] = jobs[i].key === 'other' ? roleOther : jobs[i].value
      }
    })
    // Only the failed fields are still unsaved: any other kept as an edit, or
    // left on screen, would hide or undo a newer config value read meanwhile.
    keepOnlyEdits(unsaved)
    if (!ok && firstRunTour.current && !alreadyOnboarded()) {
      safeSetSessionItem(PROFILE_DRAFT_KEY, JSON.stringify(unsaved))
    }
    // A first read still in flight predates the save: it must not fill the form.
    await qc.cancelQueries({ queryKey: ['kirocrewConfig'] })
    qc.invalidateQueries({ queryKey: ['kirocrewConfig'] })
    return ok
  }, [role, roleOther, techLevel, qc, keepOnlyEdits])

  // Sync with the server-confirmed onboarding flag on BOTH transitions: open
  // (reset to step 1) when the un-onboarded flag arrives, and close when it
  // clears (e.g. the server confirms the user is already onboarded) so a
  // stale flow can't linger. Manual replay via `mc-start-onboarding` sets
  // `open` independently and is unaffected, since it never touches `initialOpen`.
  useEffect(() => {
    if (initialOpen) {
      skipDiscardArmed.current = false
      initialFocusKeyRef.current = ''
      firstRunTour.current = true
      setProfileSaveError(false)
      setStep(resumedStep())
      // Restored here, not in the config seed above: the answers come back even
      // when the config read is slow or fails, and discarded ones do not.
      keepOnlyEdits(readProfileDraft())
      setOpen(true)
    } else {
      setOpen(false)
    }
  }, [initialOpen, keepOnlyEdits])

  // Once the user is onboarded by any path (this flow's finish, Import setup's
  // "Skip all", or the server saying so on this or another machine),
  // the first run is over: a saved step must not resume a later first run.
  useEffect(() => {
    if (onboarded) clearTourProgress()
  }, [onboarded])

  // Remember the first-run step so a reload resumes it (see TOUR_STEP_KEY).
  useEffect(() => {
    if (open && firstRunTour.current && !alreadyOnboarded()) {
      safeSetItem(TOUR_STEP_KEY, String(step))
      safeSetSessionItem(TOUR_STEP_KEY, String(step))
    }
  }, [open, step])

  // Manual re-trigger via the `/onboarding` slash command.
  useEffect(() => {
    const handler = () => {
      keepOnlyEdits({})
      skipDiscardArmed.current = false
      initialFocusKeyRef.current = ''
      firstRunTour.current = false
      setProfileSaveError(false)
      setStep(1)
      setOpen(true)
    }
    window.addEventListener('mc-start-onboarding', handler)
    return () => window.removeEventListener('mc-start-onboarding', handler)
  }, [keepOnlyEdits])

  // Dismissal (Skip / Escape / Done). Awaits the profile save so a transient
  // PATCH failure can't silently drop selected answers while onboarding marks
  // itself complete (GPT round-2 finding). On failure the modal stays with an
  // error explaining the choice; a SECOND Skip/Escape discards explicitly —
  // informed dismissal, never a trap. Succeeding or no-op saves close in one
  // press (the await is a local loopback call, imperceptible).
  //
  // `skipped` routes the exit: an abandoned tour goes to onSkipAll, a finished
  // one to onComplete.
  const finish = useCallback(async (skipped: boolean) => {
    if (savingProfile) return
    if (!skipDiscardArmed.current) {
      // Freeze inputs for this await too (same race as Next's save): the
      // PATCH payload is snapshotted, so edits during the flight would be
      // silently dropped by the completion that follows.
      setSavingProfile(true)
      const ok = await persistProfile()
      setSavingProfile(false)
      if (!ok) {
        skipDiscardArmed.current = true
        setProfileSaveError(true)
        // The notice is drawn on step 2 only: show it before a second press discards.
        setStep(2)
        return
      }
    }
    setOpen(false)
    clearTourProgress()
    if (skipped && onSkipAll) onSkipAll()
    else onComplete()
  }, [savingProfile, persistProfile, onComplete, onSkipAll])

  // Bound wrappers so a DOM handler (`onClick={skipAll}`) can't pass its event
  // object in as `skipped` — a MouseEvent is truthy, which would silently turn
  // every completion into a skip.
  const skipAll = useCallback(() => { void finish(true) }, [finish])
  const completeFlow = useCallback(() => { void finish(false) }, [finish])

  const positionFor = useCallback((navId: string) => {
    // Popover is at most 288px (w-[min(288px,calc(100vw-24px))]); keep it fully on-screen with a small margin so the
    // controls stay reachable even when the rail is collapsed/unmounted (mobile).
    const POP_W = 288
    const M = 12
    const APPROX_H = 200
    const clamp = (left: number, top: number) => ({
      left: Math.max(M, Math.min(left, window.innerWidth - POP_W - M)),
      top: Math.max(M, Math.min(top, window.innerHeight - APPROX_H - M)),
    })
    const el = document.querySelector<HTMLElement>(`[data-onboarding-nav="${navId}"]`)
    if (!el) {
      // Fallback when the rail isn't found (e.g. collapsed/mobile). Clamped so
      // the popover never lands outside the viewport.
      setCoords(clamp(260, 120))
      return
    }
    const r = el.getBoundingClientRect()
    // Anchor the bubble ~24px below the nav item top so the mascot (which sits
    // above the bubble's top-left corner) lines its left hand up with the
    // center of the nav item (e.g. "Schedule") in the rail.
    setCoords(clamp(r.right + 12, r.top + 20))
  }, [])

  // Position the popover BEFORE paint, using the target rail item's rect. The
  // left rail is mounted on every route, so the item exists even before we
  // navigate — so coords update to the NEW step's spot synchronously and the
  // bubble never flashes at the previous step's position.
  useLayoutEffect(() => {
    if (!open) return
    const pop = POPS[step]
    if (!pop) {
      setCoords(null)
      return
    }
    positionFor(pop.navId)
  }, [open, step, positionFor])

  // Switch to the step's surface AFTER paint. The route mount (e.g. ChatPage)
  // can block the main thread for a while; doing it here — not before the
  // positioning above — keeps that cost from delaying the anchor. Re-anchor
  // once it settles in case the layout shifted.
  useEffect(() => {
    if (!open) return
    const pop = POPS[step]
    if (!pop) return
    // Already there: a second entry for the same address would use up one press of Back.
    if (!isCurrentUrl(pop.route)) navigate(pop.route)
    const t = window.setTimeout(() => positionFor(pop.navId), 120)
    return () => window.clearTimeout(t)
    // `navigate` and `isCurrentUrl` are new after each change of the address, so as dependencies
    // they would take the user back from a page they open while the popover is up.
    // eslint-disable-next-line react-hooks/exhaustive-deps -- only a new step switches the page
  }, [open, step, positionFor])

  // Keep the popover anchored on viewport resize.
  useEffect(() => {
    if (!open || !POPS[step]) return
    const onResize = () => positionFor(POPS[step].navId)
    window.addEventListener('resize', onResize)
    return () => window.removeEventListener('resize', onResize)
  }, [open, step, positionFor])

  // Escape means "skip all" on every step, because the rule is global: one
  // keystroke abandons the rest of first run from any point. It answers through
  // the page-wide Escape stack (#25202), so one press skips the tour and does
  // not also close a flyout or menu open beside it. The centered Customize
  // modals (steps 1-2) rank as dialogs, so the newer of a modal and a menu
  // answers; the anchored popovers (steps 3-5) are non-modal and rank with
  // flyouts, as the Explore sheet does. A press while a save is in flight does
  // nothing: `finish` awaits a profile PATCH and declines a second call, which
  // would report the skip twice. Neither key
  // binding applies while its Crew is hidden behind a remote one
  // (components/overlayRoot): "skip all" would abandon first run unseen.
  const crewHidden = useLocalCrewHidden()
  // The page stays usable beside a tour popover, so a modal the user opens
  // from it is in front of the tour: its Escape is the modal's, not a skip.
  // So is a press from inside another dialog in front, and an Escape that
  // ends IME composition.
  useEscapeLayer(open, e => {
    if (e.isComposing || escapeFromAnotherDialog(e, step <= 2 ? dialogRef.current : null)) return 'yield'
    if (step > 2 && document.querySelector('[aria-modal="true"]')) return 'yield'
    // A held key is one press: discarding after a failed save takes a fresh one.
    if (!e.repeat) skipAll()
    return 'take'
  }, step <= 2 ? ESCAPE_PRIORITY.dialog : ESCAPE_PRIORITY.flyout)

  // Modal-step a11y (website/AGENTS.md): move focus into the dialog and trap
  // Tab (Escape is the layer above). Applies to the centered Customize modals
  // (steps 1-2); the anchored popovers (steps 3-5) are non-modal and exempt.
  useEffect(() => {
    if (!open || crewHidden || step > 2) return
    const node = dialogRef.current
    if (!node) return
    const getFocusable = () =>
      Array.from(
        node.querySelectorAll<HTMLElement>(
          'button, [href], input, select, textarea, [tabindex]:not([tabindex="-1"])',
        ),
      // `tabIndex >= 0` drops the unchecked options of a RadioChipGroup: they
      // are buttons, but Tab never reaches them, so the trap's first/last
      // comparisons must not land on one.
      ).filter(el => !el.hasAttribute('disabled') && el.tabIndex >= 0)
    // Focus the first control on ENTERING the dialog step — not on every
    // re-run. This effect re-runs whenever `finish` / `savingProfile` change
    // identity, which now includes every keystroke in the "Other" role field
    // (finish → persistProfile → roleOther). Re-focusing there would yank the
    // caret to "Skip all" after the first character typed, so initial focus is
    // keyed to the step and the re-runs only reinstall the key handler.
    //
    // `savingProfile` IS part of the key: every step-2 control is disabled
    // during the save, so `getFocusable()` is empty and the browser drops focus
    // to <body>. Without re-seating focus when the freeze lifts, the failed-save
    // path (modal stays open with an error) would leave focus on <body>,
    // outside the dialog with no visible ring, until the next Tab re-enters it.
    const focusKey = `${step}:${shellHost?.sectionSlot ? 1 : 0}:${savingProfile ? 1 : 0}`
    if (initialFocusKeyRef.current !== focusKey) {
      initialFocusKeyRef.current = focusKey
      getFocusable()[0]?.focus()
    }
    const onKeyDown = (e: KeyboardEvent) => {
      // Focus lands on "Skip all" after a failed save: a held Enter must not press it.
      if (e.key === 'Enter' && e.repeat && node.contains(document.activeElement)) e.preventDefault()
      if (e.key !== 'Tab') return
      const items = getFocusable()
      if (items.length === 0) return
      const first = items[0]
      const last = items[items.length - 1]
      // Focus outside the dialog (the chat composer behind the scrim) re-enters
      // it on Tab, unless it sits in another modal, such as a theme pack's
      // consent dialog, whose own trap owns the key.
      const active = document.activeElement
      const outside = !node.contains(active)
      if (outside && active?.closest('[aria-modal="true"]')) return
      const wrapsBackward = e.shiftKey && (outside || active === first)
      const wrapsForward = !e.shiftKey && (outside || active === last)
      // A mid-dialog Tab is the browser's to move, so it is also not the
      // trap's to claim — claiming it would consume legitimate navigation
      // inside the post-composition latch window.
      if (!wrapsBackward && !wrapsForward) return
      // A Tab the IME owns must not cycle focus — the user is choosing a
      // candidate, not leaving the field. `claimKey` owns the whole decline;
      // it must run before the preventDefault() and focus move so the IME
      // keeps the key (see its contract in useImeGuard.ts).
      if (!imeLatch.claimKey(e)) return
      e.preventDefault()
      ;(wrapsBackward ? last : first).focus()
    }
    document.addEventListener('keydown', onKeyDown)
    return () => document.removeEventListener('keydown', onKeyDown)
    // shellHost?.sectionSlot: in host mode the dialog mounts a pass after the
    // flow opens, so re-run once it exists to install the trap + initial focus.
  }, [open, crewHidden, step, skipAll, savingProfile, dialogRef, shellHost?.sectionSlot, imeLatch])

  if (!open) return null

  const next = async () => {
    if (step === 2) {
      // Await the write so a gateway hiccup can't silently drop the answers
      // the user just gave. Failure keeps the modal open with a retry hint;
      // Skip remains available as the escape hatch.
      setSavingProfile(true)
      setProfileSaveError(false)
      const ok = await persistProfile()
      setSavingProfile(false)
      if (!ok) {
        // The notice now on screen says Continue retries and Skip all leaves
        // without saving, so one Skip all must leave, as after a failed Skip.
        skipDiscardArmed.current = true
        setProfileSaveError(true)
        return
      }
      skipDiscardArmed.current = false
      // Saved, or equal to what is: a kept edit or draft would override a later
      // change made in Settings or another tab.
      editedProfile.current = {}
      safeRemoveSessionItem(PROFILE_DRAFT_KEY)
    }
    // The page beside a popover may hold a draft, and the next popover opens its own page.
    if (step >= LAST_STEP) completeFlow()
    else if (POPS[step]) guardedLeave(() => setStep(step + 1), POPS[step + 1].route)
    else setStep(step + 1)
  }

  // ── Step 1: Pick your look (Customize chapter — import-setup layout) ──────
  if (step === 1) {
    return (
      <OnboardingChapterShell
        eyebrow={i18nT('components.onboardingFlow.customize_step', { n: 1, total: 2 })}
        ariaLabel={i18nT('components.onboardingFlow.customize_kirocrew')}
        panelHeadline={i18nT('components.onboardingFlow.make_it_yours')}
        panelBody={i18nT('components.onboardingFlow.set_your_look_and_tell_kiro_about_you_so_respons')}
        panelFootnote={i18nT('components.onboardingFlow.change_anything_later_in_settings')}
        header={
          <div className="mt-6">
            <h1 tabIndex={-1} className="text-2xl font-semibold text-text-strong outline-hidden">
              {i18nT('components.onboardingFlow.pick_your_look')}
            </h1>
            <p className="mt-2 text-sm leading-relaxed text-muted">
              {i18nT('components.onboardingFlow.choose_a_color_theme_and_mode_you_can_change_it')}
            </p>
          </div>
        }
        onSkipAll={skipAll}
        skipDisabled={savingProfile}
        dialogRef={dialogRef}
        footer={<SendBtn type="button" className="focus-ring-accent" onClick={next}>{i18nT('components.onboardingFlow.continue')}</SendBtn>}
      >
        {/* The product itself, scaled down, as the live preview of every pick
            (mode, Translucent panels, color theme), beside the two switches it
            answers first. Laid out so the whole step -- preview, controls,
            footer -- fits the 760px panel without scrolling. */}
        <div className="flex flex-col gap-4 sm:flex-row sm:items-center">
        <LookPreview className="w-full shrink-0 sm:w-[52%]" />
        <div className="min-w-0 flex-1">
        <RadioChipGroup className="flex gap-1 border border-border rounded-[10px] p-1" style={{ background: 'var(--panel-strong)' }} ariaLabel={i18nT('components.onboardingFlow.mode_switch_label')}>
          {(['system', 'light', 'dark'] as const).map(m => (
            <button
              key={m}
              type="button"
              {...radioChip(modePref === m)}
              onClick={() => setModePref(m)}
              className={`focus-ring-accent flex-1 flex items-center justify-center gap-1.5 py-1.5 rounded-[7px] text-[13px] cursor-pointer border-none transition-colors ${
                modePref === m ? 'font-medium' : 'bg-transparent text-muted hover:text-text'
              }`}
              style={modePref === m ? { background: ACCENT_20, color: 'var(--accent)' } : undefined}
            >
              {m === 'system' ? <Monitor size={14} /> : m === 'light' ? <Sun size={14} /> : <Moon size={14} />}
              {i18nT(MODE_LABEL_KEYS[m])}
            </button>
          ))}
        </RadioChipGroup>

        {/* The same Translucent panels switch as Settings -> Display -> View
            (`useLiquidGlass`, browser-local `mc-liquid-glass`): the glass/solid
            choice is part of "the look", so it is offered where the mode and
            the theme are, and flipping it re-skins the app live the way those
            chips do. `anchor={false}`: this is a copy of the Settings row, so a
            deep link to the setting lands on the panel's row, not here. */}
        <TranslucentPanelsRow seedOnForFreshInstall={initialOpen} />
        </div>
        </div>

        <div className="mt-3 text-[11px] uppercase tracking-wide text-muted mb-1.5">
          {i18nT('components.onboardingFlow.color_theme')}
        </div>
        <RadioChipGroup className="grid grid-cols-3 gap-1.5 sm:grid-cols-4" ariaLabel={i18nT('components.onboardingFlow.color_theme')}>
          {allThemes.map(t => (
            <button
              key={t.value}
              type="button"
              onClick={() => setColorTheme(t.value as ColorTheme)}
              {...radioChip(colorTheme === t.value)}
              translate={t.translated ? undefined : 'no'}
              data-i18n-opaque={t.translated ? undefined : ''}
              className={`focus-ring-accent flex min-w-0 items-center justify-center gap-1.5 truncate rounded-lg border px-2 py-1.5 text-[13px] cursor-pointer transition-colors ${
                colorTheme === t.value
                  ? 'border-accent font-medium'
                  : 'border-border bg-transparent text-text hover:text-text-strong'
              }`}
              style={colorTheme === t.value ? { background: ACCENT_20, color: 'var(--accent)' } : undefined}
            >
              {t.label}
            </button>
          ))}
        </RadioChipGroup>
      </OnboardingChapterShell>
    )
  }

  // ── Step 2: About you (Customize chapter — import-setup layout) ──────────
  if (step === 2) {
    // Freeze all inputs while a save is in flight: changing a chip after Next
    // snapshots the PATCH payload would advance the flow with a stale value
    // persisted (GPT round-3 finding). The freeze is brief (loopback PATCH).
    // Single-choice chips: a second click on the selected chip keeps it. On a
    // replay the saved answer is preselected, and a click meant to confirm it
    // must not save an empty answer. Clearing an answer is done in
    // Settings > General.
    const pickRole = (v: string) => {
      if (!savingProfile) editProfile({ role: v })
    }
    const pickTech = (v: string) => {
      if (!savingProfile) editProfile({ tech: v })
    }
    // Config never read: name only what is missing. With everything answered, here
    // or from the reload draft, no line on purpose: Continue saves every answer
    // shown, and an error above the user's own picks would cast doubt on them.
    // An "Other" text the user emptied is an answer; one never typed may be saved.
    const readFailure = !isError ? ''
      : cfgData ? i18nT('components.onboardingFlow.saved_answers_not_refreshed')
      : joinSentences([
        !role && i18nT('components.onboardingFlow.saved_answers_missing_role'),
        role === 'other' && !roleOther && editedProfile.current.other === undefined
          && i18nT('components.onboardingFlow.saved_answers_missing_other'),
        !techLevel && i18nT('components.onboardingFlow.saved_answers_missing_tech'),
      ])
    return (
      <OnboardingChapterShell
        eyebrow={i18nT('components.onboardingFlow.customize_step', { n: 2, total: 2 })}
        ariaLabel={i18nT('components.onboardingFlow.customize_kirocrew')}
        panelHeadline={i18nT('components.onboardingFlow.make_it_yours')}
        panelBody={i18nT('components.onboardingFlow.set_your_look_and_tell_kiro_about_you_so_respons')}
        panelFootnote={i18nT('components.onboardingFlow.change_anything_later_in_settings')}
        header={
          <div className="mt-6">
            <h1 tabIndex={-1} className="text-2xl font-semibold text-text-strong outline-hidden">
              {i18nT('components.onboardingFlow.tell_kiro_about_you')}
            </h1>
            <p className="mt-2 text-sm leading-relaxed text-muted">
              {i18nT('components.onboardingFlow.answers_set_how_kiro_explains_things_plain_langu')}
            </p>
          </div>
        }
        onSkipAll={skipAll}
        skipDisabled={savingProfile}
        dialogRef={dialogRef}
        footer={
          <>
            <Btn type="button" className="h-9 rounded-lg px-4" disabled={savingProfile} onClick={() => setStep(1)}>
              {i18nT('components.onboardingFlow.back')}
            </Btn>
            <SendBtn type="button" className="focus-ring-accent" disabled={savingProfile} onClick={next}>
              {savingProfile ? i18nT('components.onboardingFlow.saving') : i18nT('components.onboardingFlow.continue')}
            </SendBtn>
          </>
        }
      >
        <div
          id="onboarding-role-label"
          className="text-[11px] uppercase tracking-wide text-muted mb-1.5"
        >
          {i18nT('components.onboardingFlow.your_role')}
        </div>
        <RadioChipGroup className="flex flex-wrap gap-1.5" ariaLabelledBy="onboarding-role-label">
          {ROLE_OPTIONS.map(o => (
            <button
              key={o.value}
              type="button"
              onClick={() => pickRole(o.value)}
              disabled={savingProfile}
              {...radioChip(role === o.value)}
              className={`focus-ring-accent flex items-center gap-1 rounded-full px-3 py-1.5 text-[13px] cursor-pointer transition-colors border ${
                role === o.value
                  ? 'border-accent font-medium'
                  : 'border-border bg-transparent text-text hover:text-text-strong'
              }`}
              style={role === o.value ? { background: ACCENT_20, color: 'var(--accent)' } : undefined}
            >
              {role === o.value && <Check size={13} aria-hidden />}
              {i18nT(ROLE_LABEL_KEY[o.value])}
            </button>
          ))}
        </RadioChipGroup>

        {/* "Other" is the only answer the six chips cannot express, so it
            reveals a free-text field instead of being a dead end. Optional:
            leaving it blank persists 'other' with no description, exactly as
            before this input existed. */}
        {role === 'other' && (
          <input
            ref={roleOtherRef}
            type="text"
            value={roleOther}
            disabled={savingProfile}
            onChange={e => {
              // Cap here rather than with `maxLength`: the HTML attribute counts
              // UTF-16 code units, so a paste ending in an astral character
              // truncates mid-surrogate-pair.
              editProfile({ other: capRoleOther(e.target.value) })
            }}
            // Enter in a single-field reveal should advance, not submit the
            // dialog's first button (claimEnter consumes the accepted key).
            {...ime.bindEnter({ onEnter: () => { if (!savingProfile) void next() } })}
            placeholder={i18nT('components.onboardingFlow.e_g_solutions_architect_sre_founder')}
            aria-label={i18nT('components.onboardingFlow.describe_your_role')}
            className="mt-2 w-full rounded-lg border border-border bg-transparent px-3 py-2 text-[13px] text-text placeholder:text-muted focus-visible:border-accent focus:outline-hidden disabled:opacity-60"
          />
        )}

        <div
          id="onboarding-tech-label"
          className="text-[11px] uppercase tracking-wide text-muted mt-4 mb-1.5"
        >
          {i18nT('components.onboardingFlow.how_technical_are_you')}
        </div>
        <RadioChipGroup
          className="flex flex-col gap-1.5"
          ariaLabelledBy="onboarding-tech-label"
        >
          {TECH_OPTIONS.map(o => (
            <button
              key={o.value}
              type="button"
              onClick={() => pickTech(o.value)}
              disabled={savingProfile}
              {...radioChip(techLevel === o.value)}
              className={`focus-ring-accent flex items-center gap-2 rounded-lg border px-3 py-2.5 text-[13px] cursor-pointer transition-colors ${
                techLevel === o.value
                  ? 'border-accent font-medium'
                  : 'border-border bg-transparent text-text hover:text-text-strong'
              }`}
              style={techLevel === o.value ? { background: ACCENT_20, color: 'var(--accent)' } : undefined}
            >
              {techLevel === o.value && <Check size={13} aria-hidden />}
              {i18nT(TECH_LABEL_KEY[o.value])}
            </button>
          ))}
        </RadioChipGroup>

        {/* No hand-off: the onboarding answers (techLevel and the other
            chapter picks) are unsaved wizard state — this notice exists
            because saving exactly those answers, or reading the saved ones
            they would be shown beside, failed. */}
        {(profileSaveError || readFailure) && (
          <ErrorNotice
            className="mt-3 text-[12.5px]"
            message={!profileSaveError
              ? readFailure
              : apiErrorCode(profileSaveFailure.current) === CONFIG_UNREADABLE_CODE
              ? configUnreadableAnswersMessage()
              : saveFailureText(
                profileSaveFailure.current,
                i18nT('components.onboardingFlow.couldn_t_save_your_answers_press_next_to_retry_o').replace(/\s+/g, ' '),
              )}
            testId="onboarding-profile-save-error"
          />
        )}
      </OnboardingChapterShell>
    )
  }

  // ── Steps 3-5: anchored feature popovers ─────────────────────────────────
  const pop = POPS[step]
  if (!pop || !coords) return null
  const dotIdx = step - 3
  const isLastPop = step === LAST_STEP

  const popTop = popFull ? POP_MARGIN_PX : coords.top
  // z-[85]: above the menu it points at, below the side sheet, `Modal` and Radix dialog
  // backdrops (z-[89] and up), so a dialog the page opens beside the popover covers it.
  return <OverlayPortal>
    <div data-testid="onboarding-pop" data-layout={popFull ? 'full' : 'anchored'} className="@container fixed z-[85] w-[min(288px,calc(100vw-24px))] animate-rise" style={{ left: coords.left, top: popTop }}>
      <div
        ref={popCardRef}
        className="relative bg-card border border-accent p-5 @max-[200px]:p-3"
        style={{ boxShadow: RING_SHADOW, borderRadius: popFull ? '24px' : '0px 24px 24px 24px' }}
      >
        {/* At the top of the page there is no room above the card for the mascot. */}
        {!popFull && (
          <div className="absolute" style={{ bottom: 'calc(100% + 6px)', left: -4 }}>
            <GhostWithArm />
          </div>
        )}
        {/* Only the text scrolls, and only on a short screen (a page scaled by
            Zoom Level is as short as ~330 CSS px): the box keeps its overhanging
            mascot and ring, and the buttons stay in view. The cap is the room
            below the card's top less what its padding and action row take,
            measured (popChrome). */}
        {/* While the text overflows, the box is a Tab stop named by the card's
            heading, so a keyboard user can scroll it with the arrow keys (Safari
            focuses no scroller without a tabIndex). Once it fits it keeps -1,
            not no tabIndex: a box that stops overflowing under focus would
            otherwise drop focus to the page. The mask would clip a ring
            drawn on the box itself, so the wrapper draws the ring: a thin muted
            one, since an accent ring here reads as a field to type in.
            `key={step}` gives each card a fresh box that opens at the top. */}
        <div className="rounded-[6px] has-[:focus-visible]:outline-1 has-[:focus-visible]:outline-offset-2 has-[:focus-visible]:outline-muted">
        <div
          key={step}
          ref={attachPopText}
          data-testid="onboarding-pop-text"
          // eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex -- the tab stop IS the fix: an overflowing scroller with nothing focusable inside is unreachable by keyboard in Safari.
          tabIndex={popTextOverflows ? 0 : -1}
          {...(popTextOverflows ? { role: 'region', 'aria-labelledby': 'onboarding-pop-title' } : {})}
          className={`overflow-y-auto focus-visible:outline-none ${popTextEdges.top && popTextEdges.bottom ? POP_TEXT_MASK_BOTH : popTextEdges.top ? POP_TEXT_MASK_ABOVE : popTextEdges.bottom ? POP_TEXT_MASK_BELOW : ''}`}
          style={{ maxHeight: Math.max(48, window.innerHeight - popTop - POP_MARGIN_PX - (popChrome ?? POP_CHROME_FALLBACK_PX)) }}
        >
        {/* On a narrow card a smaller heading, padding and action row leave the body
            room; a long translation can still need the scroll, and the fade shows it. */}
        <h3 id="onboarding-pop-title" className="text-[18px] @max-[200px]:text-[14px] font-semibold text-text-strong leading-tight">{i18nT(POP_TITLE_KEY[pop.navId])}</h3>
        <p className="text-[13px] text-muted mt-2.5 @max-[200px]:mt-1.5 leading-relaxed">
          {/* A policy that denies every harness: no chat can start, so the card
              says why instead of "your agent is ready". */}
          {pop.navId === 'chat' && kasBundle.data?.policy_denies_every_harness === true
            ? kasBundle.data.policy_refusal || i18nT('components.kiroPrerequisiteGate.agent_policy_denied')
            : pop.navId === 'chat' && kiroSignInNeeded
            // With the built-in engine on, the chat shows one sign-in strip above
            // the message box; with it off, the sign-in lives in Settings.
            ? (kasBundle.data && builtInEngineOn(kasBundle.data)
              ? i18nT('components.onboardingFlow.pop_chat_body_almost_ready')
              : i18nT('components.onboardingFlow.pop_chat_body_sign_in_first'))
            : i18nT(POP_BODY_KEY[pop.navId])}
        </p>
        </div>
        </div>
        {/* Skip and Next share one row. On a narrow card (Zoom Level 200% on a
            phone) the dots move above them, and the arrow and some padding go,
            so in English the row stays one line and the text keeps room. A
            longer translation (de "Überspringen") still wraps Skip above Next
            rather than running past the card. */}
        <div className="flex flex-wrap items-center gap-x-3 gap-y-2 mt-[18px] @max-[200px]:mt-2.5 @max-[200px]:gap-y-1.5">
          {/* The full layout drops the dots: their row is room the text needs. */}
          {!popFull && <div className="flex items-center gap-1.5">
            {[0, 1, 2].map(i => (
              <span
                key={i}
                className={`h-1.5 rounded-full transition-all ${i === dotIdx ? 'w-5 bg-accent' : 'w-1.5'}`}
                style={i === dotIdx ? undefined : { background: 'var(--border-strong)' }}
              />
            ))}
          </div>}
          <div className="ml-auto flex flex-wrap justify-end items-center gap-x-4 gap-y-2 @max-[200px]:gap-x-2 @max-[200px]:gap-y-1.5 whitespace-nowrap">
            {/* Skip is hidden on the last popover: it finishes the flow itself,
                so a "Skip" beside "Done" would be a second way to do what the
                primary already does. Escape is not wired for the popovers (they
                are non-modal), which is why the earlier ones keep a Skip. */}
            {!isLastPop && (
              <button
                onClick={skipAll}
                className="text-[13px] @max-[200px]:text-[12px] text-muted hover:text-text-strong cursor-pointer bg-transparent border-none"
              >
                {i18nT('components.onboardingFlow.skip')}
              </button>
            )}
            <button
              onClick={next}
              aria-label={isLastPop
                ? i18nT('components.onboardingFlow.done')
                : i18nT('components.onboardingFlow.next')}
              className="flex items-center gap-1.5 rounded-[10px] bg-accent text-accent-fg text-[13px] @max-[200px]:text-[12px] font-semibold px-3 py-2 @max-[200px]:px-2.5 @max-[200px]:py-1.5 cursor-pointer border-none hover:opacity-90 transition-opacity"
            >
              {isLastPop
                ? i18nT('components.onboardingFlow.done')
                : i18nT('components.onboardingFlow.next')}
              {/* No arrow on the last popover — a forward arrow next to "Done"
                  advertises more tour than there is. */}
              {!isLastPop && <ArrowRight size={15} className="@max-[200px]:hidden" />}
            </button>
          </div>
        </div>
      </div>
    </div>
  </OverlayPortal>
}
