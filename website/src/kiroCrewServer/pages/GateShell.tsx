/**
 * The full-screen frame of the signed-out screens (sign-in, first-boot setup,
 * set a password): the first-run shell's scrim, panel and accent aside
 * (`OnboardingChapterShell`'s `ShellAside`, with its floating ghosts), exactly
 * as the dashboard's own Kiro sign-in gate (`KasLoginGate`) composes them.
 */
import type { ReactNode } from 'react'
import { PANEL_CLASS, SCRIM_CLASS, SECTION_CLASS, ShellAside, type ShellAsideCopy } from '../../components/OnboardingChapterShell'
import { FileMenuResultToastFrame } from '../../components/notifications/FileMenuResultToast'

export function GateShell({ aside, children, testId }: { aside: ShellAsideCopy; children: ReactNode; testId?: string }) {
  return (
    <main className={SCRIM_CLASS} aria-label={aside.ariaLabel} data-testid={testId}>
      <div className={PANEL_CLASS}>
        <ShellAside copy={aside} />
        <section className={SECTION_CLASS}>
          <div className="flex min-h-0 flex-1 flex-col overflow-y-auto">
            <div className="my-auto w-full px-6 py-8 sm:px-10 sm:py-10">
              <div className="mx-auto w-full max-w-md">{children}</div>
            </div>
          </div>
        </section>
      </div>
      <FileMenuResultToastFrame />
    </main>
  )
}

/** The headline block every gate screen opens with: a mark, an eyebrow, a title, a line. */
export function GateHeading({ mark, eyebrow, title, hint }: { mark: ReactNode; eyebrow: string; title: string; hint?: string }) {
  return (
    <div className="mb-7">
      {mark}
      <p className="mt-6 text-[12px] font-bold uppercase tracking-[0.16em] text-accent">{eyebrow}</p>
      <h1 className="mt-2 text-3xl font-bold tracking-tight text-text-strong">{title}</h1>
      {hint && <p className="mt-2 text-sm text-muted">{hint}</p>}
    </div>
  )
}

/** A labelled text field of a gate form. */
export function GateField({ label, children, hint }: { label: string; children: ReactNode; hint?: string }) {
  return (
    <label className="flex flex-col gap-1.5">
      <span className="text-[13px] font-semibold text-text">{label}</span>
      {children}
      {hint && <span className="text-[12px] text-muted">{hint}</span>}
    </label>
  )
}
