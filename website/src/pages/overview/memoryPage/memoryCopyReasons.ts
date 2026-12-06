import type { MemoryCopyReason } from '../../../types/memoryEditing'

/** Why a copy or an undo ended before its end, as the row says it. Each line that a new
 *  copy can get past says so: that copy finds what this one copied already there. */
export const REASON_KEYS: Record<MemoryCopyReason, string> = {
  source_gone: 'memoryPage.copy_reason_unreadable',
  source_unavailable: 'memoryPage.copy_reason_unreadable',
  source_restored: 'memoryPage.copy_reason_restored',
  target_unavailable: 'memoryPage.copy_reason_unreadable',
  provider_active: 'memoryPage.copy_reason_provider_active',
  bot_deleted: 'memoryPage.copy_reason_bot_deleted',
  restored: 'memoryPage.copy_reason_restored',
  disk_full: 'memoryPage.copy_reason_disk_full',
  repeated_error: 'memoryPage.copy_reason_repeated_error',
}
