import { useState } from 'react'
import { Trans } from 'react-i18next'
import { CheckCircle2 } from 'lucide-react'

import SignInCommands, { KiroCliCheckAgain } from '../../components/KiroCliSignInCommands'
import { KiroSignInDialog } from '../../components/KiroSignInDialog'
import { SignInOwnerOnly } from '../../components/KasLoginGate'
import ErrorNotice from '../../components/ErrorNotice'
import { Btn, Card } from '../../components/ui'
import { useKiroPrerequisite } from '../../hooks/useKiroPrerequisite'
import { useViewerIsNotOwner } from '../../hooks/sharedCrew/useSharedCrew'
import { i18nT } from '../../i18n/t'

/**
 * A signed-out turn that kiro-cli's own sign-in can fix: one line, then the
 * welcome screen's two kiro-cli sign-in commands and its Check again. Status,
 * commands and re-read are the welcome screen's own pieces
 * (`useKiroPrerequisite`, `KiroCliSignInCommands`), and the shared status decides
 * whether the commands show: only while it says kiro-cli is installed and not
 * signed in, the welcome screen's own condition. A failed read, or a status that
 * cannot name the commands, shows the row's own text, which names the same ones.
 *
 * *crewSignIn* is the turn that ran through kiro-cli's relay, which can run on
 * either sign-in: the row also offers the Sign in button that opens the shared
 * dialog, and keeps that button alone once kiro-cli reads signed in. A Shared
 * Crew teammate reads the Crew's-owner notice in that button's place, under
 * "This Crew isn't signed in to Kiro" in place of the row's text and the commands.
 *
 * A Check sign-in again that finds kiro-cli signed in leaves one line in the row's
 * place: signed in, send the message again.
 */
export default function KiroCliSignInRow({
  fallback,
  crewSignIn = false,
}: {
  fallback: string
  crewSignIn?: boolean
}) {
  const { statusQuery, checkAgain, checking } = useKiroPrerequisite({ poll: false })
  const [open, setOpen] = useState(false)
  // Set when this row's own Check sign-in again answered signed in: only that
  // probe of the host, never the boot-time latch, may say the sign-in works again.
  const [checked, setChecked] = useState(false)
  // Kiro Crew's own sign-in is the Crew's owner's: a teammate is not offered it.
  const { notOwner } = useViewerIsNotOwner()
  const status = statusQuery.data
  // The row's way out. Check sign-in again (the welcome screen's primary) stays the
  // one primary; on the relay Kiro Crew's own sign-in follows it as the outlined
  // fallback after "or". On a phone the two stack, so neither label wraps.
  // Under the signed-in line it stays that named fallback: a primary "Sign in" there
  // would contradict the line.
  const actions = (checkable: boolean, crewIsFallback = checkable) => {
    const crew = crewSignIn && !notOwner ? (
      <>
        <Btn
          primary={!crewIsFallback}
          className={crewIsFallback ? 'rounded-lg px-4 min-h-9 text-sm font-semibold whitespace-nowrap' : undefined}
          onClick={() => setOpen(true)}
          data-testid="kiro-sign-in-open"
        >
          {i18nT(crewIsFallback ? 'components.kiroSignInPrompt.use_crew_sign_in' : 'components.kiroSignInPrompt.sign_in')}
        </Btn>
        <KiroSignInDialog open={open} onOpenChange={setOpen} reauth />
      </>
    ) : null
    if (!checkable && !crew) return null
    const check = (
      <KiroCliCheckAgain
        installed
        busy={checking}
        onClick={() => void checkAgain().then(s => setChecked(!!s?.installed && !!s.authenticated))}
      />
    )
    return (
      <div className="mt-3 flex flex-col items-start gap-2 sm:flex-row sm:items-center sm:gap-3">
        {checkable && crew ? (
          <Trans
            i18nKey="components.kiroSignInPrompt.check_or_crew"
            components={{ check, or: <span className="text-[13px] text-muted" />, signin: <>{crew}</> }}
          />
        ) : checkable ? check : crew}
      </div>
    )
  }
  const ownerOnly = crewSignIn && notOwner
    ? <SignInOwnerOnly className="mt-2" text={i18nT('components.kasLogin.crew_owner_only')} />
    : null
  // The commands run on the Crew's machine, which a teammate on the relay cannot reach.
  const commandsShow = !!status && status.installed && !status.authenticated && !(crewSignIn && notOwner)
  // The turn's text tells them to sign in; a teammate on the relay reads the Crew's state.
  const text = crewSignIn && notOwner ? i18nT('components.kasLogin.crew_signed_out') : fallback
  // A status read that failed (a Check again, or the first read) says the check
  // did not run, under the row's own buttons; any last answer stays on screen.
  const recheckFailed =
    statusQuery.isError ? (
      <ErrorNotice
        className="mt-3"
        variant="inline"
        title={i18nT('components.kiroPrerequisiteGate.we_could_not_check_kiro_cli')}
        message={statusQuery.error?.message || i18nT('components.kiroPrerequisiteGate.the_gateway_returned_an_unexpected_error')}
        noHandoffReason="the chat agent runs on the kiro-cli sign-in this row reports as signed out, so a chat it opens fails the same way"
        testId="kiro-cli-sign-in-recheck-error"
      />
    ) : null
  // The row is the failed turn's record, so it never renders nothing. Without a
  // status that names the commands (still loading, a failed read, a viewer's
  // redacted not-installed status), or with one that still reads signed in (the
  // status is only re-probed at boot and on Check again, so a mid-session expiry
  // can leave it stale), it keeps the row's own text, which names the same
  // commands, with Check sign-in again where kiro-cli is installed and, on a relay
  // Kiro Crew's sign-in starts, the Sign in fallback.
  // A Check sign-in again that found kiro-cli signed in: the row says so and that
  // the turn is sent again by hand, in place of the failed turn's text and Check
  // button. On the relay the failed sign-in may be Kiro Crew's own, so its outlined
  // fallback button (or a teammate's owner notice) stays under the line.
  const signedIn = checked && !statusQuery.isError && !!status?.installed && status.authenticated
  // First child of every card below, so it is already mounted, empty, when the line
  // arrives: a screen reader announces only a change inside a live region it knows.
  const signedInLine = (
    <div aria-live="polite" data-testid="kiro-cli-sign-in-live">
      {signedIn && (
        <p className="m-0 text-[13px] leading-5 text-text-strong" data-testid="kiro-cli-sign-in-ok">
          <CheckCircle2 size={14} className="lucide-inline text-ok mr-1" aria-hidden="true" />
          {i18nT('pages.chat.errorCard.kiro_cli_signed_in')}
        </p>
      )}
    </div>
  )
  if (signedIn) {
    return (
      <Card className="mb-0 p-3 self-center w-full max-w-full min-w-0" data-testid="error-card" data-kiro-cli-sign-in="true">
        {signedInLine}
        {actions(false, true)}
        {ownerOnly}
      </Card>
    )
  }
  if (!commandsShow) {
    const checkable = !!status?.installed
    return (
      <Card className="mb-0 p-3 self-center w-full max-w-full min-w-0" data-testid="error-card" data-kiro-cli-sign-in="true">
        {signedInLine}
        <p className="m-0 text-[13px] leading-5 text-text-strong" style={{ overflowWrap: 'anywhere' }}>{text}</p>
        {actions(checkable)}
        {ownerOnly}
        {recheckFailed}
      </Card>
    )
  }
  return (
    <Card className="mb-0 p-3 self-center w-full max-w-full min-w-0" data-testid="error-card" data-kiro-cli-sign-in="true">
      {signedInLine}
      <p className="m-0 text-[13px] leading-5 text-text-strong">
        {i18nT('pages.chat.errorCard.kiro_cli_signed_out')}
      </p>
      <div className="mt-2">
        <SignInCommands status={status} compact />
      </div>
      {actions(true)}
      {ownerOnly}
      {recheckFailed}
    </Card>
  )
}
