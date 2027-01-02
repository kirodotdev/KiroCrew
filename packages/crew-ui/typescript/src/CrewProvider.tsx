import { createContext, useContext, type ReactNode } from 'react';
import type { Crew } from '@aws/kiro-crew';

const CrewContext = createContext<Crew | null>(null);

/**
 * Hands one Crew API client to every hook below it.
 *
 * In a browser app, `crew` is usually `createCrew({ baseUrl: location.origin + '/crew' })`
 * with no token: the app's own server holds the credential and forwards each call to the
 * Kiro Crew, because the gateway serves no cross-origin browser calls.
 */
export function CrewProvider({ crew, children }: { crew: Crew; children?: ReactNode }) {
  return <CrewContext.Provider value={crew}>{children}</CrewContext.Provider>;
}

/** The client of the nearest CrewProvider. Throws outside one. */
export function useCrew(): Crew {
  const crew = useContext(CrewContext);
  if (!crew) throw new Error('useCrew needs a <CrewProvider crew={...}> above it');
  return crew;
}
