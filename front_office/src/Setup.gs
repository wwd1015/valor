/**
 * One-time setup. Open the Sheet → Extensions → Apps Script → run setupTracker().
 * It creates any missing tab with headers and placeholder data. It never overwrites a tab that has data.
 */

function onOpen() {
  SpreadsheetApp.getUi().createMenu(APP.name)
    .addItem('Set up tabs', 'setupTracker')
    .addItem('Add demo requests', 'seedDemoRequests')
    .addItem('Refresh priority and risk', 'refreshComputed')
    .addSeparator()
    .addItem('Mailbox: dry run (reads only)', 'mailboxDryRun')
    .addToUi();
}

function setupTracker() {
  var ss = SpreadsheetApp.getActive();
  ensureTab_(ss, SHEETS.requests, REQUEST_COLUMNS, []);
  ensureTab_(ss, SHEETS.mapping, MAPPING_COLUMNS, placeholderMapping_());
  ensureTab_(ss, SHEETS.reviewers, REVIEWER_COLUMNS, placeholderReviewers_());
  ensureTab_(ss, SHEETS.stages, STAGE_COLUMNS, placeholderStages_());
  ensureTab_(ss, SHEETS.audit, AUDIT_COLUMNS, []);
  ensureTab_(ss, SHEETS.settings, ['key', 'value'], Object.keys(DEFAULT_SETTINGS).map(function (k) { return [k, DEFAULT_SETTINGS[k]]; }));
  migrate_(ss);
  var def = ss.getSheetByName('Sheet1');
  if (def && def.getLastRow() === 0 && ss.getSheets().length > 1) ss.deleteSheet(def);
}

/** Brings a phase 1 sheet up to date: adds missing Requests columns and Settings keys, never removes or reorders. */
function migrate_(ss) {
  var req = ss.getSheetByName(SHEETS.requests);
  if (req && req.getLastRow() > 0) {
    var head = req.getRange(1, 1, 1, req.getLastColumn()).getValues()[0];
    var add = REQUEST_COLUMNS.filter(function (c) { return head.indexOf(c) < 0; });
    if (add.length) req.getRange(1, head.length + 1, 1, add.length).setValues([add]).setFontWeight('bold');
  }
  var set = ss.getSheetByName(SHEETS.settings);
  if (set && set.getLastRow() > 0) {
    var keys = set.getRange(1, 1, set.getLastRow(), 1).getValues().map(function (r) { return r[0]; });
    Object.keys(DEFAULT_SETTINGS).forEach(function (k) { if (keys.indexOf(k) < 0) set.appendRow([k, DEFAULT_SETTINGS[k]]); });
  }
}

function ensureTab_(ss, name, headers, rows) {
  var sh = ss.getSheetByName(name) || ss.insertSheet(name);
  if (sh.getLastRow() > 0) return sh;
  sh.getRange(1, 1, 1, headers.length).setValues([headers]).setFontWeight('bold');
  if (rows.length) sh.getRange(2, 1, rows.length, headers.length).setValues(rows);
  sh.setFrozenRows(1);
  return sh;
}

/**
 * PLACEHOLDER grid: 4 deal-size bands × 4 risk-rating bands (rating 1 = strongest, 10 = weakest).
 * Replace the cutoffs and levels with the real scope criteria; add a new version row instead of editing.
 */
function placeholderMapping_() {
  var sizes = [['< $10M', 0, 10e6], ['$10–50M', 10e6, 50e6], ['$50–150M', 50e6, 150e6], ['≥ $150M', 150e6, '']];
  var ratings = [['RR 1–4', 1, 5], ['RR 5–6', 5, 7], ['RR 7–8', 7, 9], ['RR 9–10', 9, 11]];
  // level by [size][rating]; 0 = out of scope
  var grid = [
    [0, 0, 1, 2],
    [0, 1, 2, 3],
    [1, 2, 3, 3],
    [2, 3, 3, 3],
  ];
  var rows = [];
  sizes.forEach(function (s, i) {
    ratings.forEach(function (r, j) {
      var lvl = grid[i][j];
      rows.push(['S' + (i + 1) + 'R' + (j + 1), s[0], s[1], s[2], r[0], r[1], r[2], lvl > 0 ? 'TRUE' : 'FALSE', lvl || '', 1, '2026-01-01']);
    });
  });
  return rows;
}

/** PLACEHOLDER team: up to five reviewers; `levels` lists the request levels each can take. */
function placeholderReviewers_() {
  return [
    ['Avery Lead', 'lead@example.com', 'Team lead', '', 'TRUE'],  // blank levels: signs off, never auto-assigned
    ['Blake Senior', 'blake@example.com', 'Senior reviewer', '2,3', 'TRUE'],
    ['Casey Senior', 'casey@example.com', 'Senior reviewer', '2,3', 'TRUE'],
    ['Drew Analyst', 'drew@example.com', 'Reviewer', '1,2', 'TRUE'],
    ['Emery Analyst', 'emery@example.com', 'Reviewer', '1', 'TRUE'],
  ];
}

/** PLACEHOLDER durations in business days per level; replaced by observed medians as cases finish. */
function placeholderStages_() {
  return [
    ['clarify', 'Clarify with requester', 3, 3, 3],
    ['signoff', 'Scope and level sign-off', 1, 1, 2],
    ['queue', 'Waiting to start', 1, 2, 2],
    ['valuation', 'Valuation work', 5, 8, 12],
  ];
}

/** Demo rows so the UI has something to show. Safe to delete from the Requests tab. */
function seedDemoRequests() {
  setupTracker();
  demoRequests_().forEach(function (d) { Api.createRequest(d, { actor: 'demo-seed', silentSignoff: false }); });
  Api.applyDemoProgress_();
  refreshComputed();
}

function demoRequests_() {
  var today = Store.today();
  var d = function (n) { return Rules.addBusinessDays(today, n); };
  return [
    { company: 'Harbor Point Logistics', requester_name: 'Jordan Pike', requester_email: 'jordan.pike@example.com', deal_size_usd: 85e6, risk_rating: 6, due_date: d(9), notes: 'Refinance; EV supports the collateral value.' },
    { company: 'Cedar Ridge Foods', requester_name: 'Sam Ortega', requester_email: 'sam.ortega@example.com', deal_size_usd: 32e6, risk_rating: 7, due_date: d(7) },
    { company: 'Ironvale Manufacturing', requester_name: 'Priya Natarajan', requester_email: 'priya.n@example.com', deal_size_usd: 210e6, risk_rating: 8, due_date: d(4) },
    { company: 'Tidewater Packaging', requester_name: 'Lee Chen', requester_email: 'lee.chen@example.com', deal_size_usd: 6e6, risk_rating: 3, due_date: d(12) },
    { company: 'Meridian Retail Group', requester_name: 'Rosa Diaz', requester_email: 'rosa.diaz@example.com', deal_size_usd: 140e6, risk_rating: 9, due_date: d(4) },
    { company: 'Bluepeak Software', requester_name: 'Tom Hale', requester_email: 'tom.hale@example.com', deal_size_usd: 18e6, risk_rating: 5, due_date: d(15) },
    { company: 'Quarry Lane Materials', requester_name: 'Ana Ruiz', requester_email: 'ana.ruiz@example.com', deal_size_usd: 60e6, risk_rating: 4, due_date: d(6) },
    { company: 'Northgate Industrial Supply', requester_name: 'Maya Brooks', requester_email: 'maya.brooks@example.com', due_date: d(11),
      intake_source: 'mailbox', missing_fields: 'deal_size_usd, risk_rating', notes: 'Demo of a request read from the shared mailbox.' },
    { company: 'Silverbrook Retail Partners', requester_name: 'Ben Okafor', requester_email: 'ben.okafor@example.com', deal_size_usd: 44e6, risk_rating: 8, due_date: d(-1) },
  ];
}
