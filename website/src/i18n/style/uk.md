# Ukrainian style guide

Normative rules for `src/i18n/locales/uk.json`. Where a rule is mechanically checkable
it is named alongside the check that enforces it; the rest are for translation reviewers.

- Український правопис (2019) — spelling authority
- ДСТУ 3582:2013 and «Довідник з українського правопису» — abbreviations and typography
- Mozilla Ukrainian L10n style guide — <https://mozilla-l10n.github.io/styleguides/uk/>
- Unicode CLDR Plural Rules — <https://www.unicode.org/cldr/charts/latest/supplemental/language_plural_rules.html>

---

## 1. Punctuation

| rule | example |
|---|---|
| Quotation marks: `«…»` outer, `„…“` inner | `«Натисни „Зберегти“»` |
| Em dash `—` with spaces for parenthetical | `Файл — не знайдено` |
| Ellipsis: three dots `...` when you add one; where the English value carries the single `…` character, keep `…` | `Завантаження…` |
| No trailing period on buttons/labels | `Зберегти`, not `Зберегти.` |
| In-word apostrophe: always U+2019 `’`, never ASCII `'` or U+02BC `ʼ` | `пам’ять`, `з’явиться`, `об’єкт` |

The apostrophe is pinned to U+2019 because the find-UI matcher folds it exactly like the
ASCII `'` a user types, so a label stays findable; U+02BC is a letter there and breaks the
match. Never straight `"` around Ukrainian text, and never English `“…”` as the outer pair.

---

## 2. Spacing

Standard Latin spacing rules apply. No thin-space requirements in UI text. Numbers,
dates, sizes and percentages come from `Intl` at runtime through `{{placeholders}}`;
never write a number format, a date or a unit separator by hand into a value.

---

## 3. Do not translate

Product names stay in Latin script and **are not declined**: Ukrainian case endings are
never attached to a Latin name. Rephrase with a common noun when the grammar needs a case.

| correct | incorrect |
|---|---|
| `у GitHub` | `у Гітхабі`, `у GitHub-і` |
| `через Slack` | `через Слек` |
| `налаштування Kiro Crew` | `налаштування Кіро Крю` |
| `у застосунку Kiro` | `у Kiro-і` |

Borrowed common nouns decline normally (пул-реквест → пул-реквесту). DNT proper nouns
from `glossary.json` remain verbatim.

Checked by `glossary.test.ts`.

---

## 4. Register and tone

- Address the reader as **ти** (informal), never **ви/Ви**, the same second person the
  other catalogs use (`ru.md` §4 ты). Possessive **твій / твоя / твоє / твої**.
- Buttons, menu items and tab labels use the **infinitive**, as `ru.json` does:
  `Зберегти`, `Скасувати`, `Видалити`, `Відкрити`.
- An instruction inside a sentence uses the **ти-imperative**: `Натисни «Зберегти»`,
  `Вибери агента`, `Збережи зміни перед виходом`.
- A button named inside a sentence is quoted with its own Ukrainian label, verbatim.
- Keep it short: UI strings sit in fixed-width chrome.

---

## 5. Ukrainian, not Russian

- No value contains the Russian-only letters **ы, э, ъ, ё** (any case).
- Use the Ukrainian letters **і, ї, є, ґ** wherever Ukrainian spelling has them
  (`інструмент`, `її`, `є`, `ґанок`).
- Use Ukrainian words, not Russian calques: `налаштування` (not `настройки`),
  `застосунок` (not `приложение`), `вимкнути` (not `виключити`), `вилучити`/`видалити`,
  `сповіщення` (not `уведомлення`), `завантаження`, `пошук`, `зміни`, `помилка`.

---

## 6. Terminology

Use one word per concept across the whole catalog.

| English | Ukrainian |
|---|---|
| agent | агент |
| crew (the generic noun) | команда (Cyrillic, never Latin `crew` beside it) |
| session | сеанс |
| chat | чат |
| skill | навичка |
| workflow | робочий процес |
| cron job | завдання cron (`cron` stays Latin when it names the syntax) |
| task | завдання |
| approval | схвалення |
| approve / deny | схвалити / відхилити |
| permission | дозвіл |
| sandbox | пісочниця |
| memory | пам’ять |
| host / machine | хост / машина |
| settings | налаштування |
| app | застосунок |
| tool | інструмент |
| model | модель |
| channel | канал |
| workspace | робочий простір |
| Resume / Continue | відновити / продовжити (two different verbs) |

---

## 7. Plurals

Ukrainian has **4 CLDR plural categories** (`Intl.PluralRules('uk')`):

| category | condition | example |
|---|---|---|
| one | n%10=1, n%100≠11 | `{{count}} файл` (1, 21, 31…) |
| few | n%10=2-4, n%100≠12-14 | `{{count}} файли` (2, 3, 4, 22…) |
| many | n%10=0 or n%10=5-9 or n%100=11-14 | `{{count}} файлів` (0, 5–20, 25…) |
| other | fractional numbers | `{{count}} файлу` (1.5, 2.7…) |

Every counted key **must** carry `_one`, `_few`, `_many` and `_other`; the driver asks for
all four. Checked by `catalogParity.test.ts`.

---

## 8. Gender

Ukrainian past-tense verbs agree with the subject's gender. For strings addressing the
user (unknown gender), prefer the imperative or an impersonal form (`Збережено`,
`Не вдалося зберегти`), and avoid gendered past tense about the reader.

---

## 9. What is mechanically enforced

| rule | gate |
|---|---|
| placeholder parity with English | `catalogParity.test.ts` |
| correct CLDR plural categories (**4**) | `catalogParity.test.ts` |
| a value carries Cyrillic, not only Latin | `untranslated-script` (`passthrough-checks.mjs`) |
| curly quotes pair, low-high `„…“` | `odd-quote-count` (`qa-checks.mjs`) |
| destructive-confirm operand in `«…»` | `destructiveConfirm.test.ts` |
| the generic noun crew is Cyrillic | `crewNounNative.test.ts` |
| do-not-translate terms present | `glossary.test.ts` |
| balanced delimiters, no edge whitespace | `qa.test.ts` |
