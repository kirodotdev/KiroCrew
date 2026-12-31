import { safeGetItem } from './safeStorage'

/** This browser's memory that the gateway confirmed a finished setup. The prerequisite
 *  gate (`components/KiroPrerequisiteGate`) writes and clears it. */
export const SETUP_COMPLETE_KEY = 'kirocrew:kiro-setup-complete'

export const rememberedSetupComplete = (): boolean => safeGetItem(SETUP_COMPLETE_KEY) === '1'
