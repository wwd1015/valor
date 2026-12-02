/**
 * Intake: reads a request email into fields. Pure (no Google services), so it is unit-tested under Node.
 *
 * PLACEHOLDER email format. Until a real sample arrives, a request is assumed to look like:
 *
 *   Subject: Valuation request: Harbor Point Logistics
 *   Company: Harbor Point Logistics
 *   Requested by: Jordan Pike
 *   Deal size: $85M
 *   Risk rating: 6
 *   Requested date: 12/18/2026
 *
 * Each field accepts the label variants below, in any order, case-insensitive. Edit INTAKE_FORMAT to match the
 * team's real template; nothing else needs to change. Deal size and rating usually live in the attachments
 * (phase 3); if the body carries them, they are taken from here.
 */

var INTAKE_FORMAT = {
  subject: /valuation\s+request\s*[:\-–—]\s*(.+)$/i,
  labels: {
    company: ['company', 'borrower', 'obligor', 'client'],
    requester_name: ['requested by', 'requester', 'from'],
    deal_size_usd: ['deal size', 'exposure', 'commitment', 'facility amount', 'loan amount'],
    risk_rating: ['risk rating', 'rr', 'rating'],
    due_date: ['requested date', 'due date', 'deadline', 'needed by', 'date needed'],
  },
  required: ['company'],
  wanted: ['deal_size_usd', 'risk_rating', 'due_date'],
};

var Intake = (function () {
  var MONTHS = { jan: 1, feb: 2, mar: 3, apr: 4, may: 5, jun: 6, jul: 7, aug: 8, sep: 9, sept: 9, oct: 10, nov: 11, dec: 12 };

  function pad(n) { return ('0' + n).slice(-2); }
  function iso(y, m, d) {
    y = +y; m = +m; d = +d;
    if (y < 100) y += 2000;
    if (!(m >= 1 && m <= 12 && d >= 1 && d <= 31)) return '';
    var dt = new Date(Date.UTC(y, m - 1, d));
    if (dt.getUTCMonth() !== m - 1) return '';   // 2/31 and the like
    return y + '-' + pad(m) + '-' + pad(d);
  }

  /** '2026-12-18', '12/18/2026', '12/18/26', 'Dec 18, 2026', '18 December 2026' -> 'YYYY-MM-DD' or ''. US order for slashes. */
  function parseDate(s) {
    s = String(s || '').trim();
    var m;
    if ((m = s.match(/^(\d{4})-(\d{1,2})-(\d{1,2})/))) return iso(m[1], m[2], m[3]);
    if ((m = s.match(/^(\d{1,2})\/(\d{1,2})\/(\d{2,4})/))) return iso(m[3], m[1], m[2]);
    if ((m = s.match(/^([a-z]{3,9})\.?\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(\d{4})/i))) return monthIso(m[1], m[2], m[3]);
    if ((m = s.match(/^(\d{1,2})(?:st|nd|rd|th)?\s+([a-z]{3,9})\.?,?\s+(\d{4})/i))) return monthIso(m[2], m[1], m[3]);
    return '';
  }
  function monthIso(name, d, y) {
    var mo = MONTHS[name.slice(0, 3).toLowerCase()];
    return mo ? iso(y, mo, d) : '';
  }

  /** '$85M', '85 million', '85mm', '85,000,000', '$1.2B', 'USD 40m' -> number of dollars, or ''. */
  function parseAmount(s) {
    s = String(s || '').replace(/usd|\$|,/gi, '').trim();
    var m = s.match(/^(\d+(?:\.\d+)?)\s*(bn|b|billion|mm|m|mn|million|k|thousand)?\b/i);
    if (!m) return '';
    var n = parseFloat(m[1]), u = (m[2] || '').toLowerCase();
    if (u === 'b' || u === 'bn' || u === 'billion') n *= 1e9;
    else if (u === 'm' || u === 'mm' || u === 'mn' || u === 'million') n *= 1e6;
    else if (u === 'k' || u === 'thousand') n *= 1e3;
    return Math.round(n);
  }

  /** 'Name <name@example.com>' -> { name, email } */
  function parseFrom(from) {
    var s = String(from || '').trim(), m = s.match(/^\s*"?([^"<]*?)"?\s*<([^>]+)>/);
    if (m) return { name: m[1].trim(), email: m[2].trim().toLowerCase() };
    return { name: '', email: s.toLowerCase() };
  }

  function labelValue(body, variants) {
    var lines = String(body || '').split(/\r?\n/);
    for (var i = 0; i < lines.length; i++) {
      var line = lines[i].replace(/^[\s>*\-•]+/, '');
      for (var j = 0; j < variants.length; j++) {
        var re = new RegExp('^' + variants[j].replace(/ /g, '\\s+') + '\\s*[:\\-–—]\\s*(.+)$', 'i');
        var m = line.match(re);
        if (m && m[1].trim()) return m[1].trim();
      }
    }
    return '';
  }

  /**
   * msg: { subject, body, from, date ('YYYY-MM-DD'), attachments: [{ name }] }
   * -> { ok, fields, missing: [field], problems: [text] }
   */
  function parse(msg, fmt) {
    fmt = fmt || INTAKE_FORMAT;
    var L = fmt.labels, f = {}, problems = [];
    var sender = parseFrom(msg.from);
    f.company = labelValue(msg.body, L.company);
    if (!f.company) { var sm = String(msg.subject || '').match(fmt.subject); if (sm) f.company = sm[1].trim(); }
    f.requester_name = labelValue(msg.body, L.requester_name) || sender.name;
    f.requester_email = sender.email;
    f.received_date = msg.date || '';

    var size = labelValue(msg.body, L.deal_size_usd);
    f.deal_size_usd = size ? parseAmount(size) : '';
    if (size && f.deal_size_usd === '') problems.push('Could not read deal size "' + size + '"');

    var rr = labelValue(msg.body, L.risk_rating);
    var rrn = rr ? parseFloat(String(rr).replace(/^rr\s*/i, '')) : NaN;
    f.risk_rating = rr && !isNaN(rrn) ? rrn : '';
    if (rr && f.risk_rating === '') problems.push('Could not read risk rating "' + rr + '"');

    var due = labelValue(msg.body, L.due_date);
    f.due_date = due ? parseDate(due) : '';
    if (due && !f.due_date) problems.push('Could not read requested date "' + due + '"');

    var missing = fmt.required.concat(fmt.wanted).filter(function (k) { return f[k] === '' || f[k] === undefined; });
    var ok = fmt.required.every(function (k) { return f[k]; });
    if (!ok) problems.unshift('No company name found in the subject or body');
    f.attachment_count = (msg.attachments || []).length;
    return { ok: ok, fields: f, missing: missing, problems: problems };
  }

  /** Turns a template like '{request_id} {company}' into a Drive-safe name. */
  function folderName(tpl, vars) {
    return Rules.fillTemplate(tpl, vars).replace(/[\\\/:*?"<>|#%]+/g, '-').replace(/\s+/g, ' ').trim().slice(0, 120);
  }

  return { parse: parse, parseDate: parseDate, parseAmount: parseAmount, parseFrom: parseFrom, folderName: folderName };
})();
