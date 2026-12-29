import { CrewApiError } from '@aws/kiro-crew';

/**
 * Why calls to the Kiro Crew stopped working, in the terms a person acts on.
 *
 * - `revoked`: the owner revoked the app's access or turned third-party access off. Connect again.
 * - `paused`: the grant is paused; it answers again once it is resumed. Waiting for a retry does not help.
 * - `signed_out`: the credential is missing or expired. The app's server refreshes it or connects again.
 * - `unreachable`: no answer came back at all, or the app's own server answered with error code
 *   `unreachable` because Kiro Crew gave it no answer.
 */
export type ConnectionProblem = 'revoked' | 'paused' | 'signed_out' | 'unreachable';

/** The connection problem an error from a Crew API call stands for, if it stands for one. */
export function connectionProblem(error: unknown): ConnectionProblem | undefined {
  if (error instanceof CrewApiError) {
    switch (error.code) {
      case 'token_revoked':
      case 'third_party_disabled':
        return 'revoked';
      case 'grant_paused':
      case 'connector_definition_changed':
        return 'paused';
      case 'unreachable':
        return 'unreachable';
      case 'invalid_token':
        return 'signed_out';
      default:
        return error.status === 401 ? 'signed_out' : undefined;
    }
  }
  // fetch rejects with a TypeError when the request got no answer.
  return error instanceof TypeError ? 'unreachable' : undefined;
}
