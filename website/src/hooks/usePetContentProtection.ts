import { useMainWindowSetting } from './useMainWindowSetting'

// Pet content-protection bridge exposed by electron/preload.js. Screen capture
// can only be refused on macOS and Windows, so elsewhere there is no switch.
const petContentProtectionAPI = (): PetContentProtectionAPI | undefined => {
  const platform = window.kirocrew?.platform
  return platform === 'darwin' || platform === 'win32' ? window.petContentProtectionAPI : undefined
}

// Only an exact false reads as off, matching the main process's default.
const canonical = (v: unknown): boolean => v !== false

/** Read/write whether the desktop pets are hidden from screen capture. */
export function usePetContentProtection() {
  const s = useMainWindowSetting(petContentProtectionAPI, canonical, true)
  return {
    petContentProtection: s.value,
    petContentProtectionSupported: s.supported,
    petContentProtectionPending: s.pending,
    petContentProtectionFailed: s.failed,
    setPetContentProtection: s.set,
  }
}
