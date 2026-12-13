function isThinkingMode(value) {
    return value === 'auto' || value === 'on' || value === 'off';
}
export function createThinkingWriteQueue({ write, preview, confirmed = () => { }, committed, failed, settled = () => { } }) {
    const active = new Map();
    async function drain(key, state) {
        if (state.running)
            return;
        state.running = true;
        try {
            while (state.next !== null) {
                const mode = state.next;
                state.next = null;
                try {
                    const result = await write(key, mode);
                    confirmed(key, mode, result);
                    if (state.next === null)
                        committed(key, mode, result);
                }
                catch (error) {
                    if (state.next === null)
                        failed(key, error);
                }
            }
        }
        finally {
            state.running = false;
            active.delete(key);
            settled(key);
        }
    }
    return {
        choose(key, mode) {
            if (!key || !isThinkingMode(mode))
                throw Error('invalid model thinking selection');
            let state = active.get(key);
            if (!state) {
                state = { next: null, running: false };
                active.set(key, state);
            }
            state.next = mode;
            preview(key, mode);
            void drain(key, state);
        },
        get pending() { return active.size > 0; }
    };
}
export function confirmedThinkingPreference(provider, providerId, modelId, expected) {
    if (!isThinkingMode(expected) || provider?.id !== providerId || !Array.isArray(provider.models))
        throw Error('model thinking change not confirmed by server');
    const row = provider.models.find((m) => m?.id === modelId);
    if (!row || row.thinking_preference !== expected)
        throw Error('model thinking change not confirmed by server');
    return expected;
}
export function mergeConfirmedThinking(status, providerId, modelId, savedProvider) {
    if (!status || !Array.isArray(status.providers) || !Array.isArray(savedProvider?.models))
        throw Error('model thinking change not confirmed by server');
    const preference = confirmedThinkingPreference(savedProvider, providerId, modelId, savedProvider.models.find((m) => m?.id === modelId)?.thinking_preference);
    let updated = false;
    const providers = status.providers.map((provider) => {
        if (provider.id !== providerId)
            return provider;
        const models = (provider.models || []).map(model => {
            if (model.id !== modelId)
                return model;
            updated = true;
            return { ...model, thinking_preference: preference };
        });
        return { ...provider, models };
    });
    if (!updated)
        throw Error('model thinking change not confirmed by server');
    return { ...status, providers };
}
