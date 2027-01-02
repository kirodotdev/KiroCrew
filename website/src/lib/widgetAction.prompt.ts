// JSON writes a shared object out again at each reference, so a small message can
// grow without end: values plus the characters of keys and strings, then it throws.
const MAX_PAYLOAD_WORK = 200_000

/** The line a widget button puts in the composer, which the person sends to the agent.
 *  Throws for a payload JSON cannot hold or that is over the budget. */
export function widgetActionPrompt(action: string, payload: Record<string, unknown>): string {
  let left = MAX_PAYLOAD_WORK
  const bounded = (key: string, value: unknown) => {
    left -= 1 + key.length + (typeof value === 'string' || value instanceof String ? value.length : 0)
    if (left < 0) throw new RangeError('widget payload too large')
    return value
  }
  return Object.keys(payload).length > 0
    ? `[UI] ${action}: ${JSON.stringify(payload, bounded)}`
    : `[UI] ${action}`
}
