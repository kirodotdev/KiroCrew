/**
 * `permissions.harnessRequirements`: the harness guarantees an app's runs may require
 * (rfc-app-run-tool-enforcement.md, section 3). Mirrors `HarnessGuarantee` in
 * `providers/mirrors/registry.py`; a name not listed here grants nothing, so it is
 * never shown as if it did.
 */
const HARNESS_REQUIREMENTS: readonly string[] = ['tools_allowlist']

/** The known names in a declared list, in the one fixed order. */
export function knownHarnessRequirements(value: unknown): string[] {
  return Array.isArray(value) ? HARNESS_REQUIREMENTS.filter(name => value.includes(name)) : []
}
