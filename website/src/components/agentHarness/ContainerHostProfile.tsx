import { ExternalLink } from 'lucide-react'
import { Trans } from 'react-i18next'
import { i18nT } from '../../i18n/t'
import { CONTAINER_HOST_PROFILE_GUIDE_URL } from '../../utils/docsLink'
import { CopyCommand } from './CopyCommand'

/** Commands and file names inside a translated sentence. */
const code = <code className="whitespace-nowrap font-mono" />

/** A block of commands. Long lines wrap, so the reader sees the whole command before they run it. */
const BLOCK = 'whitespace-pre-wrap [overflow-wrap:anywhere]'

/** The line of `compose.yaml` to change: a literal to type, so no translation holds it. */
const COMPOSE_LINE = '- apparmor:kirocrew-docker'

/**
 * The fix for a `container_apparmor_userns` remedy: `kirocrew service install` cannot
 * reach the host of a container, so the reader loads the profile there and starts a
 * container that names it. The Docker guide's "Hosts that restrict user namespaces"
 * section carries the same commands.
 *
 * Compose and `docker run` each get their own command: Compose prefixes the volume with
 * the project name, so a plain `docker run` would start with none of the reader's data.
 * `--volumes-from` keeps the volumes whatever their names are, and the rename keeps data
 * that is in no volume. The steps are chained, and the rename comes before the stop, so
 * a failed download or a `kirocrew-old` that already exists leaves the gateway running.
 */
export function ContainerHostProfile() {
  return (
    <>
      <ol className="list-decimal space-y-3 ps-5">
        <li>
          {i18nT('components.kiroPrerequisiteGate.remedy_container_apparmor_userns')}
          <CopyCommand>
            <code className={BLOCK}>{`sudo tee /etc/apparmor.d/kirocrew-docker >/dev/null <<'EOF'
abi <abi/4.0>,
include <tunables/global>

profile kirocrew-docker flags=(unconfined) {
  userns,
}
EOF
sudo apparmor_parser -r /etc/apparmor.d/kirocrew-docker`}</code>
          </CopyCommand>
        </li>
        <li>
          {i18nT('components.kiroPrerequisiteGate.remedy_container_apparmor_start')}
          <ul className="mt-2 list-disc space-y-3 ps-5">
            <li>
              <Trans
                i18nKey="components.kiroPrerequisiteGate.remedy_container_apparmor_compose"
                values={{ line: COMPOSE_LINE }}
                components={{ code }}
              />
              <CopyCommand>
                <code>docker compose up -d</code>
              </CopyCommand>
            </li>
            <li>
              <Trans i18nKey="components.kiroPrerequisiteGate.remedy_container_apparmor_run" components={{ code }} />
              <CopyCommand>
                <code className={BLOCK}>{`curl -fsSL https://raw.githubusercontent.com/kirodotdev/KiroCrew/main/docker/seccomp/kirocrew-seccomp.json \\
  -o kirocrew-seccomp.json &&
docker rename kirocrew kirocrew-old &&
docker stop kirocrew-old &&
docker run -d --name kirocrew \\
  --volumes-from kirocrew-old \\
  -p 127.0.0.1:5476:5476 \\
  --security-opt apparmor=kirocrew-docker \\
  --security-opt seccomp=kirocrew-seccomp.json \\
  ghcr.io/kirodotdev/kirocrew:stable`}</code>
              </CopyCommand>
            </li>
          </ul>
        </li>
      </ol>
      <a
        className="mt-2 inline-flex items-center gap-1.5 text-[13px] font-medium text-accent hover:underline focus-ring"
        href={CONTAINER_HOST_PROFILE_GUIDE_URL}
        rel="noopener noreferrer"
        target="_blank"
      >
        {i18nT('components.kiroPrerequisiteGate.remedy_container_apparmor_guide')}
        <ExternalLink className="lucide-inline" />
      </a>
    </>
  )
}
