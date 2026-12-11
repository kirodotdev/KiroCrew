/**
 * CrewEditorModal — the crewmate editor entry point. It mounts
 * CrewEditorNextDialog, the single crewmate editing experience, on both the
 * Crewmates page and Customize > Crewmates.
 *
 * It is driven by the CrewEditorController the host builds with useCrewEditor.
 * This component is the lazy-split boundary both hosts import, so the editor
 * code stays off the main App chunk.
 */
import CrewEditorNextDialog, { type NextSection } from './CrewEditorNextDialog'
import type { CrewEditorController } from './useCrewEditor'

export type { NextSection as CrewEditorSectionKey }

export default function CrewEditorModal({ ctl, initialSection, onSectionChange, onOpenProfile, settingsSlotKey }: {
  ctl: CrewEditorController
  /** The edited bot's confirmed chat, when the host has one (the Settings section). */
  settingsSlotKey?: string | null
  initialSection?: NextSection
  onSectionChange?: (section: NextSection | null) => void
  onOpenProfile?: (name: string) => void
}) {
  return <CrewEditorNextDialog ctl={ctl} initialSection={initialSection} onSectionChange={onSectionChange} onOpenProfile={onOpenProfile} settingsSlotKey={settingsSlotKey} />
}
