# Countries we bill in

Each country has a locale module `ledger/locales/<cc>.py` (the interface is in
`ledger/locales/base.py`) and a VAT table `rates/<cc>.csv` (`category,percent`; a
category not listed takes `standard`). Exports write every amount positive, in the
country's own way; reports write amounts the canonical way shown here, with a minus
sign where the table says.

## United States (US, USD) — live

| | |
|---|---|
| Canonical | `$1,234.56`, negative `-$1,234.56` |
| Also read | `1,234.56`, `1234.56`, `1234.5`, `$12` |
| VAT (sales tax) | standard 7, food 2 |
| Gross | to the cent |

## Germany (DE, EUR) — from March 2026

| | |
|---|---|
| Canonical | `1.234,56 €` (a space before the sign), negative `-1.234,56 €` |
| Also read | `€ 1.234,56`, `1234,56€`, `12,5 €` (one decimal), with or without the space, the sign before or after |
| Never | an amount with no euro sign |
| VAT | standard 19, books 7, food 7 |
| Gross | to the cent |

## France (FR, EUR) — from March 2026

| | |
|---|---|
| Canonical | `1 234,56 €`: thousands grouped by U+202F (narrow no-break space), U+00A0 (no-break space) before the sign; negative `-1 234,56 €` |
| Also read | groups separated by a plain space or U+00A0 instead, no grouping at all, a plain space before the sign |
| VAT | standard 20, restaurant 10, books 5.5, food 5.5 |
| Gross | to the cent |

## Netherlands (NL, EUR) — from March 2026

| | |
|---|---|
| Canonical | `€ 1.234,56`, negative `€ -1.234,56` |
| Also read | `€1.234,56`, `€ 1234,56` |
| VAT | standard 21, books 9, food 9, restaurant 9 |
| Gross | to the cent |

## Switzerland (CH, CHF) — from March 2026

| | |
|---|---|
| Canonical | `CHF 1'234.55` (U+0027 groups thousands), negative `CHF -1'234.55` |
| Also read | U+2019 (`’`) instead of U+0027, no space after `CHF` |
| Never | an amount without `CHF` |
| VAT | standard 8.1, books 2.6, food 2.6, hotel 3.8 |
| Gross | each invoice's (or credit's) gross is rounded to the nearest 5 Rappen (0.05 CHF): 1.01-1.02 go down to 1.00, 1.03-1.04 go up to 1.05. Net and tax stay to the cent, so a Swiss report's gross is not its net plus its tax. |

## Tax

VAT is worked out per row, on the row's own net, as a percent rounded half-up to
the cent: 0.475 is 0.48. A credit counts as minus its amount and minus the tax
that amount would carry as an invoice.
