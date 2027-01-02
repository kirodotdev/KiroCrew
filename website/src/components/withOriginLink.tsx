import { Fragment, type ReactNode } from 'react'

import {
  CONFIG_UNREADABLE_URL,
  configUnreadableAnswersMessage,
  configUnreadableMessage,
  configUnreadableSetupMessage,
  FILE_PENDING_REVIEW_URL,
  filePendingReviewMessage,
  filePendingReviewOutsideAppMessage,
} from '../api/apiError'
import { useInAppLinks, useOutsideAppExit } from './InAppLinks'
import { addressNamedByMessage } from '../api/edgeAuthChallenge'
import { i18nT } from '../i18n/t'

/**
 * Render an error message, linking the address it names -- if it names one.
 *
 * A save refused for a file with a change waiting for review gets a link to that
 * review instead (see the first branch). Otherwise only ONE produced message does:
 * the framed proxy challenge, which has to carry an address because a nested pane
 * cannot complete a sign-in inside itself and its reader cannot see the address bar (that shows the outer dashboard's URL). As inert
 * text that address has to be hand-copied at the moment the reader is locked out.
 *
 * Which message that is belongs to the producer, not here: `addressNamedByMessage`
 * answers null for everything else, so an error whose text the far side authored cannot
 * become a link no matter what it contains. A general URL linkifier would be unsafe --
 * `friendlyErrText` passes server-authored text through, so a hostile 403 body naming a
 * same-origin action route would be offered to the reader as something to click.
 *
 * The one other address it links is the App Kit manifest reference, matched by exact
 * address (`MANIFEST_REFERENCE_ADDRESS`), because the gateway's ignored-manifest-key
 * warning cites it and a reader has to follow it.
 */
export function withOriginLink(message: string): ReactNode {
  // The other produced message that points somewhere: a save refused because its
  // file has a change waiting for review. Matched by exact equality with the
  // message `friendlyErrText` produced for that code, so no server text can
  // become this link; the target is a fixed in-app route.
  if (message === filePendingReviewMessage()) {
    return <RecoveryNotice kind="pending" message={message} />
  }
  // Same rule for a save refused because config.json does not parse: the link
  // opens the bell note that names the line to fix. Customize step 2 shows its
  // own wording of that refusal, linked the same way.
  if (
    message === configUnreadableMessage()
    || message === configUnreadableAnswersMessage()
    || message === configUnreadableSetupMessage()
  ) {
    return <RecoveryNotice kind="config" message={message} />
  }
  return originLinked(message)
}

/**
 * An in-app recovery link and the sentence it follows. The link is offered only
 * inside the app (`useInAppLinks`): on a screen drawn before it, the new tab
 * opens that same screen again, so a config.json refusal there keeps its
 * sentence alone (the screens before the app name the file and the line
 * themselves, `outsideAppSaveFailureText`) and a pending change gets its
 * outside-the-app sentence.
 */
function RecoveryNotice({ kind, message }: { kind: 'pending' | 'config'; message: string }) {
  const inApp = useInAppLinks()
  const exit = useOutsideAppExit()
  if (!inApp) {
    return <>{kind === 'config' ? message : filePendingReviewOutsideAppMessage(exit)}</>
  }
  return (
    <>
      {message}{' '}
      {/* A new tab: the page that failed may hold answers only in memory (the
          Customize window does), and leaving it in place would drop them. */}
      <a
        href={kind === 'config' ? CONFIG_UNREADABLE_URL : FILE_PENDING_REVIEW_URL}
        target="_blank"
        rel="noopener noreferrer"
        className="underline hover:no-underline"
      >
        {i18nT(kind === 'config' ? 'components.errorNotice.open_config_note' : 'components.errorNotice.review_pending_change')}
      </a>
    </>
  )
}

/**
 * The one address a produced message may name besides the proxy origin: the App Kit
 * manifest reference the gateway cites in its ignored-manifest-key warning. Matched
 * by exact address (this repository's file on `main`, with an optional lowercase
 * section anchor), never by a general URL pattern, so server text cannot become a
 * link to anywhere else.
 */
const MANIFEST_REFERENCE_ADDRESS = /(https:\/\/github\.com\/kirodotdev\/KiroCrew\/blob\/main\/docs\/app-kit\/manifest-reference\.md(?:#[a-z-]+)?)(?![#\w-])/

/**
 * The address itself is the link text, so what the reader sees is where it goes. It
 * wraps like the text around it, and every piece of it stays inside the one link.
 */
function manifestReferenceLinked(message: string): ReactNode {
  const parts = message.split(MANIFEST_REFERENCE_ADDRESS)
  if (parts.length === 1) return message
  return (
    <>
      {parts.map((part, i) => (i % 2 === 0
        ? <Fragment key={i}>{part}</Fragment>
        : (
          <a
            key={i}
            href={part}
            target="_blank"
            rel="noopener noreferrer"
            className="underline hover:no-underline"
          >
            {part}
          </a>
        )))}
    </>
  )
}

function originLinked(message: string): ReactNode {
  const origin = addressNamedByMessage(message)
  if (origin === null) return manifestReferenceLinked(message)

  const at = message.indexOf(origin)
  if (at < 0) return message
  const parts = [
    message.slice(0, at),
    <a
      key="origin"
      href={origin}
      target="_blank"
      rel="noopener noreferrer"
      className="underline hover:no-underline"
    >
      {origin}
    </a>,
    message.slice(at + origin.length),
  ]
  return <>{parts.map((part, i) => <Fragment key={i}>{part}</Fragment>)}</>
}
