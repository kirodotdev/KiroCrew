/**
 * The EC2 sizes a crew launches in, with their approximate price: the launcher's size
 * cards show them, and so do the texts that ask to approve an app's launches
 * (utils/appHostCost). Pure data; `test/test_cloud_sizes_ui_parity.py` holds it equal to
 * cloud/sizes.py.
 */

/** Size tiers offered in the launcher, laddered by how many sub-agents run at
 *  once (CPU-bound, see cloud/sizes.py). Kept in sync with sizes.py's arm64
 *  lane; the numbers are display-only and match `SizeTier`. */
export interface SizeTier {
  key: 'light' | 'balanced' | 'power' | 'light-x86' | 'balanced-x86' | 'power-x86'
  /** Which label/description to reuse — the x86 lane mirrors the arm64 shapes. */
  family: 'light' | 'balanced' | 'power'
  arch: 'arm64' | 'x86_64'
  instanceType: string
  vcpu: number
  ramGb: number
  diskGb: number
  /** sizes.py's `approx_usd_per_hr`: the PRICE_REGION on-demand rate, display only. */
  approxUsdPerHr: number
  subagents: number
  recommended?: boolean
}
export const SIZE_TIERS: SizeTier[] = [
  { key: 'light', family: 'light', arch: 'arm64', instanceType: 't4g.xlarge', vcpu: 4, ramGb: 16, diskGb: 40, approxUsdPerHr: 0.134, subagents: 3 },
  { key: 'balanced', family: 'balanced', arch: 'arm64', instanceType: 'm7g.2xlarge', vcpu: 8, ramGb: 32, diskGb: 60, approxUsdPerHr: 0.326, subagents: 6, recommended: true },
  { key: 'power', family: 'power', arch: 'arm64', instanceType: 'm7g.4xlarge', vcpu: 16, ramGb: 64, diskGb: 80, approxUsdPerHr: 0.653, subagents: 12 },
]
// The x86_64 lane, shown only when the disclosure is expanded. It exists because
// some images and toolchains are still amd64-only; the shapes mirror the arm64
// ladder so the sub-agent counts match. Keys match cloud/sizes.py's x86 lane.
export const X86_TIERS: SizeTier[] = [
  { key: 'light-x86', family: 'light', arch: 'x86_64', instanceType: 't3.xlarge', vcpu: 4, ramGb: 16, diskGb: 40, approxUsdPerHr: 0.166, subagents: 3 },
  { key: 'balanced-x86', family: 'balanced', arch: 'x86_64', instanceType: 'm7i.2xlarge', vcpu: 8, ramGb: 32, diskGb: 60, approxUsdPerHr: 0.403, subagents: 6 },
  { key: 'power-x86', family: 'power', arch: 'x86_64', instanceType: 'm7i.4xlarge', vcpu: 16, ramGb: 64, diskGb: 80, approxUsdPerHr: 0.806, subagents: 12 },
]

/** The Region `approxUsdPerHr` was read for: sizes.py's PRICE_REGION. */
export const PRICE_REGION = 'us-east-1'
/** Hours in sizes.py's `monthly_estimate` month: 24 a day for 30 days. */
export const HOURS_PER_MONTH = 24 * 30
