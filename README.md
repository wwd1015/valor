# Valor

A prototype of an agentic enterprise valuation reviewer for a commercial bank's second line.
Valor gives an independent view of the enterprise value (performing deals) or the bank's recovery
(troubled deals) behind a commercial loan. It challenges the first line's valuation assumption by
assumption and ends in a formal opinion. Every input change, agent recommendation, reviewer
challenge and approval is on the record.

**All data, names and numbers are mock.** The bank is "Generic Commercial Bank".

Valor has two parts:

- **Back Office** (this Python app): the valuation review itself.
- **[Front Office](front_office/README.md)**: request intake and tracking (scope and level, team lead sign-off, assignment, priority, delivery risk), built as a Google Sheet with an Apps Script web app because it has to live where the requests and files are.

The Back Office also has a **Requests** tab that does the Front Office's tracking inside this app: the tracker is
an Excel workbook in a Google Drive folder synced to the laptop, and each request links to its case. See
[Requests and the tracker workbook](#requests-and-the-tracker-workbook).

The [overview deck](docs/deck/valor-overview.pdf) explains both parts for leadership and business partners.

- New here? Read the **[user guide](docs/USER_GUIDE.md)**: setup, a full walkthrough, and how to swap in real data.
- Working on the code with Claude Code? See **[CLAUDE.md](CLAUDE.md)**.

## Quick start

```bash
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"
.venv/bin/python scripts/seed_demo_cases.py     # optional: three demo cases at different steps
.venv/bin/python scripts/seed_demo_requests.py  # optional: demo requests in the tracker workbook
.venv/bin/python -m valor                       # http://127.0.0.1:8050
.venv/bin/python -m pytest                      # 53 tests
```

Use **Acting as** (top right) to switch between analysts (makers) and reviewers (checkers).
Run with `VALOR_AGENT_MODE=mock` to use deterministic rules instead of Claude (free, instant, offline).

### Environment variables

| Variable | Default | Purpose |
|---|---|---|
| `VALOR_PORT` | `8050` | Port for the web app |
| `VALOR_AGENT_MODE` | from `config/settings.yaml` (`auto`) | `auto` (Claude if the CLI is on PATH, else rules), `claude`, or `mock` |
| `VALOR_DB` | `var/valor.db` | This laptop's working copy (SQLite) |
| `VALOR_CASES` | `var/cases` | Shared case folder; point at the folder in your synced Drive. With `VALOR_DB`, point both at scratch paths to experiment |
| `VALOR_TRACKER` | `var/tracker/valuation_requests.xlsx` | Request tracker workbook; point at the copy in your synced Drive folder |
| `VALOR_CLAUDE_BIN` | `claude` | Path to the Claude Code CLI |
| `VALOR_DEBUG` | off | `1` runs Dash in debug mode |

## How it fits together

```
Dash UI (valor/ui)  ──►  services (valor/service.py)  ──►  SQLite (cases, inputs, runs, challenges, audit log)
                              │
          ┌───────────────────┼─────────────────────┬──────────────────────┐
   DataSource            Valuation engine       Agent layer             Reports / share
 (valor/data)          (valor/engine)          (valor/agent)           (valor/report, share.py)
 mock CSV ⇄ Snowflake   deterministic Python    claude -p, headless     findings → any template
                        one module per method   judgment + language     Gmail compose link
```

- **Numbers come only from deterministic code**: the officer's workbook read by its cell map, or the engine.
  Claude is used for judgment and language: Excel
  translation, valuation commentary, input-adjustment recommendations, opinion drafts, memo
  narrative and email drafts. Its proposals are input values that a person accepts, edits or
  rejects; the engine then recomputes. `valor/agent/numguard.py` flags any figure in model-written
  prose that does not appear in the engine output.
- **Workflows are config.** `config/workflows/performing.yaml` and `troubled.yaml` define the inputs
  (with their Snowflake source), methods, weights, steps and memo sections. A new workflow is a new
  YAML file; no code change.
- **Policy is config.** LTV and coverage limits and the traffic-light bands are under `policy` in `config/settings.yaml`. All are placeholders.

## The review flow

The valuation and the challenge, including the internal challenge, happen in Excel. Valor gathers the files,
extracts a standard deal profile, fills the officer's workbook, reads every version saved after that, and turns
the final version into findings and a memo. Each case moves through eight steps, with the audit trail alongside.

1. **Inputs**: point Valor at the deal's folder in the team's synced Google Drive (preferred), or upload files
   one by one. Valor recognizes each file: the input workbook by its template and version (`config/underwriter/`),
   a valuation workbook by its tabs, and loan documents (credit memo, term sheet, financial statements, site visit,
   appraisal) by words in their name or first pages. Files it cannot read (Google Sheets/Docs links, .xls, .doc,
   images, workbooks with no saved formula results) are left out with a line saying how to fix them; .xlsm is read
   as saved values, macros never run. Correct a type or leave a file out, then **Confirm files**.
2. **Extract**: one run reads the case's own files. The input workbook (the underwriter's DCF model) is read by its
   cell map: financials, projections, the facility, the first line's valuation, the capital structure and the
   underwriter's DCF inputs and results. Where a row moved, Claude proposes the cell and you decide. Documents are
   read (OCR for scanned pages) into a fixed deal profile, each point checked against its quote.
3. **Market data**, alongside Extract: what is not about the deal (rates, sector parameters, trading comparables,
   precedent and distressed transactions, recovery benchmarks), pulled from the bank's market tables (Snowflake;
   PLACEHOLDER: mock CSVs). The page shows what was read from which table, the market figure beside what the
   underwriter used, and where each figure goes. Leave out peers that do not fit, then **Confirm market data**.
4. **Transfer to workbook**: before writing, Valor shows every workbook cell it will write, the value, where it
   comes from (input file, market data, template default) and how it was worked out. It checks:
   - **Replication:** the underwriter's own inputs, written into the bank's workbook with nothing else changed,
     must reproduce the underwriter's DCF (within 0.5%). A gap (a discounting convention, a hidden adjustment) has
     to be explained before anyone changes an assumption.
   - values from moved rows, template defaults, the underwriter's DCF inputs against market data, peers against
     the first line's multiple, thin peer sets, stale market data, and claims that do not fit the waterfall.

   Problems Valor cannot handle block the write; the rest need a person to confirm them with a note (audited). The
   underwriter's DCF goes in as it was; the bank's other methods (comps, precedents; liquidation and distressed
   going concern) get the confirmed market data, with peers pasted into the workbook's peer lists. Valor then
   reopens the file and checks every cell and formula.
5. **Interim valuations**: upload each interim valuation you save in Excel, with its kind (update, fix, new
   methodology, challenge round, final) and a description. Each is compared with the one before (the first with
   the workbook as transferred, v0): every assumption that changed and how the value moved. Marking one final
   carries its assumptions into the case and has the engine re-compute them as a check.
6. **Findings**: preliminary findings drafted from the final version: the value against the first line, how it
   developed version by version, the assumptions that moved most, the engine check and the deal context. Edit,
   share by Gmail draft, record each stakeholder's answer, and record the opinion (Concur / Concur with
   exceptions / Do not concur).
7. **Approval**: maker-checker. Submitting needs a final version, findings drafted from it, at least one
   stakeholder confirmation and an opinion. A different person with the reviewer role approves (which locks the
   case) or sends it back.
8. **Memo**: written from the confirmed findings, in any template, as HTML (print to PDF), .docx and Markdown,
   plus a prefilled Gmail compose link. Valor never sends email.

The earlier in-app steps (Scope, Assumptions, Valuation, Challenge) are no longer on the menu; their old links
open the matching new step.

## Requests and the tracker workbook

Requests come in by email to a shared mailbox. A person reads each one and enters it on the **Requests** tab.
From there:

1. **Intake.** Company, deal (optional, from the pipeline), requester, deal size, risk rating, requested date,
   a link to the email thread and notes. Valor proposes scope and level from the grid on the Mapping tab.
2. **Sign-off.** A team lead (Reviewers tab, role "Team lead") approves at a level, asks the requester to confirm
   details, or rejects. Differing from the grid, asking or rejecting needs a reason. Asking gives a Gmail compose
   link; Valor never sends email. When the requester answers, someone records the reply and it comes back for
   sign-off.
3. **Assignment.** On approval the request goes to an active reviewer who takes that level, with the lightest open
   load first. The lead can pick the owner instead.
4. **Case.** The owner (or a lead) creates the case for the deal, or links an existing one. The owner is the case's
   analyst. The request moves to In valuation, and the case header links back to it.
5. **Delivered.** When the linked case is approved, the request moves to Delivered. **Sync with cases** does the
   same if the tracker was open in Excel at the time. The owner or a lead then closes it.

The queue ranks open requests by requested date and flags each one Late, At risk, Watch or On track. The projected
finish adds up the expected business days left per stage and level (Stages tab, PLACEHOLDER durations). Once
enough requests have finished a stage, Valor uses the observed median for that stage and level instead.

**The workbook.** `tracker.path` in `config/settings.yaml` (or `VALOR_TRACKER`) points at an `.xlsx` file. Put it
in the team's Google Drive folder, synced to each laptop by Google Drive for desktop, so everyone works on the same
file and can open it in Excel. Valor creates it on first use with five tabs:

| Tab | Who writes it | What it holds |
|---|---|---|
| Requests | Valor | One row per request, with the computed priority, timing flag and projected finish |
| Audit log | Valor | Every status and field change, with who, when and why |
| Mapping | People, in Excel | The scope grid: deal-size band x rating band → in scope and level, versioned by effective date |
| Reviewers | People, in Excel | The team, their Valor user ids, roles and the levels each takes |
| Stages | People, in Excel | Expected business days per stage and level |

Valor is the only writer of Requests and Audit log. Each save takes a lock file next to the workbook, is refused
while the workbook is open in Excel (Excel's `~$` file is present), and replaces the file in one step. Edit the
setup tabs in Excel when nobody is saving; Valor keeps them as they are. Each change is also written to Valor's
hash-chained audit log under the request id.

**Conflicting copies.** The lock file syncs through Drive too, so two laptops saving within a few seconds of each
other can still both save. Drive then keeps both files and renames one (for example
`valuation_requests (1).xlsx`). Valor looks for such copies next to the tracker. While one exists, saving is paused
and the Requests page shows **Merge it**. The merge adds requests that are only in the copy, gives a new id to an
id used for two different requests, takes the later change where both laptops changed the same request, and keeps
every row of both Audit log tabs. The copy then moves to `merged_copies/`, and the merge is logged.

Cases are shared the same way: see [Cases in a shared folder](#cases-in-a-shared-folder), so a request's case link
opens on every laptop.

## Cases in a shared folder

`storage.cases_dir` in `config/settings.yaml` (or `VALOR_CASES`) points at a folder in the team's Google Drive,
synced to each laptop. Everyone who points Valor at it sees every case.

- **One folder per case.** `VAL-2026-0007/` holds `case.json` (everything Valor knows about the case, including its
  audit log) and the case's files: underwriter uploads, workbook versions, loan documents and reports. Paths inside
  `case.json` are relative to the shared folder, since each laptop mounts Drive at its own path.
- **This laptop's SQLite file is a working copy.** After each change Valor writes the case's `case.json` (to a
  temp file, then replaces it, so Drive never uploads half a file). Before each page it reads in any case whose
  `case.json` changed on another laptop. Audit entries are only ever added.
- **Ids.** A new case claims its id by creating its folder. Row ids (runs, reports, uploads, audit entries) are
  generated so that two laptops never hand out the same one.
- **Why not one shared database file.** Syncing a live SQLite file through Drive can corrupt it, even with one
  editor at a time. One small file per case, replaced whole, avoids that.

**Two versions of a case.** One person works a case at a time, so this should be rare. If a case changed on this
laptop and in the shared folder since the last sync, or Drive kept two copies (`case (1).json`), Valor stops
saving and loading that case and pauses changes to it. The case page shows the versions with when each last
changed; keep one. The others move to the case's `history/` folder, and the audit entries from every version stay
on the record, so the audit log can show a fork.

## How the extraction works

**Input workbook.** Valor reads the template name and version from its cover and uses the matching cell map in
`config/underwriter/`. An unknown version is refused. Each field lands in a lane:

| Lane | When | Who decides |
|---|---|---|
| Mapped | A number at the expected cell, under the expected label or one of its other names | Rules |
| Proposed | The row moved or was renamed. Valor lists candidate rows; Claude picks one and says why | You: accept, enter a value with a note, or reject |
| Blocked | A needed field is missing, or a check fails (units, EBITDA above revenue, growth or margins out of range) | Nobody: fix the file |

Claude only chooses a cell; the value is read from it.

**Documents.** Valor reads PDFs (OCR for scanned pages when Tesseract is installed; otherwise those pages are
listed as unread), Word and text. Export Google Docs to PDF or Word first. Claude fills five fixed sections and
must quote its source; Valor drops any point whose quote is not at the cited place. You can edit or remove any
point, with a reason.

**Versions.** Each upload is read by the valuation workbook's cell map (`workbook/mapping.yaml`). Valor uses the
officer's EBITDA as is; normalizing earnings is part of the officer's work in the workbook.

**Mock files.** `python scripts/build_mock_underwriter.py` writes underwriter workbooks to `data/mock/underwriter/`,
loan documents to `data/mock/loan_docs/`, and deal folders as they would sit in Drive to
`data/mock/deal_folders/<deal>/`. The demo cases read from those folders.

## Auditability

`valor/store.py` keeps an append-only audit log: SQLite triggers refuse UPDATE and DELETE, and each entry is
hash-chained to the case's previous entry, so an edit made outside the app is detectable (the Audit trail page shows
whether the chain verifies). It records:

- input changes: field, source value, old and new value, user, time, rationale;
- agent recommendations and their outcomes, reviewer challenges and their resolution;
- every agent call: mode, duration and cost. The prompt and output are saved in `var/agent_runs/`;
- workflow events: data pulls and exports, valuation runs (with an inputs hash), opinions, submit, send back,
  approve, lock, reports (with a findings hash), emails opened.

## Headless Claude calls

`valor/agent/runner.py` shells out to the Claude Code CLI on the laptop. It never calls Bedrock directly;
the CLI is already configured for Bedrock:

```
claude -p "<prompt>" --output-format json --json-schema '<schema>' --append-system-prompt "<prompts/system.md>"
       --tools "" --setting-sources "" --no-session-persistence --max-turns 3 [--model <id>]
```

Each call runs in an empty temp directory with no tools and no project settings, and returns JSON matching
the schema. Prompts are in `prompts/*.md`, one per task: recommend, explain, opinion, narrative, email,
translate_excel. In testing, a call took 15–20 s and cost $0.08–0.11 with the CLI's default model. In
`auto` mode a failed call falls back to the deterministic rules and is logged.

## Excel → Python translation

The mock master workbook (`workbook/master_valuation.xlsx`, built by `scripts/build_mock_workbook.py`) has
DCF, Comps, Precedents, Liquidation and Summary tabs as live formulas. `workbook/mapping.yaml` maps each
engine input and output to a cell. The `formulas` package recalculates the workbook without Excel.

```bash
python -m valor.excel extract                                   # formulas + values → translations/workbook_spec.json
python -m valor.excel propose --method dcf                      # Claude proposes translations/dcf/v1/proposed.py
python -m valor.excel verify  --method dcf --version 1          # run on the workbook's inputs; compare outputs
python -m valor.excel approve --method dcf --version 1 --reviewer m.reyes [--activate]
python -m valor.excel status
```

Approval requires a passing verification, a reviewer role and an unchanged file hash. The approved module is
copied to `valor/engine/translated/`, recorded in `translations/registry.json` and, with `--activate`, wired
into `config/engine.yaml`. `tests/test_workbook_parity.py` checks the active engine against the workbook on every
test run; the Engine page does the same on demand.

## Swapping in real data, models and templates

| Placeholder | Where | What to do |
|---|---|---|
| Snowflake data tool | `valor/data/snowflake_adapter.py` | Implement `_query` with the internal tool; set `data.source: snowflake` |
| Real table names | `config/data_sources.yaml` | Replace the physical names; keep the logical column names (alias in SQL) |
| Market data | `data/mock/mkt_*.csv` | Point the `mkt_*` entries at the Bloomberg-fed tables |
| First-line packages | `data/mock/first_line_valuation.csv` | Map to where deal teams record their valuation |
| Master workbook | `workbook/master_valuation.xlsx`, `workbook/mapping.yaml` | Drop in the real workbook, map its cells, run the translation workflow per method |
| Valuation methods | `config/engine.yaml` | Point a method at another module with the same `build_inputs` / `run` contract |
| Input sources and defaults | `config/workflows/*.yaml` | Each input's `source` string; the syntax is at the top of performing.yaml |
| Credit policy | `config/settings.yaml` (`policy`, `review`), `valor/engine/checks.py` | Replace with the bank's limits and thresholds |
| Report templates | `templates/reports/` | See `templates/reports/README.md` |
| Google Docs / Gmail draft | `apps_script/Code.gs`, `google.apps_script_url` | Deploy as a web app; the Deliver step enables its buttons |
| Users and roles | `config/users.yaml` | Replace with SSO / entitlements; "Acting as" is a stand-in |
| Request tracker | `tracker.path` in `config/settings.yaml` | Point at the workbook in the team's synced Google Drive folder |
| Scope grid, team, stage durations | Mapping, Reviewers and Stages tabs of the tracker | Replace the PLACEHOLDER rows in Excel; add a new Mapping version instead of editing a row |

## Design language

One set of rules across every page (helpers in `valor/ui/components.py`):

- **Page / step header** (`step_head`): serif title, up to three chips, one primary action on the right. No
  explanatory prose; explanations live in ⓘ tooltips (`tip`).
- **Section** (`section`): every content block is a white sheet with a serif title, an optional ⓘ and actions
  on the right.
- **Metric tiles** (`kpis`, `.card` with `.big`): numbers lead, words follow.
- **Expanding cards** (`expandable`): any card with detail behind it grows into a centred sheet (home cases,
  method workings, loan metrics, engine methods). Click to open, Esc to close.
- **Gold-topped cards** (`.gate`): reserved for decisions (opinion, submit, approve).
- **Colour carries meaning only**: green / amber / red for status and variance, brass for changes made by a
  person, navy for actions.
- **Next →** at the bottom of each step.

The palette is navy (`#004977`) on cool paper with one brass accent, Fraunces headings and Hanken Grotesk body
text (`valor/ui/assets/valor.css`).

## Repository map

```
config/            settings (agent, policy, review), data-source table map, users, engine registry, workflows/*.yaml,
                   underwriter/*.yaml (cell maps per underwriter template version)
data/mock/         placeholder Snowflake tables (scripts/seed_mock_data.py)
workbook/          mock master workbook + cell mapping (scripts/build_mock_workbook.py)
prompts/           system prompt and one prompt per agent task
templates/reports/ memo templates (Jinja2 + Markdown)
docs/USER_GUIDE.md setup and usage guide
valor/data/        DataSource interface, mock, Snowflake adapter stub, input resolvers
valor/engine/      dcf, comps, precedents, liquidation, distressed, waterfall, review (downside, reserve,
                   policy, first-line comparison), checks
valor/agent/       claude -p runner, tasks, numguard
valor/excel/       workbook recalculation, parity, translation CLI
valor/report/      findings builder and renderers (HTML, .docx, Markdown)
valor/transfer.py  underwriter workbook -> valuation workbook (lanes, checks, writing the copy)
valor/versions.py  workbook versions: read by cell map, change view, final
valor/inputs.py    input files: folder scan, recognition by template, tabs and words
valor/profile.py   loan documents -> deal profile with verified citations
valor/prelim.py    preliminary findings from the final workbook version
valor/casefiles.py cases in the shared folder: save, load, conflicting versions
valor/tracker.py   request tracker workbook: file access (lock, Excel check), scope grid, assignment, timing
valor/service.py   every state change (requests, cases, inputs, runs, recommendations, opinion, challenges, maker-checker)
valor/ui/          Dash app: app.py (shell, callbacks, file routes), pages/, components.py, charts.py, assets/
apps_script/       Google Workspace hook (placeholder)
front_office/      Front Office: Apps Script tracker (src/), Node tests on an in-memory Sheet (test/), README
scripts/           seed mock data, build the workbook, seed demo cases
tests/             engine, workbook parity, workflow / maker-checker / challenges / audit
var/               runtime data (SQLite, reports, agent run logs); gitignored
```
