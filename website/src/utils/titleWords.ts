/** Each word with a capital first letter. `\b\w` writes "über" as "üBer". Georgian has capitals, but no word begins with one.
 *  No lookbehind: Safari 16.3 and older cannot compile one. The match holds the character before the word, which has no case. */
export const titleWords = (text: string) =>
  text.replace(/(?:^|[^\p{Cased}\p{N}\p{M}_])\p{M}*\p{Changes_When_Titlecased}/gu, c => c.toUpperCase())
