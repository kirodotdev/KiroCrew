import { rememberedSetupComplete } from '../utils/setupComplete'
import { asFirstScreenRead, asFrontRead } from './readGate'

/**
 * Run a *read* the setup gate decides on, or its setup screen is drawn from. A browser
 * that never finished setup waits for the gate: what it may show depends on these reads,
 * and a setup screen lifts on their re-reads, so they go out with the first screen's reads
 * and at the front of the line. A returning browser shows its dashboard meanwhile, so
 * there they keep the ordinary line.
 *
 * The client's own methods call it, not the gate: the gate shares its queries with the
 * shell, and joins the request of whoever asked first.
 */
export function setupRead<T>(read: () => T): T {
  return rememberedSetupComplete() ? read() : asFirstScreenRead(() => asFrontRead(read))
}
