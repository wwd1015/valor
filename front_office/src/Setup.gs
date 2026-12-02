/**
 * One-time setup. Open the Sheet → Extensions → Apps Script → run setupTracker().
 * It creates any missing tab with headers and placeholder data. It never overwrites a tab that has data.
 */

function onOpen() {
  SpreadsheetApp.getUi().createMenu(APP.name)
    .addItem('Set up tabs', 'setupTracker')
    .addItem('Add demo requests', 'seedDemoRequests')
    .addItem('Refresh priority and risk', 'refreshComputed')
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
  var def = ss.getSheetByName('Sheet1');
  if (def && def.getLastRow() === 0 && ss.getSheets().length > 1) ss.deleteSheet(def);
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
    { company: 'Harbor Freight Logistics', requester_name: 'Jordan Pike', requester_email: 'jordan.pike@example.com', deal_size_usd: 85e6, risk_rating: 6, due_date: d(9), notes: 'Refinance; EV supports the collateral value.' },
    { company: 'Northwind Foods', requester_name: 'Sam Ortega', requester_email: 'sam.ortega@example.com', deal_size_usd: 32e6, risk_rating: 7, due_date: d(7) },
    { company: 'Crestline Medical Devices', requester_name: 'Priya Natarajan', requester_email: 'priya.n@example.com', deal_size_usd: 210e6, risk_rating: 8, due_date: d(4) },
    { company: 'Pioneer Packaging', requester_name: 'Lee Chen', requester_email: 'lee.chen@example.com', deal_size_usd: 6e6, risk_rating: 3, due_date: d(12) },
    { company: 'Summit Hospitality Group', requester_name: 'Rosa Diaz', requester_email: 'rosa.diaz@example.com', deal_size_usd: 140e6, risk_rating: 9, due_date: d(4) },
    { company: 'Bluewater Marine', requester_name: 'Tom Hale', requester_email: 'tom.hale@example.com', deal_size_usd: 18e6, risk_rating: 5, due_date: d(15) },
    { company: 'Granite Peak Materials', requester_name: 'Ana Ruiz', requester_email: 'ana.ruiz@example.com', deal_size_usd: 60e6, risk_rating: 4, due_date: d(6) },
    { company: 'Lakeshore Retail Partners', requester_name: 'Ben Okafor', requester_email: 'ben.okafor@example.com', deal_size_usd: 44e6, risk_rating: 8, due_date: d(-1) },
  ];
}
