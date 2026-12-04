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

This creates three cases, each reading its files from a mock deal folder in `data/mock/deal_folders/`:

| Case | Borrower | Workflow | Where it stands |
|---|---|---|---|
| VAL-2026-0001 | Ironvale Manufacturing | Troubled | Two versions, final, findings confirmed, approved and locked, memo written |
| VAL-2026-0002 | Harbor Point Logistics | Performing | Three versions (methodology, challenge round, final), findings confirmed, submitted and waiting for a reviewer |
| VAL-2026-0003 | Bluepeak Software | Performing | Folder scanned on the Inputs step; files not confirmed yet |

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
.venv/bin/python -m pytest -q                   # expect "53 passed"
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
  the eight steps (Inputs, Extract, Market data, Transfer to workbook, Interim valuations, Findings, Approval, Memo): ✓ means done, an amber
  number means something to do there.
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
| Input workbook / output workbook | The input workbook is the underwriter's file Valor reads. The output workbook is the valuation workbook Valor fills for the officer, who then works in it in Excel. |
| Version | A save of the output workbook, uploaded with its kind (update, fix, new methodology, challenge round, final) and a description. |
| Preliminary findings | Drafted from the final version and shared with stakeholders to confirm before the memo. |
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

Act as **Avery Chen · analyst** and open Bluepeak Software (draft), or start a new case. The valuation work
itself happens in Excel; Valor handles everything around it.

1. **New case.** Usually a case starts from an assigned request (section 4). To start one directly, choose the
   valuation request; the workflow is suggested from the deal's risk status. Then **Create case**.
2. **Inputs.**
   - Press **Choose folder…** and pick the deal's folder in your synced Google Drive. Your computer's own folder
     window opens (Valor runs on your laptop, so it can ask the system for the folder). For the demo, Bluepeak
     already points at `data/mock/deal_folders/D-1003`. Or press **Upload files** to add them one by one. On a
     computer with no folder window available, a path field appears instead.
   - Check the list. Each file shows the type Valor recognized and why: the input workbook by its template and
     version, documents by words in their name or first pages. Fix a type in its dropdown, or untick a file to
     leave it out (the presentation in the demo is not used).
   - Files Valor cannot read are left out and say how to fix them: Google Sheets and Docs (Drive keeps only a
     link on your laptop; download them as .xlsx or .docx), old or binary Office formats (.xls, .xlsb, .doc),
     slides, images, and workbooks whose formulas have no saved result (open in Excel, let it calculate, save).
     Fix the file, **Rescan**, and it is picked up. A file with a warning cannot be confirmed.
   - Macro-enabled workbooks (.xlsm), as underwriters often share, are read like .xlsx: Valor reads the values
     Excel saved and never runs the macros.
   - Press **Confirm files**. If files are added to the folder later, **Rescan** and confirm again.
3. **Extract.**
   - Press **Run extraction**. Valor reads the input workbook by its cell map and the documents into the deal
     profile. It reads only the case's files: no bank data is pulled here.
   - **From the input workbook**: fields found where the map expects them are copied by rule. Where an
     underwriter moved or renamed a row, check the proposed cell and value, then **Accept**, enter a value with a
     note (**Use this value**), or **Reject**.
   - **Deal profile from the documents**: five sections, each point with its document and place. A section the
     documents do not cover says "Not found". Edit or remove a point if the wording is off; give a reason.
   - **Review facts** at the top show the exposure, the rate, the first line's value and assumptions, and the
     capital structure, all read from the input workbook's Facility and Capital structure sheets.
4. **Market data** (can run alongside Extract once the files are confirmed).
   - Press **Pull market data**. **What was pulled** lists each market table Valor read, its filter (the
     borrower's sector), the rows and the as-of date.
   - **Figures and where they go** shows each market figure beside what the underwriter used, and what the
     transfer will write. The underwriter's DCF inputs are written as the underwriter had them; the market
     figures beside them are for comparison.
   - Untick peers that do not fit. The percentiles update. The kept peers are pasted into the workbook's peer
     lists (`Comps!A3:C9`, `Precedents!A3:C8`) at the transfer.
   - Press **Confirm market data**. Pulling again or changing a peer needs a new confirmation.
5. **Transfer to workbook.**
   - **Cell by cell** lists every workbook input cell: the value, where it comes from (input file, market data,
     template default) and how it was worked out (copied, USD thousands to millions, a ratio of two cells, a
     formula over the pasted peers).
   - **Check before writing**: *Fix first* items stop the write and link to where to fix them. *Confirm* items
     need your note, which goes to the audit trail: the replication (below), values from moved rows, template
     defaults, the underwriter's DCF inputs against market data, peers against the first line's multiple, thin
     peer sets and old market data.
   - **Replication:** Valor writes the underwriter's own inputs into a copy of the bank's workbook, with nothing
     else changed, and recalculates it. The DCF must give the underwriter's DCF value. If it does not, find out
     why (for example mid-year against year-end discounting) before you change any assumption, and say what you
     found. Harbor Point in the demo shows this.
   - Press **Write the workbook**. Valor reopens the file and checks every cell and formula (**Read-back
     check**). **Download the workbook** and work in Excel.
6. **Interim valuations.**
   - Each time you save an interim valuation in Excel, choose its kind (Update, Fix, New methodology, Challenge
     round, Final), describe it in a line, and **Upload interim valuation**.
   - **How the value moved** starts at v0, the workbook as transferred, then shows each interim valuation with who
     saved it, when, how many assumptions changed and the value. Each card lists the assumptions that changed
     since the one before.
   - Upload the last one as **Final**, or press **Mark final** on any of them with a reason. Its assumptions are
     carried into the case, each logged, and the engine re-computes them as a check.
7. **Findings.**
   - Press **Draft findings**. The draft covers the value against the first line, how it developed version by
     version, the assumptions that moved most, the engine check and the deal context. Edit the text if needed
     (saving it clears any recorded answers).
   - Enter the stakeholders' emails and press **Prepare email**, then **Open in Gmail** to send it yourself.
   - When they answer, record who answered, **Confirmed** or **Asked for changes**, and a note.
   - Record your **opinion** below: the rules suggest a verdict; choose yours, give a rationale and save it.
8. **Approval.**
   - The checklist shows what is missing. Submitting needs a final version, findings drafted from it, at least
     one confirmation and an opinion.
   - Add a note and **Submit**. The case is frozen while it is reviewed.
9. **Memo.**
   - Choose a template (full memo, one-page summary or slides) and press **Generate**.
   - Download .docx, open the HTML and print it to PDF, or download Markdown. **Share** pre-fills a Gmail draft.

---

## 6. Walkthrough: reviewer

Act as **Morgan Reyes · reviewer** and open Harbor Point Logistics (In review).

1. Read the case: **Versions** for how the value developed and what changed in each round, **Findings** for the
   draft, the stakeholder answers and the opinion, and the **Audit trail**.
2. Decide on the Approval step:
   - **Approve and lock:** the case becomes read-only.
   - **Send back** with a comment saying what to change in the workbook.

You can't approve a case you submitted. Analysts can't approve at all.

### When a case comes back (analyst)

The red bar shows the reviewer's comment. Make the change in Excel, upload it as a new version (for example a
Challenge round or a Fix), mark the new final version, redraft the findings, get them confirmed again and
resubmit.

---

## 7. Troubled deals

Open Ironvale Manufacturing. The flow is the same. The workbook's Liquidation tab holds the asset recovery rates,
wind-down costs and the distressed going-concern multiple, and the claims stack runs through a recovery
waterfall. The findings report the liquidation recovery and the distressed going-concern range; the memo adds the
specific reserve.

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
| "Mark a workbook version final before submitting" | On Versions, upload the last version as Final, or press **Mark final** on one. |
| "The final version changed after the findings were drafted" | On Findings, press **Redraft**, then get the findings confirmed again. |
| A file shows the wrong type on Inputs | Pick the right type in its dropdown; Valor keeps your choice when it rescans. |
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
