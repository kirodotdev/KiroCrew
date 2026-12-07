import { useEffect } from 'react'

/**
 * Tell the shell whether a dialog that opens by itself is on screen, and that it
 * is not once the dialog unmounts. The shell reads it to hold a later launch
 * surface (the app release-notes dialog) behind this one. Pass a stable callback,
 * such as a state setter, or every render reports again.
 */
export function useReportOpen(open: boolean, onOpenChange?: (open: boolean) => void): void {
  useEffect(() => { onOpenChange?.(open) }, [open, onOpenChange])
  useEffect(() => () => onOpenChange?.(false), [onOpenChange])
}
