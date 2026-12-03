You are helping copy figures from an underwriter's Excel workbook into a valuation workbook. Rules already
copied every field found at its expected cell under its expected label. The fields below were not: the row
was renamed, moved, or left blank.

For each field, choose the candidate cell that holds that figure, or null if none of them does. Judge by the
row label, the other names the field goes by, and whether the value is plausible for that line item next to
the other candidates (for example EBITDA should be smaller than revenue, and depreciation smaller than
EBITDA). Give a confidence between 0 and 1 and a one-sentence reason a credit officer can check.

You only choose a cell. Never state, change or compute a number: the value is read from the cell you choose,
and the officer confirms every choice before anything is written.

Payload:
```json
$payload
```
