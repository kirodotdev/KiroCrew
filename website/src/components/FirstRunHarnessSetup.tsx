import { useMemo, useRef, useState } from 'react'
import { Trans } from 'react-i18next'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useNavigate } from 'react-router-dom'
import { ArrowLeft, CircleDashed, RefreshCw } from 'lucide-react'

import { outsideAppSaveFailureText } from '../api/apiError'
import RevealOnShow from './RevealOnShow'
import { useToolUseConfirm } from './agentHarness/useToolUseConfirm'
import { api, type AcpBackendProbe, type KasBundleStatus } from '../api/client'
import type { KiroPrerequisiteStatus } from '../api/client/onboarding'
import { ACP_BACKEND_KAS, configuredAcpBackend, DEFAULT_ACP_BACKEND, setupMarkerErrorMessage, type AcpBackendConfig } from '../api/acpBackend'
import { useKasLoginStatus } from '../hooks/useKasLogin'
import { rereadModelsAfterSwitch } from '../providers/adapters/acp'
import { i18nT } from '../i18n/t'
import type { OnboardingStartAction } from '../lib/onboardingTelemetry'
import { HarnessLogo } from './HarnessLogo'
import { providerLabelFromWire } from './kasProviderLabel'
import { KiroSignInFlow } from './KiroSignInDialog'
import { FirstRunConfetti } from './FirstRunConfetti'
import ErrorNotice from './ErrorNotice'
import { OutsideAppExit } from './InAppLinks'
import { SignInBackContext, type SignInBackSlot } from './KasLoginGate'
import { SetupShell } from './KiroPrerequisiteSetupShell'
import {
  applyRecheckedBackend,
  configuredBackendCanStart,
  notReadyReason,
  sandboxOffFor,
} from './KiroPrerequisiteGate'
import { agentInstalledLine, AgentNotReadyDetail, AgentStatusBadge, HarnessPickerList, harnessList, RecheckStillMissing } from './agentHarness'
import { useConfigSchemaQuery } from './settingRef/useConfigSchema'
import { Btn, IconButton, SendBtn } from './ui'
import { LookingGhost } from '../assets/onboarding/LookingGhost'

/** The built-in harness (Kiro Agent on Crew's own engine) and Kiro CLI, as this step names them. */
const BUILT_IN = 'built-in'
const KIRO_CLI = 'kiro'
type Screen = 'start' | 'harness' | 'ready'

/**
 * First-run setup: sign in, or bring a harness, then "ready".
 *
 * Shown by `FirstRunSignInHold` only while the built-in engine is on. Built from
 * the pieces Settings > Agent Harness uses (`agentHarness/*`, the same
 * `/api/acp-backends` probe and the gate's own start verdict), the shared Kiro
 * sign-in (`KiroSignInFlow`) and the kiro-cli sign-in commands. Nothing here is
 * a second copy of those.
 *
 * - The first screen carries the shared Kiro sign-in choices inline; a sign-in
 *   that lands saves the built-in harness. Already signed in, one "Continue with
 *   Kiro" does the same. Kiro CLI installed and signed in adds one "Continue with
 *   Kiro CLI".
 * - "Bring your harness" says in one line what a Kiro sign-in alone gives (the
 *   rows of `KiroAccountUnlocks`), then lists every other harness, Kiro CLI first.
 *   Kiro CLI is always listed; missing, its row shows how to install it.
 * - A machine that cannot run the built-in harness, or a policy that denies it,
 *   opens straight on the harness list.
 * - The choice is saved with the two keys Settings writes. No chat exists yet,
 *   so there is no restart prompt: the first chat starts on what was saved.
 */
export default function FirstRunHarnessSetup({ status, onDone, onAnswer }: {
  status?: KiroPrerequisiteStatus
  onDone: () => void
  /** How the person got past this step, for the first-run usage count: a saved
   *  pick, or "Set up later". The host reports the first answer only. */
  onAnswer?: (action: OnboardingStartAction) => void
}) {
  const qc = useQueryClient()
  const navigate = useNavigate()
  const bundleQ = useQuery<KasBundleStatus>({
    queryKey: ['kas-bundle'],
    queryFn: () => api.kasBundleStatus(),
    retry: false,
  })
  const backendsQ = useQuery({ queryKey: ['acpBackends'], queryFn: () => api.acpBackends() })
  const crewSignIn = useKasLoginStatus()
  const bundle = bundleQ.data
  const builtInOk = !bundle?.host_unsupported
  const crewSignedIn = crewSignIn.data?.authenticated === true
  // The same list Settings > Agent Harness shows (order, filtering, names, verdicts),
  // minus the KAS row (the first screen's built-in harness) and the removed Kiro CLI id.
  const { schema, error: schemaError } = useConfigSchemaQuery()
  const cfgQ = useQuery<AcpBackendConfig>({ queryKey: ['kirocrewConfig'], queryFn: () => api.kirocrewConfig() })
  const list = harnessList({
    backends: backendsQ.data?.backends,
    selectable: schema?.get('agent.acp_backend')?.enum,
    current: cfgQ.data ? configuredAcpBackend(cfgQ.data) : DEFAULT_ACP_BACKEND,
  })
  // The deployment's policy can deny a harness (the schema enum Settings reads):
  // a denied one gets no row here either, as in Settings.
  // A policy that denies every harness keeps KAS listed only as a placeholder whose
  // spawn refuses (`policy_denied`, apart from selectability): no screen here may
  // save it or say "all set", and the harness list names the refusal instead.
  const kasProbe = backendsQ.data?.backends.find(b => b.id === ACP_BACKEND_KAS)
  const policyDenied = status?.policy_denies_every_harness === true || kasProbe?.policy_denied === true
  const policyRefusal = kasProbe?.policy_refusal || i18nT('components.kiroPrerequisiteGate.agent_policy_denied')
  const kasAllowed = !list.unavailable(ACP_BACKEND_KAS) && !policyDenied
  const builtInUsable = kasAllowed && builtInOk
  const others = list.offered
    .filter(id => id !== KIRO_CLI && id !== ACP_BACKEND_KAS)
    .map(list.probe)
    .filter((b): b is AcpBackendProbe => !!b && b.independent_setup === true)

  // "Bring your harness" starts on a harness saved before the first chat when it has a
  // row here; otherwise nothing is picked. Kiro CLI is not offered: Kiro Crew no longer
  // ships that harness, and a stored "kiro" runs on KAS, the built-in harness.
  const saved = cfgQ.data ? configuredAcpBackend(cfgQ.data) : ''
  const harnessDefault = others.some(b => b.id === saved) ? saved : ''
  const [picked, setPicked] = useState<string | null>(null)
  const pick = picked ?? harnessDefault
  // Without a usable built-in harness, "Sign in to Kiro" has nothing to save: open on the list.
  const [screenSet, setScreenSet] = useState<Screen | null>(null)
  const screen: Screen = screenSet ?? (builtInUsable ? 'start' : 'harness')
  // The harness last saved, so the screens after the save name what was saved.
  const [savedId, setSavedId] = useState('')
  const { accepts, toolUseDialog } = useToolUseConfirm()

  const otherProbe: AcpBackendProbe | undefined = others.find(b => b.id === pick)
  const usable = !!otherProbe && configuredBackendCanStart(status, otherProbe)
  const nameOf = (id: string) => (id === BUILT_IN
    ? i18nT('pages.developer.kasBundleCard.engine_builtin')
    : others.some(b => b.id === id) ? list.nameOf(id) : '')
  const savedProbe = others.find(b => b.id === savedId)

  // The one config key Settings > Agent Harness writes: KAS for the built-in harness,
  // the harness itself otherwise. KAS always runs Kiro Crew's own engine, so no
  // `agent.kas_bundle` is written.
  const saveMut = useMutation({
    mutationFn: async (id: string) => {
      await api.patchConfig('agent.acp_backend', id === BUILT_IN ? ACP_BACKEND_KAS : id)
    },
    onSettled: () => {
      void qc.invalidateQueries({ queryKey: ['kas-bundle'] })
      // The probe reads the stored pick (`kiro_selection_runs_on_kas`), as Settings re-asks.
      void qc.invalidateQueries({ queryKey: ['acpBackends'] })
      // The model list belongs to the harness just saved, as on the Settings switch.
      void rereadModelsAfterSwitch(qc)
      void qc.resetQueries({ queryKey: ['kiro-usage'] })
    },
  })
  // An other harness installed after the list was read: re-probe that one row,
  // the way the Settings list's Check again does.
  const recheckOther = useMutation({
    // As in Settings: cancel the list read first, so a late GET cannot overwrite the re-probed row.
    onMutate: () => qc.cancelQueries({ queryKey: ['acpBackends'] }),
    mutationFn: (id: string) => api.acpBackendRecheck(id),
    onSuccess: ({ backend }) => applyRecheckedBackend(qc, backend),
  })
  const recheckBusy = recheckOther.isPending
  // The harness list has its own notice in "Other harnesses"; these three fail open.
  const setupReadFailed = bundleQ.isError || cfgQ.isError || !!schemaError
  const retryReads = () => {
    void bundleQ.refetch()
    void cfgQ.refetch()
    void qc.refetchQueries({ queryKey: ['config-schema'] })
  }
  const recheckError = recheckOther.error
  const recheck = () => {
    recheckOther.reset()
    if (otherProbe) recheckOther.mutate(otherProbe.id)
  }

  // No screen change while a save is in flight: its answer still lands, and a
  // second save from another screen could then be overwritten by it.
  const goTo = (next: Screen) => {
    if (saveMut.isPending) return
    saveMut.reset()
    recheckOther.reset()
    setScreenSet(next)
  }
  // Advances only once both keys are saved; a failed save stays on its screen with its error.
  const save = async (id: string) => {
    // One save at a time, whoever asks (a button or a sign-in landing): a second
    // one could land after it and replace the harness the person just picked.
    if (saveMut.isPending) return
    // The built-in harness a policy denies would start no session: never "all set".
    if (id === BUILT_IN && policyDenied) return
    if (id !== BUILT_IN && !await accepts({ harness: id, name: nameOf(id), toolApproval: list.probe(id)?.tool_approval })) return
    try {
      await saveMut.mutateAsync(id)
    } catch {
      return
    }
    setSavedId(id)
    onAnswer?.(id === BUILT_IN ? 'sign_in' : 'own_harness')
    // The built-in harness is saved only once a Kiro sign-in is stored.
    setScreenSet('ready')
  }
  // The pick is fixed while it is being saved, so the screens after it name what was saved.
  const choose = (id: string) => {
    if (saveMut.isPending) return
    saveMut.reset()
    recheckOther.reset()
    setPicked(id)
  }
  // Names the button that retries: the first screen's Continue with Kiro (CLI), the list's Continue.
  const failedId = saveMut.variables ?? ''
  // Both screens that show this notice have "Set up later", which admits the app
  // without the refused save: the way to Settings -> Security for a pending change.
  // The notice renders at the end of the panel's scroll region, below the
  // harness list: on a short window (1440x900) it lands under the footer's fold.
  // RevealOnShow brings it whole into view, past the fade, once per failure.
  const saveError = saveMut.error
    ? <RevealOnShow when={saveMut.error}><OutsideAppExit label={i18nT('components.firstRunHarnessSetup.set_up_later')}><ErrorNotice
        testId="harness-setup-save-error"
        className="mt-4"
        // Closing it keeps the way to retry: Continue (or Continue with Kiro) stays.
        onDismiss={() => saveMut.reset()}
        noHandoffReason="This step holds the app behind it and no harness is saved yet, so an agent opened from this notice has no chat to open in and no harness it could start."
        // A refusal with a way forward (config.json unreadable, a change waiting
        // for review) says what to do in the sentence, with no link: this screen
        // is drawn before the app. Continue stays the retry.
        message={outsideAppSaveFailureText(saveMut.error, screen === 'start'
          ? i18nT('components.firstRunHarnessSetup.sign_in_save_failed', {
            button: i18nT('components.firstRunHarnessSetup.continue_with_kiro'),
          })
          // A harness saved as itself whose first-run setup was not recorded: the server says
          // so, as in Settings. The built-in harness (KAS) records no such marker.
          : (failedId === BUILT_IN ? null : setupMarkerErrorMessage(saveMut.error))
            ?? i18nT('components.firstRunHarnessSetup.save_failed', { name: nameOf(failedId) }))}
      /></OutsideAppExit></RevealOnShow>
    : null

  // Whether a Kiro sign-in was already stored when this step first read it. Only
  // then does the first screen offer "Continue with Kiro" instead of the choices,
  // so a sign-in made here never unmounts the flow before it reports.
  const crewStatusKnown = crewSignIn.data !== undefined || crewSignIn.isError
  const [signedInAtStart, setSignedInAtStart] = useState<boolean | null>(null)
  if (signedInAtStart === null && crewStatusKnown) setSignedInAtStart(crewSignedIn)
  // A sign-in that lands here saves the built-in harness once. From then on the
  // first screen offers "Continue with Kiro", so a failed save, or a Back after
  // one, still has a way to retry (the flow itself shows nothing once signed in).
  const [landed, setLanded] = useState(false)
  const landedOnce = useRef(false)
  // The built-in engine signs in with the `KIRO_API_KEY` this gateway was given
  // (`api_key_in_use`, owner only): no sign-in is needed, and one made here would
  // replace the key with a stored account. Continue saves the harness and nothing else.
  const keySignsIn = bundle?.api_key_in_use === true
  const kiroContinue = keySignsIn || landed || (crewSignedIn && signedInAtStart === true)
  const onKiroSignedIn = () => {
    if (landedOnce.current) return
    landedOnce.current = true
    setLanded(true)
    void save(BUILT_IN)
  }

  const aside = {
    asideHeadline: i18nT('components.firstRunHarnessSetup.aside_headline'),
    asideBody: i18nT('components.firstRunHarnessSetup.aside_body'),
    cardLabel: i18nT('components.firstRunHarnessSetup.aside_headline'),
  }
  // The device-code screen hands its own back (to the sign-in choices) to this
  // footer, the way the sign-in dialog takes it into its header: one Back, not two.
  const [innerBack, setInnerBack] = useState<{ onBack: () => void; disabled: boolean } | null>(null)
  const backSlot = useMemo<SignInBackSlot>(() => ({ set: setInnerBack }), [])
  // One centered column, as the Kiro account page lays out its sign-in: the
  // ghost and title sit centered over the buttons. #36888: Back stays an arrow
  // at the top left of the sign-in box, outside the centered title; on the
  // code screen it returns to the sign-in choices. The first screen has no Back.
  const backTo: Screen = 'start'
  const codeStep = screen === 'start' && !!innerBack
  const header = (title: string, back = true) => (
    <div className="relative flex flex-col items-center text-center" data-testid="harness-setup-hero">
      {back || codeStep ? (
        <IconButton
          aria-label={i18nT('components.firstRunHarnessSetup.back')}
          disabled={codeStep ? innerBack?.disabled : saveMut.isPending}
          onClick={() => (codeStep && innerBack ? innerBack.onBack() : goTo(backTo))}
          className="absolute -left-2 top-0 mc-touch-hit"
          data-testid="harness-setup-back"
        >
          <ArrowLeft size={18} aria-hidden="true" />
        </IconButton>
      ) : null}
      <LookingGhost size={72} />
      <h1 className="m-0 mt-4 max-w-full text-2xl font-semibold tracking-tight text-text-strong">{title}</h1>
    </div>
  )

  if (screen === 'ready') {
    // A harness that signs in on its own is not ready until that sign-in is done,
    // which Kiro Crew cannot check: say what is left instead of "all set".
    const ownSignIn = !!(savedProbe?.auth?.signs_in_separately && savedProbe.auth.sign_in_remedy)
    return (
      <SetupShell
        {...aside}
        footer={
          <div className="flex justify-end">
            <SendBtn type="button" onClick={onDone} data-testid="harness-setup-start">
              {i18nT('components.firstRunHarnessSetup.start_chatting')}
            </SendBtn>
          </div>
        }
      >
        {ownSignIn ? (
          <div data-testid="harness-setup-ready">
            <div className="flex h-11 w-11 items-center justify-center rounded-xl bg-bg-hover text-muted">
              <CircleDashed className="lucide-inline" aria-hidden="true" />
            </div>
            <h1 className="mt-5 text-2xl font-semibold tracking-tight text-text-strong">
              {i18nT('components.firstRunHarnessSetup.one_more_step')}
            </h1>
            <p className="mt-2 text-sm text-muted">
              {i18nT('components.firstRunHarnessSetup.ready_body', { name: nameOf(savedId) })}
            </p>
            {/* One line here; the server's full sign-in sentence stays in Settings. */}
            <div className="mt-3 flex flex-wrap items-center gap-3" data-testid="harness-setup-own-sign-in">
              <p className="m-0 text-sm text-text">
                {i18nT('components.firstRunHarnessSetup.own_sign_in', { name: nameOf(savedId) })}
              </p>
              <Btn
                type="button"
                onClick={() => { onDone(); navigate('/settings/agent') }}
                data-testid="harness-setup-open-settings"
              >
                {i18nT('components.firstRunHarnessSetup.open_settings')}
              </Btn>
            </div>
          </div>
        ) : (
          // All set: the ghost from the first screen, one burst of confetti, centered.
          <div className="flex flex-col items-center text-center" data-testid="harness-setup-ready">
            <FirstRunConfetti />
            <h1 className="m-0 mt-4 max-w-full text-2xl font-semibold tracking-tight text-text-strong">
              {i18nT('components.firstRunHarnessSetup.ready_title')}
            </h1>
            <p className="m-0 mt-2 text-sm text-muted">
              {i18nT('components.firstRunHarnessSetup.ready_body', { name: nameOf(savedId) })}
            </p>
          </div>
        )}
      </SetupShell>
    )
  }

  // ── start: two choices ──
  const later = (
    <Btn type="button" disabled={saveMut.isPending} onClick={() => { onAnswer?.('skip'); onDone() }} data-testid="harness-setup-later">
      {i18nT('components.firstRunHarnessSetup.set_up_later')}
    </Btn>
  )
  if (screen === 'start') {
    // The same look as the sign-in choices above them (ProviderButton, bare).
    const choiceClass = 'min-h-9 w-full justify-center rounded-lg px-3 text-[13px] font-medium'
    return (
      <SetupShell {...aside} footer={<div className="flex items-center justify-start gap-3">{later}</div>}>
        {/* On the code step the screen is only the sign-in, so its title says so. */}
        {header(codeStep
          ? i18nT('components.kasLogin.sign_in_to_kiro')
          : i18nT('components.firstRunHarnessSetup.start_title'), false)}
        <div className="mt-5 flex w-full flex-col gap-2" data-testid="harness-setup-start-choices">
          {kiroContinue ? (
            <>
            {/* Says why there are no sign-in choices: the account this saves the built-in harness for. */}
            {keySignsIn ? (
              <p className="m-0 mb-1 text-center text-sm text-muted" data-testid="harness-setup-signs-in-with-key">
                {i18nT('components.firstRunHarnessSetup.signs_in_with_api_key')}
              </p>
            ) : crewSignIn.data?.provider ? (
              <p className="m-0 mb-1 text-center text-sm text-muted" data-testid="harness-setup-signed-in-as">
                {i18nT('app.signed_in_with', { provider: providerLabelFromWire(crewSignIn.data.provider) })}
              </p>
            ) : null}
            <SendBtn
              type="button"
              className="w-full"
              busy={saveMut.isPending}
              onClick={() => void save(BUILT_IN)}
              data-testid="harness-setup-continue-with-kiro"
            >
              {i18nT('components.firstRunHarnessSetup.continue_with_kiro')}
            </SendBtn>
            </>
          ) : crewStatusKnown ? (
            <div data-testid="harness-setup-sign-in">
              <SignInBackContext.Provider value={backSlot}>
                <KiroSignInFlow onSignedIn={onKiroSignedIn} />
              </SignInBackContext.Provider>
            </div>
          ) : null}
          {codeStep ? null : (
            <>
              <div className="my-1 flex items-center gap-3 text-[12px] text-muted">
                <Trans
                  i18nKey="components.kasLogin.or_divider"
                  components={{ line: <span className="h-px flex-1 bg-border" aria-hidden="true" />, or: <span /> }}
                />
              </div>
              <Btn
                type="button"
                className={choiceClass}
                disabled={saveMut.isPending}
                onClick={() => goTo('harness')}
                data-testid="harness-setup-bring-your-harness"
              >
                {i18nT('components.firstRunHarnessSetup.bring_your_harness')}
              </Btn>
            </>
          )}
          <ErrorNotice
            testId="harness-setup-read-error"
            className="mt-1"
            noHandoffReason="This step holds the app behind it and no harness is saved yet, so an agent opened from this notice has no chat to open in and no harness it could start."
            message={setupReadFailed ? i18nT('components.firstRunHarnessSetup.setup_read_failed') : null}
            footer={setupReadFailed ? (
              <Btn type="button" onClick={retryReads}>{i18nT('components.kiroPrerequisiteGate.try_again')}</Btn>
            ) : undefined}
          />
          {saveError}
        </div>
      </SetupShell>
    )
  }

  // ── harness: Bring your harness ──
  const ids = others.map(b => b.id)
  // A picked harness that is not usable yet re-reads in its own detail, after its
  // install steps, so the footer keeps its two actions.
  const checkAgain = (
    <div className="mt-3 space-y-2">
      <Btn
        type="button"
        className="inline-flex items-center gap-1.5"
        disabled={recheckBusy || saveMut.isPending}
        onClick={recheck}
        data-testid="harness-setup-check-again"
      >
        <RefreshCw className={`lucide-inline ${recheckBusy ? 'animate-spin' : ''}`} aria-hidden="true" />
        {i18nT('components.kiroPrerequisiteGate.check_again')}
      </Btn>
      {recheckOther.isSuccess && recheckOther.variables === otherProbe?.id && otherProbe?.installed === 'missing' && <RecheckStillMissing name={nameOf(otherProbe.id)} />}
    </div>
  )
  const title = i18nT('components.firstRunHarnessSetup.bring_your_harness')
  return (
    <SetupShell
      {...aside}
      footer={
        <div className="flex items-center justify-between gap-3">
          {later}
          <SendBtn type="button" disabled={!usable || saveMut.isPending} onClick={() => void save(pick)} data-testid="harness-setup-continue">
            {i18nT('components.firstRunHarnessSetup.continue')}
          </SendBtn>
        </div>
      }
    >
      {toolUseDialog}
      <div className="flex items-center gap-2">
        {builtInUsable ? (
          <IconButton
            aria-label={i18nT('components.firstRunHarnessSetup.back')}
            disabled={saveMut.isPending}
            onClick={() => goTo('start')}
            className="-ml-2 mc-touch-hit"
            data-testid="harness-setup-back"
          >
            <ArrowLeft size={18} aria-hidden="true" />
          </IconButton>
        ) : null}
        <h1 className="m-0 text-2xl font-semibold tracking-tight text-text-strong">{title}</h1>
      </div>
      {/* What a Kiro sign-in alone gives, or why the built-in harness is not offered here. */}
      {policyDenied ? (
        // The spawn's own refusal, verbatim: no harness here can start.
        <p className="mt-2 text-sm text-text" role="status" data-testid="harness-setup-policy-denied">
          {policyRefusal}
        </p>
      ) : (
        <p className="mt-2 text-sm text-muted" data-testid="harness-setup-without-sign-in">
          {builtInUsable
            ? i18nT('components.firstRunHarnessSetup.without_sign_in')
            : bundle?.host_unsupported || i18nT('components.firstRunHarnessSetup.without_sign_in')}
        </p>
      )}
      {/* No hand-off: the harness pick on this screen is unsaved. These reads fail
          open (the choices still show), so this only says some may be missing. */}
      <ErrorNotice
        testId="harness-setup-read-error"
        className="mt-4"
        message={setupReadFailed ? i18nT('components.firstRunHarnessSetup.setup_read_failed') : null}
        footer={setupReadFailed ? (
          <Btn type="button" onClick={retryReads}>{i18nT('components.kiroPrerequisiteGate.try_again')}</Btn>
        ) : undefined}
      />
      {/* Shown beside any rows still cached from an earlier read, so a failed refresh is never silent. */}
      {backendsQ.isError ? (
        // No hand-off: the harness pick on this screen is unsaved.
        <ErrorNotice
          className="mt-4"
          message={i18nT('components.kiroPrerequisiteGate.other_agents_unavailable')}
          testId="harness-setup-backends-error"
          footer={<Btn type="button" onClick={() => void backendsQ.refetch()}>{i18nT('components.kiroPrerequisiteGate.try_again')}</Btn>}
        />
      ) : null}
      <HarnessPickerList
        className="mx-0 mt-5 min-w-0 space-y-2 border-none p-0"
        ids={ids}
        group="first-run-harness"
        legend={title}
        selectedId={pick}
        onSelect={choose}
        label={nameOf}
        detailId={id => `first-run-harness-${id}`}
        detailTestId={() => 'first-run-harness-detail-other'}
        row={id => {
          const b = list.probe(id) as AcpBackendProbe
          const reason = status
            ? notReadyReason(status, b) ?? (configuredBackendCanStart(status, b) ? null : 'sandbox_blocked')
            : null
          return {
            icon: <HarnessLogo id={id} size={16} />,
            status: (
              <AgentStatusBadge
                probe={b}
                blocked={!configuredBackendCanStart(status, b)}
                sandboxOff={sandboxOffFor(status, b)}
              />
            ),
            // Read out with the radio, whose own name says nothing of the version.
            describedBy: !reason && b.required_version && id === pick ? `first-run-harness-${id}` : undefined,
            // Only a blocking state or an unreadable release gets a detail; the harness's
            // own sign-in sentence waits for the ready screen, where it is the next step.
            detail: reason ? <><AgentNotReadyDetail reason={reason} name={list.nameOf(id)} probe={b} sandboxRemedy={status?.sandbox_remedy} wslDistro={status?.wsl_distro_name} sandboxFixCommand={status?.sandbox_fix_command} />{checkAgain}</>
              : b.required_version ? <p className="text-[13px] leading-relaxed text-text">{agentInstalledLine(list.nameOf(id), b)}</p> : undefined,
          }
        }}
      />
      {saveError}
      {/* No hand-off: the harness pick on this screen is unsaved; Check again retries the re-read. */}
      <RevealOnShow when={recheckError}>
        <ErrorNotice
          testId="harness-setup-recheck-error"
          className="mt-4"
          message={recheckError ? i18nT('components.firstRunHarnessSetup.recheck_failed', { name: nameOf(pick) }) : null}
        />
      </RevealOnShow>
    </SetupShell>
  )
}
