/**
 * The credentials row names commands the reader pastes into a terminal, built
 * around a name the gateway read from the AWS config: the missing profile, or
 * the credential_process helper. A real POSIX shell must read that name back as
 * one argument, byte for byte, whatever characters it holds, and must run
 * nothing hidden in it. A plain name reads as typed.
 */
import { execFileSync } from 'node:child_process'
import { describe, expect, it } from 'vitest'

import type { CloudPreflight } from '../api/client'
import { awsCredentialCauseCopy, credentialHelperMissingSentence } from '../pages/settings/remoteCrewPluginRefusal'

/** The argv `/bin/sh` builds from `command`, printed NUL-separated by printf. */
function shellWords(command: string): string[] {
  const out = execFileSync('/bin/sh', ['-c', 'eval "set -- $1"; printf "%s\\0" "$@"', 'sh', command], { encoding: 'utf8' })
  return out.split('\0').slice(0, -1)
}

// The commands are POSIX shell text, checked by a real /bin/sh.
const describeOnPosix = describe.skipIf(process.platform === 'win32')

function profileCommands(profile: string): { sso: string; configure: string } {
  const copy = awsCredentialCauseCopy({ reachable: false, cause: 'profile_not_found', profile_missing: profile } as CloudPreflight, 'us-east-1')
  const match = /Run (.+) \(or (.+)\) there to create it, then re-check\.$/s.exec(copy?.failure ?? '')
  if (!match) throw new Error(`no commands in ${JSON.stringify(copy?.failure)}`)
  return { sso: match[1], configure: match[2] }
}

// Each payload, if read as shell text, would split the word, end the command
// or print a marker, so a bare name changes the argv the shell builds.
const AWKWARD_NAMES = [
  'my profile',
  "it's",
  '"double"',
  'a$HOME',
  'x;echo injected',
  'x`echo injected`',
  '$(echo injected)',
  'tab\there',
]

describeOnPosix('the profile_not_found commands', () => {
  it('leaves a plain name as typed', () => {
    expect(profileCommands('kirocrew-test')).toEqual({
      sso: 'aws configure sso --profile kirocrew-test',
      configure: 'aws configure --profile kirocrew-test',
    })
  })

  it.each(AWKWARD_NAMES)('passes %j to the AWS CLI as one argument', (name) => {
    const { sso, configure } = profileCommands(name)
    expect(shellWords(sso)).toEqual(['aws', 'configure', 'sso', '--profile', name])
    expect(shellWords(configure)).toEqual(['aws', 'configure', '--profile', name])
  })

  it('joins a name that starts with a dash to the flag, so it is not read as another flag', () => {
    const { sso, configure } = profileCommands('-dash')
    expect(shellWords(sso)).toEqual(['aws', 'configure', 'sso', '--profile=-dash'])
    expect(shellWords(configure)).toEqual(['aws', 'configure', '--profile=-dash'])
  })
})

describeOnPosix('the credential helper which command', () => {
  it.each(['sso-cred-helper', ...AWKWARD_NAMES])('passes %j to which as one argument', (name) => {
    const match = /run (.+) in a terminal on the computer/s.exec(credentialHelperMissingSentence(name))
    if (!match) throw new Error('no which command in the sentence')
    expect(shellWords(match[1])).toEqual(['which', name])
  })
})
