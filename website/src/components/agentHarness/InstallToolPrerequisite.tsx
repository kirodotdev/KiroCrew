import { i18nT } from '../../i18n/t'
import { CopyCommand } from './CopyCommand'

/**
 * A tool a harness's Linux installer needs, named above the installer's command.
 *
 * Rendered only when the gateway reports the tool missing: the gateway asks the
 * installer's own question on the host the command runs on, and **Check again**
 * clears it once the tool is installed. The package name is the tool's own name on
 * both package managers. The package commands are `<code>` children, never catalog
 * values, because a translated command cannot be typed.
 */
export function InstallToolPrerequisite({ tool }: { tool: string }) {
  return (
    <div data-testid={`install-tool-missing-${tool}`}>
      <p className="text-[13px] leading-relaxed text-text">
        {i18nT('components.kiroPrerequisiteGate.tool_missing_install_first', { tool })}
      </p>
      <p className="mt-2 text-[12px] font-medium text-muted">
        {i18nT('components.kiroPrerequisiteGate.tool_command_debian_ubuntu')}
      </p>
      <CopyCommand>
        <code>{`sudo apt install ${tool}`}</code>
      </CopyCommand>
      <p className="mt-2 text-[12px] font-medium text-muted">
        {i18nT('components.kiroPrerequisiteGate.tool_command_fedora_rhel')}
      </p>
      <CopyCommand>
        <code>{`sudo dnf install ${tool}`}</code>
      </CopyCommand>
      <p className="mt-2 text-[13px] leading-relaxed text-text">
        {i18nT('components.kiroPrerequisiteGate.tool_needs_administrator', { tool })}
      </p>
    </div>
  )
}
