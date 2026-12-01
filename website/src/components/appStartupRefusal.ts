/**
 * Whether the gateway refused an app's bundle because the app's `ui/` files
 * changed since its startup approval.
 *
 * A failed `import()` carries no status, so AppHost asks the same URL once more
 * after the import fails. The gateway answers that refusal with 409 and
 * `code: "app_startup_approval_required"` (`apps/routes_static.py`), and the
 * page then names the commands that settle it instead of a raw import error.
 * Any other answer, or a fetch that fails, reads as "not this refusal".
 */
export async function startupApprovalRefused(url: string): Promise<boolean> {
  try {
    const res = await fetch(url, { cache: 'no-store' })
    if (res.status !== 409) return false
    const body = (await res.json()) as { code?: unknown } | null
    return body?.code === 'app_startup_approval_required'
  } catch {
    return false
  }
}
