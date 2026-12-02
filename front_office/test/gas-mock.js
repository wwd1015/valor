// In-memory stand-ins for the Apps Script services the Front Office uses, so the real .gs files run under Node.
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const { makeGmail, makeDrive } = require('./workspace-mock');

function makeSheet(name) {
  const data = []; // array of rows (arrays)
  const width = () => data.reduce((m, r) => Math.max(m, r.length), 0);
  const sheet = {
    _data: data,
    getName: () => name,
    getLastRow: () => data.length,
    getLastColumn: () => width(),
    appendRow: (row) => { data.push(row.slice()); },
    setFrozenRows: () => sheet,
    getRange: (r, c, nr = 1, nc = 1) => ({
      getValues: () => {
        const out = [];
        for (let i = 0; i < nr; i++) {
          const row = [];
          for (let j = 0; j < nc; j++) { const v = (data[r - 1 + i] || [])[c - 1 + j]; row.push(v === undefined ? '' : v); }
          out.push(row);
        }
        return out;
      },
      setValues: (vals) => {
        vals.forEach((row, i) => {
          while (data.length < r + i) data.push([]);
          row.forEach((v, j) => { data[r - 1 + i][c - 1 + j] = v; });
        });
        return { setFontWeight: () => {} };
      },
      setFontWeight: () => {},
    }),
  };
  return sheet;
}

function makeSpreadsheet() {
  const sheets = {};
  return {
    _sheets: sheets,
    getSheetByName: (n) => sheets[n] || null,
    insertSheet: (n) => (sheets[n] = makeSheet(n)),
    getSheets: () => Object.values(sheets),
    deleteSheet: (s) => { delete sheets[s.getName()]; },
    getSpreadsheetTimeZone: () => 'America/New_York',
    getUrl: () => 'https://docs.google.com/spreadsheets/d/MOCK/edit',
  };
}

function formatDate(d, tz, fmt) {
  const p = Object.fromEntries(new Intl.DateTimeFormat('en-CA', { timeZone: tz, year: 'numeric', month: '2-digit', day: '2-digit',
    hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23' }).formatToParts(d).map((x) => [x.type, x.value]));
  return fmt.replace("'T'", 'T').replace('yyyy', p.year).replace('MM', p.month).replace('dd', p.day)
    .replace('HH', p.hour).replace('mm', p.minute).replace('ss', p.second);
}

function load({ user = 'lead@example.com', now } = {}) {
  const ss = makeSpreadsheet();
  const drafts = [];
  let clock = now ? new Date(now) : new Date();
  const RealDate = Date;
  class MockDate extends RealDate {
    constructor(...a) { if (a.length === 0) super(clock.getTime()); else super(...a); }
    static now() { return clock.getTime(); }
  }
  const ctx = {
    console, JSON, Math, Number, String, Object, Array, RegExp, Error, isNaN, parseInt, parseFloat,
    Date: MockDate, Intl,
    SpreadsheetApp: { getActive: () => ss, getUi: () => ({ createMenu: () => ({ addItem() { return this; }, addToUi() {} }) }) },
    Session: { getActiveUser: () => ({ getEmail: () => ctx.__user }), getScriptTimeZone: () => 'America/New_York' },
    Utilities: { formatDate },
    LockService: { getScriptLock: () => ({ waitLock() {}, releaseLock() {} }) },
    GmailApp: makeGmail(drafts),
    DriveApp: makeDrive(),
    ScriptApp: { getProjectTriggers: () => [], newTrigger: () => ({ timeBased() { return this; }, everyDays() { return this; }, everyMinutes() { return this; }, atHour() { return this; }, create() {} }), deleteTrigger() {} },
    __user: user,
  };
  vm.createContext(ctx);
  const dir = path.join(__dirname, '..', 'src');
  for (const f of ['Config.gs', 'Rules.gs', 'Store.gs', 'Api.gs', 'Intake.gs', 'Mailbox.gs', 'Setup.gs', 'WebApp.gs']) {
    vm.runInContext(fs.readFileSync(path.join(dir, f), 'utf8'), ctx, { filename: f });
  }
  ctx.__ss = ss;
  ctx.__drafts = drafts;
  ctx.__gmail = ctx.GmailApp;
  ctx.__drive = ctx.DriveApp;
  ctx.__setNow = (d) => { clock = new RealDate(d); };
  return ctx;
}

module.exports = { load };
