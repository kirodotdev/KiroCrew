# Credits and credit notes

Two kinds of row take money back. Both are written with a positive amount.

- `credit`: a refund on its own. It counts as minus its amount and minus the tax that
  amount would carry as an invoice, in its own country and category.
- `credit_note`: lowers one invoice (`ref` names it, in the same month). The invoice's
  net is lowered by the note's amount before the invoice's tax and gross are worked
  out, so the note is already inside the invoice's numbers: the note itself adds
  nothing more to net, tax or gross.

Both are counted in a report's `credits <n>`; `invoices <n>` counts invoices only.
Credit notes are new with the Swiss pilot; the March export has none.
