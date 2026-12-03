# Valor user guide

How to set up Valor, run a review end to end, and work as an analyst or a reviewer. For the architecture and
how to swap in real data, see the [README](../README.md).

> Prototype: all borrowers, deals, figures and policy limits are mock. Nothing here is a credit decision.

---

## 1. Set up

### What you need

| | |
|---|---|
| Python | 3.11 or later (`python3 --version`) |
| Claude Code CLI | Optional but recommended. Valor calls it in headless mode for the agent features. Check with `claude --version`. On a bank laptop it should already be configured for the bank's AWS Bedrock account; if `claude -p "hello"` answers, Valor can use it. |
| A browser | Chrome, Edge, Safari or Firefox |

Without the Claude CLI, Valor still works fully: the agent features fall back to deterministic rules
(set `VALOR_AGENT_MODE=mock` to force this).

### Install

```bash
cd valor
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"
```

### Point Valor at the shared folders

Valor keeps cases and the request tracker in the team's Google Drive, so everyone sees the same work. Install Google
Drive for desktop, make the team's shared folder available on your laptop, then set two paths in
`config/settings.yaml` (or the matching environment variables):

| Setting | Variable | Points at |
|---|---|---|
| `storage.cases_dir` | `VALOR_CASES` | The shared case folder, one folder per case |
| `tracker.path` | `VALOR_TRACKER` | The request tracker workbook (`.xlsx`) |

Left blank, both stay in `var/` on your laptop, which is fine for trying Valor out alone.

### Load demo cases (optional)

```bash
.venv/bin/python scripts/seed_demo_cases.py
```

This creates three cases:

| Case | Borrower | Workflow | State |
|---|---|---|---|
| VAL-2026-0001 | Ironvale Manufacturing | Troubled | Approved and locked |
| VAL-2026-0002 | Harbor Point Logistics | Performing | Submitted, waiting for a reviewer |
| VAL-2026-0003 | Bluepeak Software | Performing | Draft |

Then, for demo requests in the tracker workbook (`var/tracker/valuation_requests.xlsx` unless you set
`tracker.path`):

```bash
.venv/bin/python scripts/seed_demo_requests.py
```

This adds seven requests in different states: two linked to the demo cases above, one assigned, two waiting for
sign-off, one waiting for the requester and one rejected.

### Start the app

```bash
.venv/bin/python -m valor                       # then open http://127.0.0.1:8050
```

If port 8050 is taken, choose another: `VALOR_PORT=8070 .venv/bin/python -m valor`.

To stop it, press `Ctrl+C` in the terminal.

### Check it works

```bash
.venv/bin/python -m pytest -q                   # expect "51 passed"
```

---

## 2. Find your way around

- **Top bar:** Requests, Cases (home), New case, Engine, the agent mode (`agent: claude` or `agent: mock`), and
  **Acting as**. Acting as stands in for single sign-on: pick who you are. Analysts (Avery Chen, Jordan Okafor)
  prepare reviews; reviewers (Morgan Reyes, Sam Patel) check and approve them.
- **Requests:** the queue of valuation requests from the tracker workbook, most urgent first, with a timing flag
  for each. Use the chips to filter by Needs sign-off, With requester, In progress or Done.
- **Home:** one card per case, showing value, variance to the first line, status and opinion. Use the chips to
  filter by Needs action, In review or Approved. **Click a card** to see its details and jump into the case.
- **Inside a case:** the header shows the borrower, status, the traffic light and the opinion, with exposure,
  the first line's value, the second line's value and (for troubled deals) the reserve. The menu on the left lists
  the ten steps: ✓ means done, an amber number means something to do there.
- **Throughout:**
  - Hover or tab to an **ⓘ** to see sources and explanations.
  - **Click any card marked ↗** to open its detail; press Esc to close.
  - **Next →** at the bottom of each step takes you on.

---

## 3. Key ideas

| Term | What it means here |
|---|---|
| First line / second line | The first line (the deal team) values the business; the second line (you) independently reviews that valuation. |
| EBITDA | The officer's EBITDA assumption, used as is by every multiple-based method. Any normalization is part of the officer's assessment in the workbook; Valor has no separate earnings bridge. |
| Methods | Performing: DCF, trading comparables, precedent transactions. Troubled: liquidation analysis, distressed going concern. Each gives a low–high range; weights reconcile them. |
| Loan-to-value (LTV) | (Debt ranking ahead of the bank + bank commitment) ÷ enterprise value. Policy limit: 60%, or 75% in the downside case. |
| Coverage | (Enterprise value − debt ahead of the bank) ÷ bank commitment. Policy minimum: 1.5x. |
| Downside case | Every method re-run with EBITDA −20%, multiples −1.0x and discount rate +1pt. |
| Specific reserve | Troubled deals: bank exposure − present value of the expected recovery (discounted at the loan's rate). |
| Traffic light | Variance of your value to the first line's: green within 5%, amber 5–15%, red above 15%. |
| Opinion | Concur, Concur with exceptions (with conditions), or Do not concur. |
| Request level | 1, 2 or 3, from the scope grid (deal size band x risk rating band). Higher levels go to more senior reviewers and are expected to take longer. |
| Timing flag | Late (past the requested date), At risk (projected finish after it), Watch (two business days or less to spare), On track. |

Policy limits and defaults are placeholders in `config/settings.yaml`.

---

## 4. Walkthrough: a request

Requests arrive by email. Someone on the team reads each one and enters it in Valor.

1. **Enter it.** **Requests → New request**. If the deal is in the pipeline, choose it: the company, size and
   rating fill in. Add the requester, the requested date, a link to the email thread and any notes. **Proposed
   scope** shows what the grid says. **Create request**.
2. **Sign it off** (act as **Morgan Reyes**, the team lead). Open the request.
   - **Approve and assign**: pick the level (the grid's proposal is preselected) and, if you want, the owner.
     Leave the owner blank to assign by level and current load. A level different from the grid needs a reason.
   - **Ask the requester**: give the question. The request waits for the requester; **Draft the email in Gmail**
     opens a compose window. When they reply, note what they said and **Record reply**. It comes back for sign-off.
   - **Reject**: give the reason.
3. **Start the case** (the owner, or a lead). On an assigned request, check the deal and workflow, then
   **Create case**, or link an existing case. The owner becomes the case's analyst. The case header shows
   "Request VR-…", which links back.
4. **Deliver.** Run the review as in section 5. When a reviewer approves the case, the request moves to Delivered.
   If the tracker was open in Excel at that moment, press **Sync with cases** on the queue. The owner or a lead
   then closes the request.

**The tracker file.** The queue shows the workbook's name; the ⓘ shows its full path. Open it in Excel to read it,
or to change the Mapping, Reviewers or Stages tabs. Close it when you are done: Valor will not save while Excel has
it open, and says so.

**If Drive makes a conflicting copy.** When two people save within seconds of each other, Google Drive may keep
both files and rename one, for example `valuation_requests (1).xlsx`. The Requests page then shows a notice and
saving pauses. Press **Merge it**. Requests from both files are kept; if both people entered a new request under the
same id, one gets a new id, and the message says which. The copy is moved to `merged_copies/` in the same folder.

---

## 5. Walkthrough: analyst

Act as **Avery Chen · analyst**. Start a new case, or open Bluepeak Software (draft).

1. **New case.** Usually a case starts from an assigned request (section 4). To start one directly, choose the valuation request. The workflow is suggested from the deal's risk status
   (Performing or Troubled). Then **Create case**.
2. **Scope.**
   - Press **Pull data**. Valor loads the deal, financials, projections, claims and market data.
   - Review the first line's package: their EBITDA, multiple, WACC, growth.
   - Browse the pulled tables in the tabs. **CSV** downloads one table; **Download all (.xlsx)** gives every table
     plus an Inputs sheet listing each input's source.
3. **Documents.** (Excel-first flow)
   - **Add documents**: the credit memo, term sheet and other loan documents, as PDF, Word or text. Try the
     mock set in `data/mock/loan_docs/D-1001/`. Export Google Docs to PDF or Word first.
   - **Build profile**. Each section lists points with their document and place. A section the documents do
     not cover says "Not found". Scanned pages that could not be read are listed under the documents table.
   - **Edit or remove a point** if the wording is off; give a reason.
4. **Workbook.** (Excel-first flow)
   - **Upload underwriter file**. Try `data/mock/underwriter/D-1001_UW-FIN_v1_edited.xlsx`, where an underwriter
     moved some rows. Mapped fields are copied by rule; for each proposed field, check the cell and value, then
     **Accept**, enter a value with a note (**Use this value**), or **Reject**.
   - **Write the valuation workbook**, then **Download valuation workbook** and work in Excel as usual.
   - After each save, type a note and **Upload a version**. Valor shows what moved and how the value changed.
   - When you are done, give a reason and **Mark final**. The version's assumptions are carried into the case,
     each logged with your reason. Re-run the valuation.
5. **Model.** (in-app flow) The valuation workbook's tabs, inside the case. Use this instead of the Workbook step
   if you would rather not leave Valor.
   - Pick a tab (Inputs, DCF, Comps, Precedents, Summary; Liquidation for troubled deals).
   - Click a blue input cell, enter the new value and a reason, and save. The other cells recalculate. Changed
     inputs turn brass. Hover any cell to see its formula.
   - **Re-run valuation**. The table at the bottom then shows the workbook and the engine side by side.
6. **Assumptions.**
   - Your changes sit at the top. Below is the workbench, one section per group (projections, cash flow,
     discount rate, multiples, exposure, downside shocks, weights).
   - Click **Adjust**, or a Y1–Y5 cell, to change a value; a rationale is required. Source values stay visible.
   - Press **Run valuation** when done.
7. **Valuation.** Read it top to bottom:
   - Headline numbers.
   - **How the value is built:** click a method card for its workings, such as the DCF projection and sensitivity, or
     the peer set.
   - **What it means for the loan:** click the downside or policy cards for headroom; for troubled deals, the reserve
     and claims stack.
   - **Agent commentary:** written automatically after each run; allow 15–20 s with Claude.
   - **Review checks.**
   - **What-if:** try values without saving anything.
8. **Challenge.**
   - Compare the first line's assumptions with yours, row by row.
   - Press **Ask the agent** for recommendations, then Accept, Edit or Reject each one. Edit and Reject need a
     reason.
   - Accepted changes become normal audited adjustments. Re-run the valuation afterwards.
9. **Opinion.**
   - The rules suggest a verdict. **Draft with agent** writes a rationale, conditions, top risks and questions
     for the first line.
   - Edit it, choose the verdict, and press **Save opinion**.
   - If you re-run the valuation later, save the opinion again.
10. **Approval.**
   - The checklist shows what is still missing: a current valuation, decided recommendations, answered
     challenges, and an opinion on the latest run.
   - Add a note and **Submit**. The case is then frozen while it is reviewed.
11. **Deliver.**
   - Choose a template (full memo, one-page summary or slides) and press **Generate**. Untick "agent narrative"
     for a faster report without a Claude call.
   - Download .docx, open the HTML and print it to PDF, or download Markdown.
   - **Share** pre-fills a Gmail draft for you to edit and send yourself. Valor never sends email.

---

## 6. Walkthrough: reviewer

Act as **Morgan Reyes · reviewer** and open Harbor Point Logistics (In review).

1. Read the case: Valuation, Challenge (the first line vs second line table), Opinion, and the Audit trail.
2. **Challenge an assumption** (link in the yellow bar, or on the Approval step).
   - It opens **What-if** on the Valuation step. Pick an assumption, enter a value and press **Try it**.
     Stack as many as you like.
   - The comparison shows the effect on value, LTV, coverage or reserve, the traffic light, policy breaches and the
     suggested verdict. Nothing is saved.
3. Decide on the Approval step:
   - **Approve and lock:** the case becomes read-only.
   - **Send back** with a comment, or **Send back with these challenges** from What-if. Each challenge records the
     analyst's value, your value, its impact and your reason.

You can't approve a case you submitted. Analysts can't approve at all.

### When a case comes back (analyst)

The red bar says "Answer N challenge(s) →". On the Challenge step:
- **Accept reviewer value** applies it as an audited adjustment.
- **Decline with response** requires a written reason.

Then re-run the valuation, re-save the opinion and resubmit.

---

## 7. Troubled deals

Open Ironvale Manufacturing. The flow is the same, but the methods are liquidation analysis and distressed
going concern, and both run through a **recovery waterfall** by creditor class.
- The result is the bank's recovery, discounted to present value, and the **specific reserve**.
- Adjust asset recovery rates, the claims stack, time to recovery and the discount rate on the Assumptions step.

---

## 8. The audit trail

Every case has an **Audit trail** (bottom of the step menu). It records every data pull, input change (old and
new values, source value, who, when, why), valuation run, agent call, recommendation and decision, challenge,
opinion, submission, approval and report.
- The log can only be appended to. Each entry is chained to the previous one, and "Chain verified" confirms nothing
  has been altered.
- Filter it by Inputs, Runs, Agent or Workflow, or download it with **Export CSV**.

---

## 9. Troubleshooting

| Problem | Fix |
|---|---|
| "Port 8050 is in use" | Start with another port: `VALOR_PORT=8070 .venv/bin/python -m valor` |
| Buttons or cards don't respond after an update | Hard-refresh the browser tab (Cmd+Shift+R / Ctrl+Shift+R). An open tab keeps the old page code after the server restarts. |
| `agent: mock` shows although Claude is installed | The `claude` CLI isn't on the app's PATH. Set `VALOR_CLAUDE_BIN=/full/path/to/claude`. |
| Agent features are slow | Each Claude call takes about 15–20 s and costs roughly $0.08–0.11. Use `VALOR_AGENT_MODE=mock` for demos. |
| "Inputs changed since this run" | Press **Re-run** on the Valuation step. |
| Can't submit | The Approval checklist names what's missing. |
| Can't approve | Switch **Acting as** to a reviewer who didn't submit the case. |
| "This case was changed on another laptop as well" | Two people changed the case before Drive synced. At the top of the case, keep one version. The other is saved in the case's `history/` folder. |
| A case made on another laptop does not show | Check that Drive has finished syncing, and that both laptops point `storage.cases_dir` at the same folder. Then reload the page. |
| Start over with fresh demo data | Stop the app, move `var/valor.db` and `var/cases/` somewhere safe, then run `scripts/seed_demo_cases.py`. |
| "The tracker is open in Excel" | Close the workbook in Excel (on every laptop that has it open), then try again. |
| "Someone else is saving the tracker" | Wait a few seconds and try again. A lock file left behind by a crash clears itself after two minutes. |
| "Google Drive left a conflicting copy of the tracker" | Press **Merge it** on the Requests page. |
| A request stays In valuation after its case was approved | Press **Sync with cases** on the Requests page. |
| Experiment without touching your cases | `VALOR_DB=/tmp/play.db VALOR_CASES=/tmp/play-cases VALOR_TRACKER=/tmp/play.xlsx VALOR_PORT=8071 .venv/bin/python -m valor`, then seed demo data into those paths. Never point experiments at the shared folder. |

---

## 10. Going beyond the mock

Valor is built so that real components drop in without code changes elsewhere:
- **Data:** the Snowflake data tool and table names.
- **Market data:** Bloomberg-fed tables.
- **The master Excel workbook:** translated to Python and verified method by method.
- **Credit policy limits, memo templates, Google Docs export and users/roles.**
- **The request tracker:** set `tracker.path` to the workbook in the team's synced Google Drive folder, and replace
  the placeholder Mapping, Reviewers and Stages tabs in Excel.

The step-by-step table is in the [README](../README.md#swapping-in-real-data-models-and-templates), and
`templates/reports/README.md` explains memo templates.
