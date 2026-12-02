/**
 * Pure rules: no Google services in this file, so it can be unit-tested outside Apps Script.
 * Dates are 'YYYY-MM-DD' strings throughout.
 */

var Rules = (function () {
  // ── dates (business days, Mon–Fri; holidays not modelled yet) ──
  function parseDay(s) {
    var p = String(s).slice(0, 10).split('-');
    return new Date(Date.UTC(+p[0], +p[1] - 1, +p[2]));
  }
  function fmtDay(d) { return d.toISOString().slice(0, 10); }
  function isWeekend(d) { var w = d.getUTCDay(); return w === 0 || w === 6; }

  function addBusinessDays(day, n) {
    var d = parseDay(day);
    var step = n < 0 ? -1 : 1, left = Math.abs(Math.round(n));
    while (isWeekend(d)) d.setUTCDate(d.getUTCDate() + step);
    while (left > 0) {
      d.setUTCDate(d.getUTCDate() + step);
      if (!isWeekend(d)) left--;
    }
    return fmtDay(d);
  }

  /** Business days from a to b (negative if b is before a). */
  function businessDaysBetween(a, b) {
    var da = parseDay(a), db = parseDay(b), sign = 1;
    if (db < da) { var t = da; da = db; db = t; sign = -1; }
    var n = 0, d = new Date(da.getTime());
    while (d < db) { d.setUTCDate(d.getUTCDate() + 1); if (!isWeekend(d)) n++; }
    return sign * n;
  }

  // ── scope and level from the grid ──
  /**
   * Find the mapping row whose size band and rating band contain the request.
   * Bands are [min, max): min inclusive, max exclusive; a blank max means no ceiling.
   * Uses the latest version effective on or before `asOf`.
   */
  function classify(dealSize, rating, mapping, asOf) {
    if (dealSize === '' || dealSize === null || dealSize === undefined || isNaN(+dealSize)) return { ok: false, reason: 'Deal size missing' };
    if (rating === '' || rating === null || rating === undefined || isNaN(+rating)) return { ok: false, reason: 'Risk rating missing' };
    var size = +dealSize, rr = +rating;
    var live = currentRules(mapping, asOf);
    for (var i = 0; i < live.length; i++) {
      var r = live[i];
      if (inBand(size, r.size_min_usd, r.size_max_usd) && inBand(rr, r.rating_min, r.rating_max)) {
        var scope = truthy(r.in_scope);
        return { ok: true, in_scope: scope, level: scope ? +r.level : '', rule_id: r.rule_id, rule_version: r.version,
          size_band: r.size_band, rating_band: r.rating_band };
      }
    }
    return { ok: false, reason: 'No mapping rule covers this deal size and rating' };
  }

  function inBand(x, lo, hi) {
    var okLo = lo === '' || lo === null || x >= +lo;
    var okHi = hi === '' || hi === null || x < +hi;
    return okLo && okHi;
  }

  function truthy(v) { return v === true || /^(true|yes|y|1)$/i.test(String(v).trim()); }

  /** Rules in force: for each rule_id, the highest version effective on or before asOf. */
  function currentRules(mapping, asOf) {
    var best = {};
    mapping.forEach(function (r) {
      if (asOf && r.effective_date && String(r.effective_date).slice(0, 10) > asOf) return;
      var cur = best[r.rule_id];
      if (!cur || +r.version > +cur.version) best[r.rule_id] = r;
    });
    return Object.keys(best).map(function (k) { return best[k]; });
  }

  // ── assignment: eligible pool for the level, lightest open load, then fewest recent picks ──
  function eligibleReviewers(level, reviewers) {
    return reviewers.filter(function (r) {
      if (!truthy(r.active)) return false;
      var lv = String(r.levels).split(/[,;\s]+/).filter(Boolean).map(Number);
      return lv.indexOf(+level) >= 0;
    });
  }

  function pickReviewer(level, reviewers, requests) {
    var pool = eligibleReviewers(level, reviewers);
    if (!pool.length) return null;
    var load = {}, last = {};
    requests.forEach(function (q) {
      if (!q.owner_email) return;
      if (isOpen(q.status) && q.status !== 'pending_signoff') load[q.owner_email] = (load[q.owner_email] || 0) + 1;
      var t = String(q.signed_off_at || '');
      if (!last[q.owner_email] || t > last[q.owner_email]) last[q.owner_email] = t;
    });
    pool.sort(function (a, b) {
      var la = load[a.email] || 0, lb = load[b.email] || 0;
      if (la !== lb) return la - lb;
      var ta = last[a.email] || '', tb = last[b.email] || '';
      if (ta !== tb) return ta < tb ? -1 : 1;
      return a.name < b.name ? -1 : 1;
    });
    return pool[0];
  }

  // ── status helpers ──
  function statusOf(key) {
    for (var i = 0; i < STATUSES.length; i++) if (STATUSES[i].key === key) return STATUSES[i];
    return null;
  }
  function isOpen(key) { var s = statusOf(key); return !!(s && s.open); }
  function nextStatus(from, action) {
    var t = TRANSITIONS[from];
    return t && t[action] ? t[action] : null;
  }

  // ── timing ──
  /** Stage durations by level: { signoff: {1: d, 2: d, 3: d}, ... } from Stages rows. */
  function stageTable(stageRows) {
    var t = {};
    stageRows.forEach(function (r) {
      t[r.stage] = { 1: +r.level_1_days || 0, 2: +r.level_2_days || 0, 3: +r.level_3_days || 0 };
    });
    return t;
  }

  /** Business days still expected: what is left of the current stage, plus every later stage. */
  function remainingDays(q, table, today) {
    var st = statusOf(q.status);
    if (!st || !st.open) return 0;
    var lvl = +q.level || +q.proposed_level || 2; // unknown level: assume the middle one
    var cur = st.stage, total = 0;
    var spent = q.status_since ? Math.max(0, businessDaysBetween(String(q.status_since).slice(0, 10), today)) : 0;
    if (cur && table[cur]) total += Math.max(0, (table[cur][lvl] || 0) - spent);
    var idx = STAGE_ORDER.indexOf(cur);
    for (var i = idx + 1; i < STAGE_ORDER.length; i++) {
      var s = STAGE_ORDER[i];
      if (s === 'clarify') continue;
      if (table[s]) total += table[s][lvl] || 0;
    }
    return total;
  }

  /** Risk flag: late | at_risk | watch | on_track | done | no_date. */
  function assessRisk(q, table, today, watchDays) {
    if (!isOpen(q.status)) return { flag: 'done', projected: '', slack: '' };
    var projected = addBusinessDays(today, remainingDays(q, table, today));
    if (!q.due_date) return { flag: 'no_date', projected: projected, slack: '' };
    var due = String(q.due_date).slice(0, 10);
    if (due < today) return { flag: 'late', projected: projected, slack: businessDaysBetween(today, due) };
    var slack = businessDaysBetween(projected, due);
    var flag = slack < 0 ? 'at_risk' : (slack <= (+watchDays || 0) ? 'watch' : 'on_track');
    return { flag: flag, projected: projected, slack: slack };
  }

  /** Priority rank: open requests by due date, nearest first; no due date goes last. 1 = most urgent. */
  function priorityRanks(requests) {
    var open = requests.filter(function (q) { return isOpen(q.status); });
    open.sort(function (a, b) {
      var da = a.due_date ? String(a.due_date).slice(0, 10) : '9999-12-31';
      var db = b.due_date ? String(b.due_date).slice(0, 10) : '9999-12-31';
      if (da !== db) return da < db ? -1 : 1;
      return String(a.received_date) < String(b.received_date) ? -1 : 1;
    });
    var ranks = {};
    open.forEach(function (q, i) { ranks[q.request_id] = i + 1; });
    return ranks;
  }

  // ── observed stage durations from the audit log ──
  /**
   * Median business days per stage and level, from status_change events.
   * Returns { table, counts } where counts[stage][level] is the sample size.
   */
  function observedDurations(auditRows, levelOf) {
    var byReq = {};
    auditRows.forEach(function (e) {
      if (e.event !== 'status_change') return;
      (byReq[e.request_id] = byReq[e.request_id] || []).push(e);
    });
    var samples = {};
    Object.keys(byReq).forEach(function (id) {
      var ev = byReq[id].sort(function (a, b) { return String(a.timestamp) < String(b.timestamp) ? -1 : 1; });
      var lvl = levelOf[id];
      if (!lvl) return;
      for (var i = 0; i < ev.length - 1; i++) {
        var st = statusOf(ev[i].to_value);
        if (!st || !st.stage) continue;
        var d = businessDaysBetween(String(ev[i].timestamp).slice(0, 10), String(ev[i + 1].timestamp).slice(0, 10));
        samples[st.stage] = samples[st.stage] || {};
        (samples[st.stage][lvl] = samples[st.stage][lvl] || []).push(Math.max(0, d));
      }
    });
    var table = {}, counts = {};
    Object.keys(samples).forEach(function (s) {
      table[s] = {}; counts[s] = {};
      Object.keys(samples[s]).forEach(function (l) {
        table[s][l] = median(samples[s][l]);
        counts[s][l] = samples[s][l].length;
      });
    });
    return { table: table, counts: counts };
  }

  function median(xs) {
    var a = xs.slice().sort(function (x, y) { return x - y; }), m = Math.floor(a.length / 2);
    return a.length % 2 ? a[m] : (a[m - 1] + a[m]) / 2;
  }

  /** Placeholder durations, replaced cell by cell where the observed sample is big enough. */
  function blendDurations(placeholder, observed, minSample) {
    var out = {}, source = {};
    Object.keys(placeholder).forEach(function (s) {
      out[s] = {}; source[s] = {};
      [1, 2, 3].forEach(function (l) {
        var n = observed.counts[s] && observed.counts[s][l] || 0;
        var use = n >= minSample;
        out[s][l] = use ? observed.table[s][l] : placeholder[s][l];
        source[s][l] = use ? 'observed (n=' + n + ')' : 'placeholder';
      });
    });
    return { table: out, source: source };
  }

  function fillTemplate(tpl, vars) {
    return String(tpl).replace(/\{(\w+)\}/g, function (_, k) { return vars[k] === undefined || vars[k] === '' ? '—' : vars[k]; });
  }

  return {
    addBusinessDays: addBusinessDays, businessDaysBetween: businessDaysBetween,
    classify: classify, currentRules: currentRules, truthy: truthy,
    eligibleReviewers: eligibleReviewers, pickReviewer: pickReviewer,
    statusOf: statusOf, isOpen: isOpen, nextStatus: nextStatus,
    stageTable: stageTable, remainingDays: remainingDays, assessRisk: assessRisk, priorityRanks: priorityRanks,
    observedDurations: observedDurations, blendDurations: blendDurations, median: median, fillTemplate: fillTemplate,
  };
})();
