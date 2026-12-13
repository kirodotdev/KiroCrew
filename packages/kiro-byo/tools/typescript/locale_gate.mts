// TypeScript source of truth; emit ui/locale_gate.mjs via scripts/verify_ui_typescript.py --write.
// Translation activation is separate from backend status. A late locale
// request may never override a newer server preference or explicit user edit.
type Locale = string;
type Loader<T> = (locale: Locale) => T | PromiseLike<T>;
type Activate<T> = (locale: Locale, english: T, messages: T) => void;
type LocaleStatus = { readonly ui_language?: { readonly value?: string | null } | null };

export interface LocaleCoordinator {
  request(locale: Locale): Promise<boolean>;
  cancel(): void;
}

// Generated runtime module; edit tools/typescript/locale_gate.mts, not the emitted .mjs.
export function createLocaleCoordinator<T>(load: Loader<T>, activate: Activate<Awaited<T>>): LocaleCoordinator {
  let generation = 0;
  return {
    async request(locale) {
      const current = ++generation;
      try {
        const [en, messages] = await Promise.all([load('en'), load(locale)]);
        if (current !== generation) return false;
        activate(locale, en, messages);
        return true;
      } catch (error) {
        // Superseded failures must not replace newer successful activation.
        if (current !== generation) return false;
        throw error;
      }
    },
    cancel() { generation++; }
  };
}

// After any dictionary has activated, keep the existing localized page mounted
// while the next dictionary loads. Only cold start needs the skeleton.
export function canShowLocalizedPage(
  status: LocaleStatus | null | undefined,
  readyLocale: Locale | null | undefined,
  _resolveLocale: (preference: string) => Locale,
): boolean {
  return Boolean(status && readyLocale);
}
