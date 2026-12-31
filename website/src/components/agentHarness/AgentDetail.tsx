import { ArrowRight, ExternalLink, RefreshCw } from 'lucide-react'
import { Trans } from 'react-i18next'

import type { AcpBackendProbe } from '../../api/client'
import { Btn, SendBtn } from '../ui'
import InfoTip from '../InfoTip'
import { CopyCommand } from './CopyCommand'
import { InstallToolPrerequisite } from './InstallToolPrerequisite'
import { localizedServerCopy } from './serverCopy'
import { fmtList } from '../../i18n/format'
import { i18nT } from '../../i18n/t'

/** Where the npm install hint sends a host that has no Node.js (npm ships with it). */
const NODE_DOWNLOAD_URL = 'https://nodejs.org/en/download'

/**
 * The detail of a harness whose components are absent from the gateway host:
 * what to install, the command that installs it, and what to press afterwards.
 *
 * The missing components are named only when there is no command to run:
 * beside `npm install -g @zed-industries/claude-code-acp` a "Missing:
 * claude-acp" line names a second thing, and the reader second-guesses which
 * one to install. Kiro CLI is the case with components and no one-liner — it is
 * installed from its own docs, so the probe sends `""` rather than an invented
 * command.
 *
 * A harness on the wrong release (`found_version`) is installed, so the first
 * line says which release this host has instead of "Install it": the command
 * below replaces it with the verified one.
 *
 * A harness whose own CLI resolves while its ACP adapter does not
 * (`present_components`) is not "Install Codex": the first line names the
 * adapter, and the next one says the CLI was found, so a reader who has the CLI
 * does not go and reinstall it.
 *
 * An `npm ...` command gets one more line naming Node.js and linking its
 * download page: npm ships with Node.js, so on a host without it the command
 * fails with "npm: command not found" and nothing else on the card says why.
 * A curl installer or an empty command needs no Node.js, so they get no line.
 *
 * A command that needs a tool the host lacks (`install_tool_missing`, goose's
 * `bzip2`) comes second: the tool and the commands that install it go first.
 *
 * `install_instructions` are steps no one command performs (Google Antigravity's
 * archive download): shown as text under the missing components, never copyable,
 * in the dashboard's language when the catalog knows the sentence (`serverCopy.ts`).
 *
 * `installGuideUrl` is for a harness with no one-liner (Kiro CLI): without it the
 * card says "Install it" and gives the reader nothing to install it with.
 */
export function AgentInstallDetail({ name, probe, installGuideUrl }: { name: string; probe: AcpBackendProbe; installGuideUrl?: string }) {
  const cliFound = (probe.present_components?.length ?? 0) > 0
  return (
    <>
      {probe.install_tool_missing && <InstallToolPrerequisite tool={probe.install_tool_missing} />}
      <p className="text-[13px] font-medium text-text">
        {probe.found_version
          ? i18nT('components.kiroPrerequisiteGate.agent_wrong_version_detail', {
              name,
              version: probe.found_version,
            })
          : cliFound
            ? i18nT('components.kiroPrerequisiteGate.agent_install_adapter_on_host', {
                name,
                components: fmtList(probe.missing_components, { style: 'narrow' }),
              })
            : i18nT('components.kiroPrerequisiteGate.agent_install_on_host', { name })}
      </p>
      {cliFound && (
        <p className="text-[12px] text-muted">
          {i18nT('components.kiroPrerequisiteGate.agent_cli_found', { name })}
        </p>
      )}
      {probe.install_command ? (
        <>
          <CopyCommand>
            <code>{probe.install_command}</code>
          </CopyCommand>
          {probe.install_command.startsWith('npm ') && (
            <p className="text-[12px] leading-relaxed text-muted">
              <Trans
                i18nKey="components.kiroPrerequisiteGate.agent_install_needs_node"
                components={[
                  // eslint-disable-next-line jsx-a11y/anchor-has-content, jsx-a11y/control-has-associated-label -- `Trans` renders the catalog's <0>Download Node.js</0> text inside it
                  <a
                    key="node"
                    className="text-accent hover:underline focus-ring"
                    href={NODE_DOWNLOAD_URL}
                    rel="noopener noreferrer"
                    target="_blank"
                  />,
                ]}
              />
            </p>
          )}
        </>
      ) : probe.missing_components.length > 0 ? (
        <p className="text-[12px] text-muted">
          {i18nT('components.kiroPrerequisiteGate.agent_missing_components', {
            components: fmtList(probe.missing_components, { style: 'narrow' }),
          })}
        </p>
      ) : null}
      {probe.install_instructions && (
        <p className="text-[12px] leading-relaxed text-muted">{localizedServerCopy(probe.install_instructions)}</p>
      )}
      {!probe.install_command && installGuideUrl && (
        <a
          className="inline-flex items-center gap-1 text-[13px] text-accent hover:underline focus-ring self-start"
          href={installGuideUrl}
          rel="noopener noreferrer"
          target="_blank"
        >
          {i18nT('components.kiroPrerequisiteGate.open_kiro_cli_setup')}
          <ExternalLink size={12} aria-hidden />
        </a>
      )}
      <p className="text-[12px] leading-relaxed text-muted">
        {i18nT('components.kiroPrerequisiteGate.agent_install_then_check', { name })}
      </p>
    </>
  )
}

/**
 * The detail's action row: the ONE control that switches the agent, and — only
 * where a re-check can change the verdict — Check again beside it.
 *
 * `onUse` absent means no Use button at all rather than a dead one: Settings
 * omits it for the harness already in use. `onRecheck` absent means no Check
 * again: there is nothing to re-check on an agent that is installed, ready and
 * allowed to start, and nothing this machine holds decides an option the build
 * never offers. `stillMissing` adds the line saying a finished Check again
 * found the harness missing, so a press that changed nothing shows it ran.
 */
export function AgentDetailActions({
  name,
  onUse,
  useDisabled = false,
  useDescribedBy,
  useHint,
  busy,
  switching,
  onRecheck,
  rechecking,
  stillMissing = false,
}: {
  name: string
  onUse?: () => void
  /** The harness cannot be used right now (absent, cached absent, …). */
  useDisabled?: boolean
  /** Id of the element stating WHY Use is dead, for `aria-describedby`. */
  useDescribedBy?: string
  /** What pressing Use changes: an info tip right after the button, or one line
   *  above the buttons when Check again shares the row. */
  useHint?: string
  /** A switch or re-check is in flight anywhere on the picker: both buttons wait. */
  busy: boolean
  /** The switch is in flight for THIS harness: the label says so. */
  switching: boolean
  onRecheck?: () => void
  rechecking: boolean
  /** The last Check again of this harness finished and its row still reads missing. */
  stillMissing?: boolean
}) {
  // Nothing to press: no row rather than an empty one holding its padding.
  if (!onUse && !onRecheck) return null
  return (
    <div className="flex flex-wrap items-center gap-2 pt-1">
      {/* A row holds at most two controls: beside Check again, what Use changes is
          one line above the buttons instead of a third control. */}
      {onUse && useHint && onRecheck && (
        <p className="m-0 basis-full text-[12px] leading-relaxed text-muted">{useHint}</p>
      )}
      {onUse && (
        <SendBtn
          type="button"
          className="inline-flex items-center gap-1.5 whitespace-nowrap"
          disabled={busy || useDisabled}
          aria-describedby={useDescribedBy}
          onClick={onUse}
        >
          {switching
            ? i18nT('components.kiroPrerequisiteGate.switching_agent')
            : i18nT('components.kiroPrerequisiteGate.use_agent', { name })}
          <ArrowRight className="lucide-inline" />
        </SendBtn>
      )}
      {onUse && useHint && !onRecheck && <InfoTip text={useHint} placement="top" />}
      {onRecheck && (
        <Btn
          type="button"
          className="h-9 rounded-lg px-3 whitespace-nowrap"
          disabled={busy || rechecking}
          onClick={onRecheck}
        >
          <RefreshCw className={`lucide-inline ${rechecking ? 'animate-spin' : ''}`} />
          {i18nT('components.kiroPrerequisiteGate.check_again')}
        </Btn>
      )}
      {onRecheck && stillMissing && <RecheckStillMissing name={name} />}
    </div>
  )
}

/** The answer to a finished Check again that finds the harness missing. */
export function RecheckStillMissing({ name }: { name: string }) {
  return (
    <p role="status" data-testid="agent-recheck-still-missing" className="m-0 basis-full text-[12px] leading-relaxed text-muted">
      {i18nT('components.kiroPrerequisiteGate.agent_recheck_still_missing', { name })}
    </p>
  )
}
