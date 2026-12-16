/**
 * The Profile card's face as the door to the Bot's avatar: click it, pick in
 * the avatar builder, and Apply saves the Bot. No editor and no second Save.
 *
 * The builder opens from a fresh read of the Bot's record, never a cached one:
 * the stored avatar decides the builder's starting tier and the reaction keys
 * the save hands back, and a stale copy would undo a change made elsewhere.
 * The save sends `avatar` alone, so nothing else on the record moves; the
 * server's owner check on `PUT /api/agents/{name}` still decides who may.
 */
import { lazy, Suspense, useEffect, useState, type ReactNode } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { useTranslation } from 'react-i18next'
import { api } from '../../api/client'
import CrewAvatarButton from '../../components/crew/CrewAvatarButton'
import { avatarDraftFrom, avatarPayloadFor } from '../../components/crew/crewAvatarDraft'
import type { AgentMutationResult } from '../../components/crew/crewFields'
import type { KiroCrewAgent } from '../../components/AgentSelector'
import type { CrewAvatarOverride } from '../../components/CrewAvatar'
import ErrorNotice from '../../components/ErrorNotice'
import { motionsFrom, retiredCarryFrom, retiredCueFrom, soundsFrom } from '../../lib/crewAvatarState'

// Loaded on first open, so the builder stays out of the profile card's chunk.
const CrewAvatarBuilder = lazy(() => import('../../components/CrewAvatarBuilder'))

/** The stored record the open builder started from. */
interface Opened { avatar: unknown; draft: CrewAvatarOverride | null }

interface FaceEditProps {
  /** The Bot's crew name: the record key the save writes. */
  name: string
  /** The face's edge in px, for the button's pencil. */
  size: number
  /** The face the card already draws. */
  children: ReactNode
  /** The builder is open (an unapplied pick) or its save is in flight. */
  onDraftChange?: (dirty: boolean, busy: boolean) => void
}

/** Off (`enabled` false): the face is drawn as it is, with no door. */
export default function CrewProfileFaceEdit({ enabled, ...rest }: FaceEditProps & { enabled: boolean }) {
  return enabled ? <FaceEdit {...rest} /> : <>{rest.children}</>
}

function FaceEdit({ name, size, children, onDraftChange }: FaceEditProps) {
  const { t } = useTranslation()
  const queryClient = useQueryClient()
  const [opened, setOpened] = useState<Opened | null>(null)
  const [reading, setReading] = useState(false)
  const [readError, setReadError] = useState('')
  const [saving, setSaving] = useState(false)
  const [saveError, setSaveError] = useState('')

  // Published to the host's exit guards; cleared when the card unmounts.
  useEffect(() => { onDraftChange?.(!!opened, saving) }, [onDraftChange, opened, saving])
  useEffect(() => () => onDraftChange?.(false, false), [onDraftChange])

  const open = async () => {
    if (reading || opened) return
    setReading(true)
    setReadError('')
    try {
      const roster = await queryClient.fetchQuery<{ agents?: KiroCrewAgent[] }>({
        queryKey: ['kirocrew-agents'],
        queryFn: () => api.kirocrewAgents(),
        staleTime: 0,
      })
      const record = roster?.agents?.find(a => a.name === name)
      if (!record) {
        setReadError(t('pages.membersPage.roster_load_failed'))
        return
      }
      setSaveError('')
      setOpened({ avatar: record.avatar, draft: avatarDraftFrom(record.avatar).draft })
    } catch {
      setReadError(t('pages.membersPage.roster_load_failed'))
    } finally {
      setReading(false)
    }
  }

  const cancel = () => {
    if (saving) return
    setOpened(null)
    setSaveError('')
  }

  const apply = async (next: CrewAvatarOverride | null) => {
    if (!opened || saving) return
    setSaving(true)
    setSaveError('')
    const failed = t('pages.kiroCrewAgentsPage.failed_to_update_agent')
    try {
      // As the editor's Apply does: the pick overrules the stored record,
      // a reset (null) returns to the name-derived face.
      const built = await avatarPayloadFor(name, next, {
        reset: next === null,
        passthrough: null,
        retiredCarry: retiredCarryFrom(opened.avatar),
      })
      if ('error' in built) {
        setSaveError(built.error)
        return
      }
      const r = (await api.updateKirocrewAgent(name, { avatar: built.payload })) as AgentMutationResult | undefined
      if (r?.error) {
        setSaveError(r.error)
        return
      }
      // The same prefix the editor refreshes: the member roster (the face on
      // this card and in the sidebar) and the config both read under it.
      void queryClient.invalidateQueries({ queryKey: ['kirocrew-agents'] })
      void queryClient.invalidateQueries({ queryKey: ['kirocrewConfig'] })
      setOpened(null)
    } catch (e) {
      setSaveError((e instanceof Error && e.message) || failed)
    } finally {
      setSaving(false)
    }
  }

  return (
    <>
      <CrewAvatarButton size={size} onEdit={() => { void open() }} data-testid="crew-profile-face-edit">
        {children}
      </CrewAvatarButton>
      {readError && (
        <ErrorNotice
          variant="inline"
          message={readError}
          askAgent
          onDismiss={() => setReadError('')}
          testId="crew-profile-face-read-error"
        />
      )}
      {opened && (
        <Suspense fallback={null}>
          <CrewAvatarBuilder
            open
            name={name}
            value={opened.draft}
            retiredCue={retiredCueFrom(opened.avatar)}
            savedReactions={{
              motions: motionsFrom(opened.avatar) !== null,
              sounds: soundsFrom(opened.avatar) !== null,
            }}
            applySaves={{ saving, error: saveError, onDismissError: () => setSaveError('') }}
            onCancel={cancel}
            onSave={next => { void apply(next) }}
          />
        </Suspense>
      )}
    </>
  )
}
