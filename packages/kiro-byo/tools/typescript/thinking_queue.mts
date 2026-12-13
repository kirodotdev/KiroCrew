// Source of truth for ui/thinking_queue.mjs; compile only at development time.
// Latest-choice-wins per model; acknowledge earlier confirmed writes even if superseded.
export type ThinkingMode = 'auto' | 'on' | 'off';
type Key = string;
type QueueState = {next: ThinkingMode | null; running: boolean};
type ChoiceCallback = (key: Key, mode: ThinkingMode) => void;
type ResultCallback<T> = (key: Key, mode: ThinkingMode, result: T) => void;
interface QueueCallbacks<T> {
  write(key: Key, mode: ThinkingMode): T | PromiseLike<T>;
  preview: ChoiceCallback;
  confirmed?: ResultCallback<Awaited<T>>;
  committed: ResultCallback<Awaited<T>>;
  failed(key: Key, error: unknown): void;
  settled?(key: Key): void;
}
export interface ThinkingWriteQueue {
  choose(key: Key, mode: ThinkingMode): void;
  readonly pending: boolean;
}
function isThinkingMode(value: unknown): value is ThinkingMode {
  return value === 'auto' || value === 'on' || value === 'off';
}
export function createThinkingWriteQueue<T>({write, preview, confirmed=()=>{}, committed, failed, settled=()=>{}}: QueueCallbacks<T>): ThinkingWriteQueue {
  const active = new Map<Key, QueueState>();
  async function drain(key: Key, state: QueueState): Promise<void> {
    if (state.running) return;
    state.running = true;
    try {
      while (state.next !== null) {
        const mode = state.next;
        state.next = null;
        try {
          const result = await write(key, mode);
          confirmed(key, mode, result);
          if (state.next === null) committed(key, mode, result);
        } catch (error) {
          if (state.next === null) failed(key, error);
        }
      }
    } finally {
      state.running = false;
      active.delete(key);
      settled(key);
    }
  }
  return {
    choose(key, mode) {
      if (!key || !isThinkingMode(mode)) throw Error('invalid model thinking selection');
      let state = active.get(key);
      if (!state) { state = {next:null, running:false}; active.set(key,state); }
      state.next = mode;
      preview(key, mode);
      void drain(key, state);
    },
    get pending() { return active.size > 0; }
  };
}
// HTTP response is not trusted typed data. Validate its enum even if expected
// was derived from the response itself.
type ModelRow = {id?: unknown; thinking_preference?: unknown; [key:string]:unknown};
type ProviderRow = {id?: unknown; models?: ModelRow[] | null; [key:string]:unknown};
type Status = {providers?: ProviderRow[] | null; [key:string]:unknown};
export function confirmedThinkingPreference(provider: ProviderRow | null | undefined, providerId: string, modelId: string, expected: unknown): ThinkingMode {
  if (!isThinkingMode(expected) || provider?.id !== providerId || !Array.isArray(provider.models))
    throw Error('model thinking change not confirmed by server');
  const row = provider.models.find((m: ModelRow | null | undefined) => m?.id === modelId);
  if (!row || row.thinking_preference !== expected)
    throw Error('model thinking change not confirmed by server');
  return expected;
}
export function mergeConfirmedThinking(status: Status | null | undefined, providerId: string, modelId: string, savedProvider: ProviderRow | null | undefined): Status {
  if (!status || !Array.isArray(status.providers) || !Array.isArray(savedProvider?.models)) throw Error('model thinking change not confirmed by server');
  const preference = confirmedThinkingPreference(savedProvider, providerId, modelId,
    savedProvider.models.find((m: ModelRow | null | undefined) => m?.id === modelId)?.thinking_preference);
  let updated = false;
  const providers = status.providers.map((provider: ProviderRow) => {
    if (provider.id !== providerId) return provider;
    const models = (provider.models || []).map(model => {
      if (model.id !== modelId) return model;
      updated = true;
      return {...model, thinking_preference:preference};
    });
    return {...provider, models};
  });
  if (!updated) throw Error('model thinking change not confirmed by server');
  return {...status, providers};
}
