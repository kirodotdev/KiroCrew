/**
 * A short confirmation toast, on the dashboard's own toast bus
 * (`FileMenuResultToastFrame`, which the portal shell mounts).
 */
export function notify(message: string, url?: string): void {
  window.dispatchEvent(new CustomEvent('mc:notify', { detail: { source: 'file-menu', message, url } }))
}
