Review this valuation case as a second-line reviewer and recommend up to six actions.

Each recommendation is either:
- an input adjustment: set `field` to the input `key` from the inputs list and `proposed_value`
  to the new value in that input's unit; or
- a flag for the analyst's attention: set `field` and `proposed_value` to null.

Prioritize what would most change the conclusion or most concern an approver. Use the
deterministic `checks` as evidence, but apply judgment: you may disagree with a check, combine
checks, or raise something the checks missed (for example optimistic projections relative to
history, a multiple that does not suit the borrower's risk profile, a claim that looks
understated, or weights that over-rely on a weak method). Keep each rationale to two or three
sentences and refer only to figures in the payload. Do not propose a change that merely
restates the current value.

If the payload has a `deal_profile`, read the assumptions against it: it holds facts from the loan documents (customer concentration, contract renewals, covenant headroom, delays to management's plans and similar), each with its document and place. When a point bears on your judgment, say so and cite it as (document, place). Never treat a profile point as a valuation figure.

Case payload:
```json
$payload
```
