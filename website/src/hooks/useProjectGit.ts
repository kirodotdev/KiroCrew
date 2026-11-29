import { useQuery } from '@tanstack/react-query'

import { api } from '../api/client'

/** The git state behind a project chip's branch label, read the same way by
 *  the main chat's composer and a Split View pane's. The user can check out a
 *  different branch outside the dashboard at any time, so this refetches on a
 *  slow interval and on window focus rather than being read once. A failure
 *  (no git, path gone, not a repo) leaves the chip showing the folder name
 *  alone. */
export function useProjectGit(project: string) {
  const { data: projectGit, isError: projectGitError } = useQuery({
    queryKey: ['project-git', project],
    queryFn: () => api.projectGit(project),
    enabled: !!project,
    staleTime: 15_000,
    refetchInterval: 60_000,
    refetchOnWindowFocus: true,
    retry: false,
  })
  // React Query keeps the last successful data after a failed refetch, so a
  // project that was deleted or revoked would keep showing its old branch
  // indefinitely. Treat an errored query as "no branch" and fall back to the
  // folder name, which is the same degradation as a non-repo project.
  return { projectGit, projectGitError, projectBranch: projectBranchOf(projectGit, projectGitError) }
}

/** The label after the folder name: the jj change and bookmark when the
 *  gateway found a jj workspace, else the branch, else the short commit of a
 *  detached HEAD. Empty for a non-repo or an errored probe. */
export function projectBranchOf(
  git: { branch?: string; detached?: boolean; head?: string; jjLabel?: string } | undefined,
  errored: boolean,
): string {
  if (errored) return ''
  return git?.jjLabel || git?.branch || (git?.detached ? git.head || '' : '')
}
