/** The first letter of a name, upper-cased, for the letter avatar the styles draw. */
export const initialOf = (name: string) => (Array.from(name.trim())[0] ?? '?').toLocaleUpperCase();
