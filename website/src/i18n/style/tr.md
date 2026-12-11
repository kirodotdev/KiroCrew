# Turkish style guide

Normative rules for `src/i18n/locales/tr.json`. Where a rule is mechanically checkable
it is named alongside the test that enforces it; the rest are for translation reviewers.

- Türk Dil Kurumu (TDK), Yazım Kılavuzu — <https://www.tdk.gov.tr/>
- Microsoft Turkish Style Guide — <https://learn.microsoft.com/globalization/reference/microsoft-style-guides>
- Unicode CLDR Plural Rules — <https://www.unicode.org/cldr/charts/latest/supplemental/language_plural_rules.html>

---

## 1. Punctuation

| rule | example |
|---|---|
| Quotation marks: `“…”` | `“Kaydet” düğmesine tıklayın` — not `"Kaydet"` |
| Nested quotes: `‘…’` | `“‘Devam’ yazın” dedi` |
| No space before `:` `;` `?` `!` | `Emin misiniz?` not `Emin misiniz ?` |
| Ellipsis: `…` (U+2026) | `Yükleniyor…` |
| No trailing period on buttons/labels | `Kaydet`, not `Kaydet.` |

**Number formatting** (displayed values, never catalog strings): decimal separator `,`,
thousands separator `.`, percent sign BEFORE the number (`%50`). These come from `Intl`
at runtime through `src/i18n/format.ts`; never write a formatted number, date or
percentage into a catalog value.

---

## 2. Dotted and dotless i

Turkish has two distinct letters, and confusing them changes the word:

| lower | upper | example |
|---|---|---|
| `i` | `İ` | `iptal` → `İptal`, `işlem` → `İşlem` |
| `ı` | `I` | `ılık` → `Ilık`, `açık` → `AÇIK` |

- A sentence or label that starts with `i` capitalizes to `İ`: `İptal`, `İçe aktar`,
  `İzinler`. Never `Iptal`.
- Never write ASCII `i` where the word has `ı`: `Kullanıcı`, not `Kullanici`;
  `Ayarları`, not `Ayarlari`.
- Write every Turkish letter (`ç ğ ı İ ö ş ü`); ASCII spellings are errors.

---

## 3. Do not translate

Product names stay as-is. The list is in `glossary.json` under `dnt`.

Checked by `glossary.test.ts`.

**Suffixes on a foreign term or abbreviation are joined with an apostrophe**, as Turkish
orthography requires for proper nouns and abbreviations: `GitHub'a`, `Slack'te`,
`MCP'yi`, `Kiro'nun`, `JSON'dan`. The term itself stays byte-identical, so the
do-not-translate check still finds it. Vowel harmony follows the pronunciation:
`MCP'ye` (em-ce-pe), `AWS'ye`, `Docker'a`.

Never attach a suffix to a `{{placeholder}}` in a way that assumes its vowel; prefer
a construction that keeps the placeholder free (`{{name}} adlı ajan`, `{{name}} için`).

---

## 4. Register and tone

- Address the user in the polite plural (**siz**): `Devam etmek istiyor musunuz?`,
  `Ayarlarınızı kaydedin.` Do not use the informal `sen` forms.
- **Buttons and menu items are the bare imperative** (second person singular stem), as
  Turkish software does: `Kaydet`, `İptal`, `Sil`, `Yeniden dene`, `Bağlan`.
- Descriptions and confirmations are full sentences in the `siz` form:
  `Bu işlem geri alınamaz.`, `Bu oturumu silmek istediğinizden emin misiniz?`
- Status labels use a noun or a participle: `Çalışıyor`, `Tamamlandı`, `Başarısız`.
- Keep warnings as strong as the English: a "cannot be undone" stays `geri alınamaz`.

---

## 5. Plurals

CLDR defines **2 plural categories** for Turkish:

| category | condition | example |
|---|---|---|
| one | n = 1 | `{{count}} dosya` |
| other | everything else | `{{count}} dosya` |

A Turkish noun after a number stays singular (`3 dosya`, never `3 dosyalar`), so the
`_one` and `_other` forms are often identical. Both keys are still required.

Checked by `catalogParity.test.ts`, which reads `Intl.PluralRules` at runtime.

---

## 6. Word order and fragments

Turkish is verb-final and suffixing. Move `{{placeholders}}` to wherever the grammar
needs them; a translated sentence never keeps English clause order for its own sake.

---

## 7. Terminology

One concept, one word: a label and the text beside it use the same term.

| English | use | never |
|---|---|---|
| agent | `ajan` | `temsilci`, `aracı` |
| crew | `ekip` | `mürettebat`, `tayfa` |
| session | `oturum` | `seans` |
| chat | `sohbet` | `chat` |
| skill | `beceri` | `yetenek` |
| workflow | `iş akışı` | `workflow` |
| cron (the feature) | `zamanlanmış görev` | `cron işi` |
| cron (the syntax) | `cron` | |
| approval | `onay` | `izin` |
| permission | `izin` | `onay` |
| sandbox | `korumalı alan` | `kum havuzu` |
| settings | `Ayarlar` | `Seçenekler` |
| task | `görev` | |
| memory | `bellek` | `hafıza` |
| tool | `araç` | |
| colour theme | `renk teması` | |
| resume (pick up where it stopped) | `sürdür` | `devam et` |
| continue (next step) | `devam et` | `sürdür` |

---

## 8. What is mechanically enforced

| rule | gate |
|---|---|
| placeholder parity with English | `catalogParity.test.ts` |
| correct CLDR plural categories (2) | `catalogParity.test.ts` |
| do-not-translate terms present | `glossary.test.ts` |
| balanced delimiters | `qa.test.ts` |
| no leading/trailing whitespace | `qa.test.ts` |
