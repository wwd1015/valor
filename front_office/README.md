# Valor Front Office: valuation request intake and tracker (phase 1)

Valor has two parts. The **Front Office** (this folder) takes in valuation requests and tracks scope, level, sign-off, owner, priority and delivery risk for each one. The **Back Office** (the Python app at the root of this repo) does the valuation itself.

They are separate because of the environment: the Back Office runs through Claude Code on an analyst's laptop and cannot reach Gmail or Drive, while the Front Office has to live in Google Workspace, where the requests and files are.

Phase 1 is the tracker. It is a Google Sheet as the source of truth with an Apps Script web app on top, styled like the Back Office. Requests are entered by hand. From phase 2, the mailbox watcher creates them.

## Set up (about 10 minutes)

1. Create a new Google Sheet, then open **Extensions → Apps Script**.
2. Create one script file for each `.gs` file in `src/` (Config, Rules, Store, Api, Intake, Mailbox, Setup, WebApp) and one HTML file for each `.html` file (Index, Ledger, Styles, App). Paste in the contents.
   - Or, with [clasp](https://github.com/google/clasp), run `clasp create --type sheets` and then `clasp push` from `src/`.
3. Open **Project Settings**, tick "Show appsscript.json", and paste in `src/appsscript.json`.
4. Run `setupTracker` once and approve the permissions. This creates the tabs with placeholder data. If you want sample rows, run `seedDemoRequests`.
5. Click **Deploy → New deployment → Web app**. Execute as *User accessing the web app*, with access for *your domain*.
6. Share the Sheet with edit access for everyone who uses the app, since the app writes as each user.
7. Optional: run `installTriggers` to refresh priority and risk every weekday at 6am.

## Tabs

| Tab | What it holds | You change it when |
| --- | --- | --- |
| Requests | One row per request. `priority`, `risk_flag` and `projected_finish` are written by the app | Never by hand (use the app, so every change is logged) |
| Mapping | The scope and level grid: deal-size band × rating band, giving in scope and level | Scope criteria change. Add a row with a higher `version` and an `effective_date` instead of editing |
| Reviewers | Name, email, role and the `levels` each person takes. Blank levels means signs off only | Team changes |
| Stages | Expected business days per stage and level | Rarely. Observed medians take over automatically |
| Audit log | Every creation, rule result, override, sign-off, assignment, draft, edit and status change, with who, when and why | Never |
| Settings | Team lead email, demo mode, watch threshold, sample size for observed timings, email template, and the phase 2 mailbox and Drive settings | Going live |

## How it decides

- **Scope and level:** the grid in the Mapping tab, looked up by deal size and risk rating. Bands include their lower edge.
- **Sign-off:** the team lead confirms the grid's call or overrides it, and an override needs a reason. "Ask requester" saves a Gmail draft and never sends it. When the requester replies, the lead either confirms the original decision or overrides it with new values.
- **Assignment:** the request goes to the active reviewer whose `levels` include the request's level and who has the lightest open load. The lead can choose someone else.
- **Priority:** open requests are ranked by due date, nearest first.
- **Risk:** expected finish is today plus the time left in the current stage plus every later stage, in business days. It is Late if the due date has passed, At risk if the expected finish is after the due date, and Watch if the slack is 2 business days or less.
- **Prediction:** each stage switches from the placeholder duration to the observed median once `observed_min_sample` cases have finished it (default 8). The source shows on the Rules page.

## Going live checklist

- [ ] Replace the placeholder grid in Mapping with the real criteria.
- [ ] Replace the placeholder team in Reviewers, and set `team_lead_email` in Settings.
- [ ] Set `demo_mode` to FALSE. This removes the "view as" picker, so roles come from the signed-in user.
- [ ] Delete the demo rows from Requests and Audit log.
- [ ] Adjust the clarification email template in Settings.

## Placeholders, clearly marked

- The grid cutoffs and levels (`placeholderMapping_` in Setup.gs).
- The team (`placeholderReviewers_`).
- Stage durations (`placeholderStages_`).
- The 1 to 10 rating scale. If the bank's scale differs, change the bands in Mapping.
- The request email format (`INTAKE_FORMAT` in Intake.gs), the mailbox address and query, and the Drive folder ids and naming rules.
- Holidays are not modelled yet. Business days are Monday to Friday.

## Tests

From this folder, `npm test` runs the real `.gs` files under Node against an in-memory Sheet, Gmail and Drive. It covers the rules, timing, assignment, roles, a full request lifecycle, the email parser, and every mailbox path: off, dry run, new request, triage, re-runs, replies, filing, labels and the sheet migration. `npm run preview` builds `preview/index.html` (git-ignored), the real UI on the same in-memory backend with demo data, which you can open in any browser.

## Phase 2: mailbox and Drive (built, not wired)

The code is in `src/Intake.gs` (reads a request email) and `src/Mailbox.gs` (Gmail and Drive). It does nothing until
someone turns it on. Settings `mailbox_mode` is `off` by default, and no schedule is installed.

One run does four things:

1. **New request emails** that match `mailbox_query` become requests in Pending sign-off. The company, requester,
   received date and any deal size, rating and requested date in the body are read with plain rules. Attachments are
   saved to a folder under `drive_intake_folder_id`, and the thread gets the `VR/New` and `VR/Processed` labels.
   An email with no company name gets `VR/Needs triage` and no row.
2. **Requester replies.** If a request is Awaiting requester and the requester answers in the thread, it moves to
   Reply received on its own. This is the only automatic status change. Replies from the team are ignored.
3. **Filing.** Once the lead signs off, the request's folder is renamed with `filed_name_template` and moved under
   `drive_filed_folder_id`, in a folder for its year.
4. **Labels follow status**: `VR/New`, `VR/Awaiting requester`, `VR/Reply received`, `VR/Filed`, `VR/Delivered` and
   `VR/Rejected`.

Each step runs once per thread or request, so a run that stops halfway is finished by the next.

If the email does not carry the deal size or rating, the request shows **Needs data**. The lead types the values in
at sign-off. Filling a blank is logged as `data_entered`, not as an override, so no reason is needed unless the lead
changes the grid's call.

**Turning it on, in order**

1. Edit `INTAKE_FORMAT` at the top of `src/Intake.gs` to match a real request email. It is a placeholder until then.
2. Fill in the Settings rows `mailbox_address`, `mailbox_query`, `drive_intake_folder_id`, `drive_filed_folder_id`,
   `folder_name_template` and `filed_name_template`.
3. Run setupTracker again. It adds the new columns and settings to an existing sheet and keeps the data.
4. Point `mailbox_query` at a **test mailbox**. Use **Valor Front Office → Mailbox: dry run**, which reports what it
   would do and writes nothing.
5. Set `mailbox_mode` to `live`, run `runMailbox` once by hand, and check the rows, folders and labels.
6. Only then run `installMailboxTrigger` once. It checks the mailbox every 10 minutes. `removeMailboxTrigger` stops it.

**Access.** The script must run as an account that can read the shared mailbox (delegated access) and write to both
Drive folders. The project now asks for Gmail modify and Drive scopes. The web app runs as each user, so every user
sees those scopes when they first open it. If that is a problem, move `Intake.gs` and `Mailbox.gs` into a separate
script project that runs as the mailbox account.

## Next phases

2. Mailbox and Drive: built, not wired (see "Phase 2" above).
3. Script and OCR extraction of the attachment fields.
4. The requester loop on the live thread, where the reply is detected automatically.
5. Stakeholder dashboard, at-risk alerts, and a case export into the Back Office.

## Screens

![Queue](docs/1-queue.png)
![Sign-off](docs/2-signoff.png)
![Request detail](docs/5-request.png)
