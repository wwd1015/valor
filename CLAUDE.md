# CLAUDE.md

Guidance for Claude Code when working in this repository. User-facing docs: `README.md` (overview) and
`docs/USER_GUIDE.md` (setup and walkthrough).

## What this is

Valor is a prototype second-line enterprise valuation reviewer for a commercial bank (Python 3.12, Dash 3.1,
SQLite). All data is mock; treat the bank as generic and never add real institution names or confidential data.

## Commands

```bash
.venv/bin/python -m pytest -q                                   # 57 tests; must stay green
.venv/bin/python -m valor                                       # app on :8050 (VALOR_PORT to change)
VALOR_AGENT_MODE=mock .venv/bin/python -m valor                 # no Claude calls
.venv/bin/python scripts/seed_demo_cases.py                     # demo cases into var/valor.db
.venv/bin/python scripts/seed_demo_requests.py                  # demo requests into the tracker workbook
.venv/bin/python scripts/seed_mock_data.py                      # regenerate data/mock/*.csv
.venv/bin/python scripts/build_mock_workbook.py                 # regenerate the workbook + mapping
.venv/bin/python -m valor.excel status                          # engine vs workbook parity
```

- The server does not hot-reload. After changing Python, CSS or JS, restart it, and tell the user to hard-refresh
  (Cmd+Shift+R): an open tab keeps the old JavaScript.
- To try changes without touching the user's cases, run with scratch paths for all three stores:
  `VALOR_DB=<scratch.db> VALOR_CASES=<scratch dir> VALOR_TRACKER=<scratch.xlsx> VALOR_PORT=<other port>`. Never
  edit, delete or reseed `var/valor.db`, the shared case folder (`storage.cases_dir`) or the tracker workbook
  (`tracker.path`) without asking; they hold the team's working cases and requests. Scripts save the cases they
  change to the case folder on exit.
- Tests run with `VALOR_AGENT_MODE=mock`, a temp DB, a temp case folder and a temp tracker workbook
  (`tests/conftest.py`); they never call Claude.

## Invariants (do not break)

1. **Numbers come only from deterministic code**: the engine (`valor/engine/`) or a rule-based read of a
   workbook by its cell map (`valor/transfer.py`, `valor/versions.py`). Claude may propose *input* values or
   choose which cell holds a figure (the value is then read from that cell, and a person confirms), and it
   writes prose. Never let model output become a valuation figure. Model prose goes through
   `valor/agent/numguard.py`. The valuation and the challenge happen in Excel: the officer's final workbook holds
   the official figures, and the engine re-computes the final assumptions as a check. Preliminary findings are a
   fixed template over figures from the workbook, the versions and the engine.
2. **Every state change goes through `valor/service.py`** and writes the audit log (`store.audit`). The UI never
   writes to the database directly.
3. **The audit log is append-only and hash-chained per case** (`valor/store.py`). Don't add UPDATE/DELETE paths or
   change the hash fields. Loading a case from the shared folder only adds audit entries.
4. **Every input change needs a rationale.** Adjustments go through `service.adjust_input`, including those
   applied from agent recommendations and reviewer challenges.
5. **Maker-checker:** the submitter cannot approve (`review.allow_self_approval: false`). Submitted cases are
   frozen (`ensure_editable`). Approved cases are locked. With workbook versions, submitting also needs a final
   version, findings drafted from it and at least one stakeholder confirmation.
6. **The engine must match the workbook.** `tests/test_workbook_parity.py` must pass. A method module exposes
   `VERSION`, `build_inputs(values, claims)` and `run(inputs) -> MethodResult`.
7. **Claude is reached only via `claude -p`** in `valor/agent/runner.py` (empty cwd, no tools, JSON schema).
   Never call Bedrock or any API directly. Every task needs a deterministic `mock` fallback.
8. **Never send email.** Sharing is a Gmail compose link or an Apps Script *draft*.
9. **Deal facts come from the input file; market data is confirmed before the transfer.** Extraction reads only
   the case's files (`service.run_extraction`): the deal's figures, facility, first-line valuation, capital
   structure and the underwriter's DCF inputs and results come from the input workbook by its cell map. Market
   data (`valor/market.py`, `service.pull_market`, `confirm_market`) feeds only the bank's own methods (peers,
   distressed multiples, recovery benchmarks); the underwriter's DCF inputs are written as they are. The transfer
   (`transfer.plan`, `finalize`) writes nothing until every *block* check is cleared and every *decide* check is
   confirmed with a note (`transfer.acknowledge`), including the replication: the underwriter's inputs in the
   bank's workbook must reproduce the underwriter's DCF. `service.pull_data` is legacy (engine tests, old pages).
10. **Profile points are verified.** `profile.verify` keeps a deal profile point only if its quote is found at
   its cited document and place. A section with no kept point says "Not found"; never fill it.
11. **The transfer never guesses a layout.** An underwriter template version without a map in
   `config/underwriter/` is refused, and nothing is written while a proposal is open or a check blocks.
12. **The tracker workbook has one writer.** Valor writes only the Requests and Audit log tabs, only through
   `tracker.edit()` (lock file, refused while Excel has the file open, atomic replace), and only from
   `valor/service.py`. People own the Mapping, Reviewers and Stages tabs; never write them. A request's owner is
   the analyst of its case. While Drive has left a conflicting copy, saves are refused until
   `service.merge_tracker_conflicts` merges it; never delete a copy without merging.
13. **Cases live in the shared case folder** (`valor/casefiles.py`). The SQLite file is a working copy. A case is
   saved whole to its `case.json` with an atomic replace after each change, and loaded before each page. Never sync
   the SQLite file itself. Row ids in case tables come from `store.new_id()` (never AUTOINCREMENT), case ids are
   claimed by creating the case folder, and saved paths are relative to the shared folder. When a case changed in
   two places, nothing is saved or loaded for it and edits are refused until a person keeps one version through
   `service.resolve_case_conflict`; the others go to the case's `history/` folder.

## Where things go

| Change | Where |
|---|---|
| New input or default | `config/workflows/<workflow>.yaml` (`source` syntax documented at the top of performing.yaml); resolvers in `valor/data/resolvers.py` |
| New workflow | A new YAML in `config/workflows/` |
| Policy limits, thresholds | `config/settings.yaml` (`policy`, `review`); rule checks in `valor/engine/checks.py` |
| New valuation method | A module in `valor/engine/`, registered in `config/engine.yaml`, mapped in `workbook/mapping.yaml`, with parity coverage |
| Review analytics (downside, reserve, policy tests, first-line comparison, suggested verdict) | `valor/engine/review.py` |
| New agent task | Function in `valor/agent/tasks.py` (schema + mock), prompt in `prompts/<task>.md` |
| New data table | `config/data_sources.yaml`, `data/mock/<name>.csv` (via `scripts/seed_mock_data.py`), accessor on `DataSource` |
| Memo content | `valor/report/findings.py` (data) and `templates/reports/*.md.j2` (layout) |
| UI | `valor/ui/pages/case.py` (case steps), `cases.py` (home, new case), `engine.py`; callbacks in `valor/ui/app.py` |
| Underwriter template version | A cell map in `config/underwriter/<template>_<version>.yaml` (fields, aliases, targets) |
| Transfer lanes and checks | `valor/transfer.py`; the cell-picking task is `transfer_proposals` in `valor/agent/tasks.py` |
| Interim valuations (workbook versions), change view against v0, final | `valor/versions.py` (reads by `workbook/mapping.yaml`) |
| Deal profile sections, document reading | `valor/profile.py`; prompt `prompts/deal_profile.md` |
| Case steps: Inputs, Extract, Transfer to workbook, Interim valuations, Findings | `valor/ui/pages/flow.py`; panels reused from `option2.py` (Market data in `market.py`) |
| File recognition (folder scan, types) | `valor/inputs.py`; state in the case's `extras["inputs"]` via `service.scan_inputs` and friends |
| Preliminary findings and confirmations | `valor/prelim.py`; state in `extras["findings"]` via `service.draft_findings`, `record_confirmation` |
| Market data step (pull, provenance, peers kept, confirm, peer-list layout) | `valor/market.py`, `valor/ui/pages/market.py`; state in `extras["market"]` via `service.pull_market`, `set_market_row`, `confirm_market` |
| Transfer checks, replication, cell-by-cell plan | `transfer.plan`, `transfer.replicate`, `transfer.acknowledge`; thresholds under `transfer` in `config/settings.yaml`; UI `flow.transfer_step` |
| Deal facts and capital structure in the input file | `deal_facts`, `first_line`, `capital_structure` in `config/underwriter/<template>_<version>.yaml`; read in `valor/transfer.py` |
| Mock deal folders read by the demo | `scripts/build_mock_underwriter.py` -> `data/mock/deal_folders/<deal>/` |
| Shared case folder: save, load, versions, case ids | `valor/casefiles.py`; `storage.cases_dir` in `config/settings.yaml` |
| Request tracker: tabs, columns, scope grid, assignment, timing | `valor/tracker.py`; settings under `tracker` in `config/settings.yaml` |
| Request state changes (intake, sign-off, case link, delivered) | `valor/service.py` (requests section) |
| Requests pages | `valor/ui/pages/requests.py`; intake callbacks and `rq-*` actions in `valor/ui/app.py` |
| Mock underwriter files and loan documents | `scripts/build_mock_underwriter.py` -> `data/mock/underwriter/`, `data/mock/loan_docs/` |

## UI conventions

Follow the design language in `README.md` ("Design language") and reuse `valor/ui/components.py`:

- `step_head` for each step; `section` for every content block; `kpis` / `.card` tiles for numbers.
- `expandable` for any card with detail behind it. Put the returned sheets outside animated panels (they are
  `position: fixed`).
- `tip` (ⓘ) for explanations, sources, paths and hashes. Avoid explanatory paragraphs on the page.
- `.gate` (gold top) only for decisions: opinion, submit, approve.
- Colour carries meaning only. Navy (`--primary-*`) is for actions, brass for human changes, and
  green/amber/red for status.
- Buttons that trigger actions use the pattern id `{"type": "act", "name": ...}`, handled by `dispatch` in
  `app.py`. Form fields read by actions use `{"type": "field", "name": ...}`.
- Client-side behaviour (filter chips, expanding sheets, anchor scroll) lives in `valor/ui/assets/interactions.js`.
- After a UI change, render every page at least once, e.g.
  `from valor.ui.app import route; route('/case/VAL-2026-0001/valuation', 0, 'a.chen')`, and check for
  "Error rendering". Screenshot the changed pages with the gstack browse tool.

## Style

- Prose in the UI and docs is plain and short: no marketing tone, no em-dash asides.
- Money is USD millions (`valor/fmt.py`: `money`, `pct`, `fmt`). Percentages are stored as decimals.
- Keep placeholders clearly marked (`PLACEHOLDER` / `TODO(bank)`), so real data, models and templates can be dropped in.
