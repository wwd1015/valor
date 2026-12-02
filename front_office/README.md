# Valor Front Office: valuation request intake and tracker (phase 1)

Valor has two parts. The **Front Office** (this folder) takes in valuation requests and tracks scope, level, sign-off, owner, priority and delivery risk for each one. The **Back Office** (the Python app at the root of this repo) does the valuation itself.

They are separate because of the environment: the Back Office runs through Claude Code on an analyst's laptop and cannot reach Gmail or Drive, while the Front Office has to live in Google Workspace, where the requests and files are.

Phase 1 is the tracker. It is a Google Sheet as the source of truth with an Apps Script web app on top, styled like the Back Office. Requests are entered by hand. From phase 2, the mailbox watcher creates them.

## Set up (about 10 minutes)

1. Create a new Google Sheet, then open **Extensions → Apps Script**.
2. Create one script file for each `.gs` file in `src/` (Config, Rules, Store, Api, Setup, WebApp) and one HTML file for each `.html` file (Index, Ledger, Styles, App). Paste in the contents.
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
| Settings | Team lead email, demo mode, watch threshold, sample size for observed timings, email template | Going live |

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
- Holidays are not modelled yet. Business days are Monday to Friday.

## Tests

From this folder, `npm test` runs the real `.gs` files under Node against an in-memory Sheet. It covers the rules, timing, assignment, roles and a full request lifecycle. `npm run preview` builds `preview/index.html` (git-ignored), the real UI on the same in-memory backend with demo data, which you can open in any browser.

## Next phases

2. Mailbox watcher: creates rows from the shared mailbox, applies labels and files attachments to Drive.
3. Script and OCR extraction of the attachment fields.
4. The requester loop on the live thread, where the reply is detected automatically.
5. Stakeholder dashboard, at-risk alerts, and a case export into the Back Office.

## Screens

![Queue](docs/1-queue.png)
![Sign-off](docs/2-signoff.png)
![Request detail](docs/5-request.png)
