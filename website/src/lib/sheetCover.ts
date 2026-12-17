/** Whether the bell sheet covers the chat transcript (its detail card; on a phone, the whole
 *  sheet), as the sheet's own `sheetCovers` reports it, for the read rule's uncover read. */
import { registerModuleStateReset } from './moduleStateReset'
let covers = false
const listeners = new Set<() => void>()
export const sheetCoversTranscript = (): boolean => covers
export function setSheetCoversTranscript(next: boolean): void { if (next !== covers) { covers = next; listeners.forEach(l => l()) } }
export const subscribeSheetCover = (l: () => void): (() => void) => { listeners.add(l); return () => { listeners.delete(l) } }
registerModuleStateReset(() => { covers = false })
