/** The sidebar's one folder create / settings modal. Its submit awaits the
 *  write and closes only on success, and an edit sends only the fields the
 *  person touched. */
import type React from 'react'
import { useQuery } from '@tanstack/react-query'
import { api } from '../../api/client'
import type FolderConfigModalComponent from '../../components/FolderConfigModal'
import { lazyRetry } from '../../components/lazyRetry'
import LazyModalFrame from '../../components/LazyModalFrame'
import { i18nT } from '../../i18n/t'
import { foldByName } from '../../hooks/useAgents'
import { requestFolderReveal } from '../../store/chatSlice'
import { isInstancesDisabledError } from '../../utils/instancesDisabled'
import { safeSetItem } from '../../utils/safeStorage'
import { FLAT_VIEW_LS_KEY } from './persistence'
import type { FolderModalTarget, SidebarScope } from './scope'

/** The folder's own directory's roster, folded to one row per name like the
 *  sidebar's. Module-level so its identity is stable across renders. */
const loadProjectAgents = async (projectDir: string) =>
  foldByName((await api.agentCatalog(undefined, projectDir)).agents ?? [])

/** The modal, fed the crew list *Send a copy to* already reads (same query key,
 *  so no extra request). The gateway's own `instances_disabled` 403 (Instances
 *  off) just leaves it empty, which hides the Default destination crew picker;
 *  any other failure reaches the modal, so the field says the list did not load
 *  instead of vanishing as if no crew were registered. */
// The modal loads when a folder is first created or edited: the sidebar draws
// none of it until then. A chunk that fails to load shows its notice at the top
// of the page (LazyModalFrame). No hand-off: the composer may hold an unsent draft.
const FolderConfigModal = lazyRetry(() => import('../../components/FolderConfigModal'), {
  layout: 'block',
  title: () => i18nT('components.folderConfigModal.load_failed'),
  scope: 'folder-config-modal',
  askAgent: false,
})

function FolderConfigModalWithCrews(props: React.ComponentProps<typeof FolderConfigModalComponent>) {
  const { data, error, refetch } = useQuery({
    queryKey: ['instances'],
    queryFn: () => api.listInstances(),
    staleTime: 30_000,
    retry: false,
  })
  return (
    <LazyModalFrame open={props.open} onClose={props.onClose}>
      <FolderConfigModal
        {...props}
        destinationCrews={data?.instances ?? []}
        globalDestinationCrew={data?.default_destination ?? ''}
        destinationCrewsFailed={!!error && !isInstancesDisabledError(error)}
        onRetryDestinationCrews={() => { void refetch() }}
      />
    </LazyModalFrame>
  )
}

/** The modal for the folder the sidebar targets. */
export function renderFolderModal(shell: SidebarScope, folderModal: FolderModalTarget): React.ReactNode {
  const { createFolderMutation, defaultAgent, dispatch, flatView, folders, hideEmptyFolders, installedAgents, refetchTags, setFlatView,
    setFolderModal, tagsData, tagsQueryFailed, updateFolderMutation } = shell
  return (
        <FolderConfigModalWithCrews
          open={true}
          mode={folderModal.mode}
          parentId={folderModal.mode === 'create' ? folderModal.parentId : undefined}
          folder={folderModal.mode === 'edit' ? folders.find(f => f.id === folderModal.folderId) : undefined}
          folders={folders}
          installedAgents={installedAgents}
          loadProjectAgents={loadProjectAgents}
          globalDefaultAgent={defaultAgent}
          availableTags={tagsData}
          availableTagsFailed={tagsQueryFailed}
          onRetryTags={() => { void refetchTags() }}
          onClose={() => setFolderModal(null)}
          // Auto-generate shows the emoji before Save. Nothing is
          // stored until Save sends it as the folder's `icon`.
          onPreviewIcon={folderModal.mode === 'edit'
            ? async (name, avoid) => (await api.previewChatFolderIcon(folderModal.folderId, name, avoid)).icon
            : undefined}
          onSubmit={async draft => {
            // AWAIT the mutation and only close on success. The backend rejects a
            // free-typed project_dir (not absolute / not an existing directory /
            // sensitive) and a multi-emoji icon with a 400; closing optimistically
            // discarded the whole draft with no feedback. Rethrowing lets the modal
            // stay open and render the reason.
            if (folderModal.mode === 'create') {
              const created = await createFolderMutation.mutateAsync({
                name: draft.name,
                parentId: folderModal.parentId || undefined,
                projectDir: draft.projectDir,
                defaultAgent: draft.defaultAgent,
                defaultDestinationCrew: draft.defaultDestinationCrew,
                defaultPrompt: draft.defaultPrompt,
                chatExpiryHours: draft.chatExpiryHours.trim() ? Number(draft.chatExpiryHours) : undefined,
                color: draft.color,
                icon: draft.icon,
                tags: draft.tags,
                steeringDirs: draft.steeringDirs,
              })
              // Creating a folder while flat view is on would otherwise appear
              // to do nothing (flat rendering skips folder blocks in both the
              // list and the board columns). Exit flat view so the new folder
              // is visible, whichever entry point created it.
              if (flatView) {
                setFlatView(false)
                safeSetItem(FLAT_VIEW_LS_KEY, '0')
              }
              // A subfolder lands inside its parent, and a collapsed parent would
              // hide it, so the create looked like it had done nothing. The folder
              // reveal opens the parent and every collapsed ancestor, scrolls the
              // new row into view and flashes it. A new folder is also empty, so
              // with empty folders hidden it would vanish the moment it lands; the
              // reveal keeps it shown for this visit.
              const createdId = (created as { id?: unknown } | null)?.id
              if ((folderModal.parentId || hideEmptyFolders) && typeof createdId === 'string' && createdId) {
                dispatch(requestFolderReveal(createdId))
              }
            } else {
              // Build the PATCH from what the USER edited (draft.touched, measured
              // against what the modal opened with) — NOT from a diff against live
              // cache, whose shape would revert any field another client changed
              // mid-edit.
              const touched = new Set(draft.touched)
              const body: Record<string, unknown> = {}
              if (touched.has('name')) body.name = draft.name
              if (touched.has('projectDir')) body.project_dir = draft.projectDir
              if (touched.has('defaultAgent')) body.default_agent = draft.defaultAgent
              // '' clears the override back to the global default destination.
              if (touched.has('defaultDestinationCrew')) body.default_destination_crew = draft.defaultDestinationCrew
              // '' clears the prompt: new chats here start with an empty composer.
              if (touched.has('defaultPrompt')) body.default_prompt = draft.defaultPrompt
              // null clears it: the folder then follows its parent, else the global setting.
              if (touched.has('chatExpiryHours')) body.chat_expiry_hours = draft.chatExpiryHours.trim() ? Number(draft.chatExpiryHours) : null
              // '' is a legitimate color instruction: it clears back to gray.
              if (touched.has('color')) body.color = draft.color
              // regenerate_icon and a manual icon are mutually exclusive on the
              // backend; the modal keeps them exclusive in the draft, and this
              // branch keeps them exclusive on the wire.
              // A previewed icon arrives here as a plain `icon` edit.
              if (draft.regenerateIcon) {
                body.regenerate_icon = true
              } else if (touched.has('icon')) {
                // '' clears back to the default glyph.
                body.icon = draft.icon
              }
              // An empty array is a legitimate instruction too: it clears the
              // folder's tags.
              if (touched.has('tags')) body.tags = draft.tags
              // '' / [] clears here as well: PATCH steering_dirs:[] removes the
              // folder's extra steering directories (server resolves effective
              // dirs from folder_id, so nothing resolved is sent).
              if (touched.has('steeringDirs')) body.steering_dirs = draft.steeringDirs
              if (Object.keys(body).length > 0) {
                await updateFolderMutation.mutateAsync({ id: folderModal.folderId, body })
              }
            }
            setFolderModal(null)
          }}
        />
  )
}
