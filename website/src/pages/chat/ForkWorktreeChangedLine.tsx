import { useQuery } from '@tanstack/react-query'

import { api } from '../../api/client'
import { fmtNumber } from '../../i18n/format'
import { i18nT } from '../../i18n/t'

/** The line under "Fork into a new folder" that counts the project's changed files, which the
 *  copy leaves out because it is made from the last commit. It mounts with the More menu, so the
 *  status the Git panel reads is fetched again each time the menu opens. Nothing is drawn while
 *  that read is pending or has failed, or when no file changed. */
export default function ForkWorktreeChangedLine({ project }: { project: string }) {
  const { data, isError } = useQuery({
    queryKey: ['git-status', project],
    queryFn: () => api.projectGitStatus(project),
    staleTime: 0,
    retry: false,
  })
  // A file that is staged and then changed again is listed twice.
  const changed = isError ? 0 : new Set(data?.files?.map(f => f.path)).size
  if (!changed) return null
  return (
    <span data-testid="fork-in-worktree-changed" className="block text-text">
      {i18nT(data?.truncated ? 'pages.chat.assistantMessage.fork_into_new_folder_changed_capped' : 'pages.chat.assistantMessage.fork_into_new_folder_changed', { count: changed, n: fmtNumber(changed) })}
    </span>
  )
}
