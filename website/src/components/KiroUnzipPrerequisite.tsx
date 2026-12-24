import { InstallToolPrerequisite } from './agentHarness/InstallToolPrerequisite'

/**
 * The `unzip` the Linux Kiro CLI installer needs, named above its command.
 *
 * The installer refuses a host without `unzip` before it downloads anything, and
 * a stock Ubuntu image has none, so without this the user's first paste fails.
 * Rendered only when the gateway reports `unzip_missing`.
 */
export function KiroUnzipPrerequisite() {
  return (
    <div data-testid="kiro-gate-unzip-missing">
      <InstallToolPrerequisite tool="unzip" />
    </div>
  )
}
