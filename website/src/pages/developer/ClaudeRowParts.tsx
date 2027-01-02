/** The two sentences of the Claude Code row that hold an element inside their text. */
import type { ReactNode } from 'react'
import { Trans } from 'react-i18next'

/** Where to run *run* to sign in to Claude Code. */
export function ClaudeSignIn({ run }: { run: string }) {
  return (
    <p data-testid="agent-harness-sign-in" className="m-0 text-[13px] leading-relaxed text-text">
      <Trans i18nKey="pages.developer.agentBackendTab.claude_sign_in" components={{ run: <code>{run}</code> }} />
    </p>
  )
}

/** The Kiro Crew agent settings Claude Code does not apply; *children* are the list items. */
export function ClaudeSettingsIgnored({ children }: { children: ReactNode }) {
  return (
    <div className="mt-3 text-[12px] font-semibold leading-relaxed text-muted">
      <Trans
        i18nKey="pages.developer.agentBackendTab.claude_settings_ignored"
        components={{ list: <ul className="mt-0.5 mb-0 list-disc pl-4 space-y-0.5 font-normal">{children}</ul> }}
      />
    </div>
  )
}
