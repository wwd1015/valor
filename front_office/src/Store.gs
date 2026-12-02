/**
 * Store: the only file that reads or writes the Sheet. Rows come back as plain objects keyed by header,
 * with dates as 'YYYY-MM-DD' (or ISO timestamps for *_at / timestamp columns).
 */

var Store = (function () {
  function ss() { return SpreadsheetApp.getActive(); }
  function tz() { return ss().getSpreadsheetTimeZone() || Session.getScriptTimeZone(); }
  function today() { return Utilities.formatDate(new Date(), tz(), 'yyyy-MM-dd'); }
  function now() { return Utilities.formatDate(new Date(), tz(), "yyyy-MM-dd'T'HH:mm:ss"); }
  function stamp(d) { return Utilities.formatDate(d, tz(), "yyyy-MM-dd'T'HH:mm:ss"); }

  function sheet(name) {
    var sh = ss().getSheetByName(name);
    if (!sh) throw new Error('Missing tab "' + name + '". Run setupTracker() first.');
    return sh;
  }

  function norm(v, header) {
    if (v instanceof Date) {
      var timeLike = /(_at|timestamp|_since)$/.test(header);
      return Utilities.formatDate(v, tz(), timeLike ? "yyyy-MM-dd'T'HH:mm:ss" : 'yyyy-MM-dd');
    }
    return v;
  }

  function readAll(name) {
    var sh = sheet(name), last = sh.getLastRow(), cols = sh.getLastColumn();
    if (last < 1) return [];
    var vals = sh.getRange(1, 1, last, cols).getValues();
    var head = vals[0];
    return vals.slice(1).map(function (row, i) {
      var o = { _row: i + 2 };
      head.forEach(function (h, j) { if (h) o[h] = norm(row[j], h); });
      return o;
    }).filter(function (o) { return head.some(function (h) { return h && o[h] !== '' && o[h] !== null; }); });
  }

  function headers(name) {
    var sh = sheet(name);
    return sh.getRange(1, 1, 1, sh.getLastColumn()).getValues()[0];
  }

  function append(name, obj) {
    var head = headers(name);
    sheet(name).appendRow(head.map(function (h) { return obj[h] === undefined ? '' : obj[h]; }));
  }

  /** Write the given fields of one row (found by its _row). */
  function update(name, rowNum, fields) {
    var head = headers(name), sh = sheet(name);
    var cur = sh.getRange(rowNum, 1, 1, head.length).getValues()[0];
    head.forEach(function (h, j) { if (fields.hasOwnProperty(h)) cur[j] = fields[h]; });
    sh.getRange(rowNum, 1, 1, head.length).setValues([cur]);
  }

  /** Write one column for many rows at once: values[rowNum] = value. */
  function writeColumn(name, header, valuesByRow) {
    var head = headers(name), j = head.indexOf(header);
    if (j < 0) return;
    var sh = sheet(name), last = sh.getLastRow();
    if (last < 2) return;
    var col = sh.getRange(2, j + 1, last - 1, 1).getValues();
    for (var r = 2; r <= last; r++) if (valuesByRow.hasOwnProperty(r)) col[r - 2][0] = valuesByRow[r];
    sh.getRange(2, j + 1, last - 1, 1).setValues(col);
  }

  function settings() {
    var out = {};
    Object.keys(DEFAULT_SETTINGS).forEach(function (k) { out[k] = DEFAULT_SETTINGS[k]; });
    readAll(SHEETS.settings).forEach(function (r) { if (r.key) out[r.key] = String(r.value); });
    return out;
  }

  function audit(requestId, actor, event, field, from, to, reason) {
    append(SHEETS.audit, { timestamp: now(), request_id: requestId, actor: actor, event: event, field: field || '',
      from_value: from === undefined ? '' : from, to_value: to === undefined ? '' : to, reason: reason || '' });
  }

  function withLock(fn) {
    var lock = LockService.getScriptLock();
    lock.waitLock(15000);
    try { return fn(); } finally { lock.releaseLock(); }
  }

  function currentUser() {
    try { return Session.getActiveUser().getEmail() || ''; } catch (e) { return ''; }
  }

  function sheetUrl() { return ss().getUrl(); }

  return { today: today, now: now, stamp: stamp, readAll: readAll, append: append, update: update, writeColumn: writeColumn,
    settings: settings, audit: audit, withLock: withLock, currentUser: currentUser, sheetUrl: sheetUrl };
})();
