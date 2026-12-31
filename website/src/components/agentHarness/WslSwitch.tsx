import { i18nT } from '../../i18n/t'
import { CopyCommand } from './CopyCommand'

/** A name safe to paste bare into PowerShell; the gateway sends only these. */
const PLAIN_NAME = /^[A-Za-z0-9._-]{1,64}$/

/**
 * The WSL 1 -> WSL 2 switch for a `wsl_no_user_ns` remedy. With the gateway's
 * own distribution name the command pastes and runs as is; without one it keeps
 * the placeholder and the sentence names `wsl -l -v` (PowerShell reserves `<`).
 */
export function WslSwitch({ distro }: { distro?: string }) {
  const name = distro && PLAIN_NAME.test(distro) ? distro : ''
  return (
    <>
      <p>
        {name
          ? i18nT('components.kiroPrerequisiteGate.remedy_wsl_no_user_ns_named', { distro: name })
          : i18nT('components.kiroPrerequisiteGate.remedy_wsl_no_user_ns')}
      </p>
      <CopyCommand><code>{`wsl --set-version ${name || '<distribution name>'} 2`}</code></CopyCommand>
    </>
  )
}
