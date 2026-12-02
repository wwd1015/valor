/**
 * Api: workflow actions and read models. Client calls go through the api_* wrappers at the bottom,
 * which return JSON strings (google.script.run cannot return Date objects).
 */

var Api = (function () {
  // ── who is acting ──
  function context(viewAs) {
    var s = Store.settings();
    var reviewers = Store.readAll(SHEETS.reviewers);
    var demo = Rules.truthy(s.demo_mode);
    var email = (demo && viewAs) ? viewAs : Store.currentUser();
    var leadEmail = s.team_lead_email || (reviewers.filter(function (r) { return /lead/i.test(r.role); })[0] || {}).email || '';
    var isLead = !s.team_lead_email && !leadEmail ? true : email === leadEmail;
    var me = reviewers.filter(function (r) { return r.email === email; })[0];
    return { email: email || 'unknown', name: me ? me.name : (email || 'Unknown user'), isLead: isLead, leadEmail: leadEmail,
      demo: demo, settings: s, reviewers: reviewers };
  }

  function requireLead(ctx) { if (!ctx.isLead) throw new Error('Only the team lead can do this.'); }

  function findRequest(id) {
    var q = Store.readAll(SHEETS.requests).filter(function (r) { return r.request_id === id; })[0];
    if (!q) throw new Error('No request ' + id);
    return q;
  }

  function nextId(all) {
    var yr = Store.today().slice(0, 4), max = 0, re = new RegExp('^' + APP.idPrefix + '-' + yr + '-(\\d+)$');
    all.forEach(function (q) { var m = String(q.request_id).match(re); if (m) max = Math.max(max, +m[1]); });
    return APP.idPrefix + '-' + yr + '-' + ('000' + (max + 1)).slice(-4);
  }

  function setStatus(q, to, actor, reason, extra) {
    var fields = extra || {};
    fields.status = to;
    fields.status_since = Store.now();
    fields.updated_at = Store.now();
    Store.update(SHEETS.requests, q._row, fields);
    Store.audit(q.request_id, actor, 'status_change', 'status', q.status, to, reason || '');
  }

  // ── create ──
  function createRequest(d, opts) {
    opts = opts || {};
    return Store.withLock(function () {
      var all = Store.readAll(SHEETS.requests);
      var id = nextId(all);
      var c = Rules.classify(d.deal_size_usd, d.risk_rating, Store.readAll(SHEETS.mapping), Store.today());
      var row = {
        request_id: id, received_date: d.received_date || Store.today(), company: d.company || '',
        requester_name: d.requester_name || '', requester_email: d.requester_email || '',
        deal_size_usd: d.deal_size_usd === '' || d.deal_size_usd === undefined ? '' : +d.deal_size_usd,
        risk_rating: d.risk_rating === '' || d.risk_rating === undefined ? '' : +d.risk_rating,
        due_date: d.due_date || '', thread_link: d.thread_link || '', drive_folder: d.drive_folder || '', notes: d.notes || '',
        thread_id: d.thread_id || '', intake_source: d.intake_source || 'manual', missing_fields: d.missing_fields || '',
        proposed_in_scope: c.ok ? String(c.in_scope).toUpperCase() : '', proposed_level: c.ok ? c.level : '',
        rule_id: c.ok ? c.rule_id : '', rule_version: c.ok ? c.rule_version : '',
        status: 'pending_signoff', status_since: Store.now(), created_by: opts.actor, updated_at: Store.now(),
      };
      Store.append(SHEETS.requests, row);
      Store.audit(id, opts.actor, 'created', '', '', '', opts.reason || 'Entered by hand');
      Store.audit(id, 'rules', 'classified', 'scope/level', '',
        c.ok ? (c.in_scope ? 'In scope · level ' + c.level : 'Out of scope') : 'Needs manual review',
        c.ok ? 'Rule ' + c.rule_id + ' v' + c.rule_version + ' (' + c.size_band + ' × ' + c.rating_band + ')' : c.reason);
      Store.audit(id, opts.actor, 'status_change', 'status', '', 'pending_signoff', '');
      return id;
    });
  }

  // ── actions on one request ──
  /**
   * approve: sign off scope and level (confirm as proposed, or override with a reason) and assign.
   *   payload: { in_scope, level, deal_size_usd, risk_rating, owner_email, reason }
   * ask: draft a clarification email (never sent) and wait for the requester.  payload: { reason }
   * reply: the requester answered.  payload: { note }
   * reject: confirmed out of scope.  payload: { reason }
   * start / deliver / close: work progress by the owner or the lead.
   */
  function act(id, action, payload, viewAs) {
    payload = payload || {};
    var ctx = context(viewAs);
    return Store.withLock(function () {
      var q = findRequest(id);
      var to = Rules.nextStatus(q.status, action);
      if (!to) throw new Error('Cannot ' + action + ' a request that is ' + (Rules.statusOf(q.status) || {}).label + '.');
      var out = { request_id: id, status: to };

      if (action === 'approve') {
        requireLead(ctx);
        var proposedScope = Rules.truthy(q.proposed_in_scope);
        var newSize = payload.deal_size_usd !== undefined && payload.deal_size_usd !== '' ? +payload.deal_size_usd : q.deal_size_usd;
        var newRR = payload.risk_rating !== undefined && payload.risk_rating !== '' ? +payload.risk_rating : q.risk_rating;
        // filling a blank (data the email did not carry) is entering it; changing a value on file is an override
        var sizeEntered = q.deal_size_usd === '' && newSize !== '', rrEntered = q.risk_rating === '' && newRR !== '';
        var sizeChanged = q.deal_size_usd !== '' && newSize !== q.deal_size_usd, rrChanged = q.risk_rating !== '' && newRR !== q.risk_rating;
        var dataChanged = sizeEntered || rrEntered || sizeChanged || rrChanged;
        var baseline = { in_scope: proposedScope, level: +q.proposed_level || 0 };
        if (dataChanged) {
          var c = Rules.classify(newSize, newRR, Store.readAll(SHEETS.mapping), Store.today());
          if (c.ok) {
            Store.audit(id, 'rules', 'classified', 'scope/level', '', c.in_scope ? 'In scope · level ' + c.level : 'Out of scope',
              'Rule ' + c.rule_id + ' v' + c.rule_version + ' on the updated data');
            // with the data only now complete, the grid's new call is the baseline, not the earlier blank one
            if (q.proposed_in_scope === '' || !(sizeChanged || rrChanged)) baseline = { in_scope: c.in_scope, level: +c.level || 0 };
            if (q.proposed_in_scope !== '' && (sizeChanged || rrChanged)) baseline = { in_scope: proposedScope, level: +q.proposed_level || 0, regrid: { in_scope: c.in_scope, level: +c.level || 0 } };
          }
        }
        var gridNow = baseline.regrid || baseline;
        var scope = payload.in_scope === undefined ? gridNow.in_scope : Rules.truthy(payload.in_scope);
        var level = payload.level ? +payload.level : gridNow.level;
        if (!scope) throw new Error('An out-of-scope request cannot be approved. Reject it or ask the requester.');
        if (!level) throw new Error('Choose a level before approving.');
        var overridden = sizeChanged || rrChanged || scope !== baseline.in_scope || level !== baseline.level;
        if (overridden && !payload.reason) throw new Error('Give a reason for the change.');
        var owner = payload.owner_email || (Rules.pickReviewer(level, ctx.reviewers, Store.readAll(SHEETS.requests)) || {}).email || '';
        if (!owner) throw new Error('No active reviewer covers level ' + level + '. Check the Reviewers tab.');
        if (sizeEntered) Store.audit(id, ctx.email, 'data_entered', 'deal_size_usd', '', newSize, 'Not in the request email');
        if (rrEntered) Store.audit(id, ctx.email, 'data_entered', 'risk_rating', '', newRR, 'Not in the request email');
        if (sizeChanged) Store.audit(id, ctx.email, 'override', 'deal_size_usd', q.deal_size_usd, newSize, payload.reason);
        if (rrChanged) Store.audit(id, ctx.email, 'override', 'risk_rating', q.risk_rating, newRR, payload.reason);
        if (scope !== baseline.in_scope) Store.audit(id, ctx.email, 'override', 'in_scope', String(baseline.in_scope).toUpperCase(), 'TRUE', payload.reason);
        if (level !== baseline.level) Store.audit(id, ctx.email, 'override', 'level', baseline.level || '', level, payload.reason);
        var stillMissing = String(q.missing_fields || '').split(/,\s*/).filter(function (k) {
          return k && !((k === 'deal_size_usd' && newSize !== '') || (k === 'risk_rating' && newRR !== ''));
        }).join(', ');
        Store.audit(id, ctx.email, overridden ? 'signed_off_override' : 'signed_off', 'scope/level', '', 'In scope · level ' + level,
          payload.reason || (q.status === 'reply_received' ? 'Original decision confirmed after reply' : 'Confirmed as proposed'));
        Store.audit(id, ctx.email, 'assigned', 'owner_email', q.owner_email, owner, payload.owner_email ? 'Chosen by lead' : 'Auto: lightest load in level ' + level + ' pool');
        setStatus(q, to, ctx.email, '', { deal_size_usd: newSize, risk_rating: newRR, in_scope: 'TRUE', level: level,
          signed_off_by: ctx.email, signed_off_at: Store.now(), decision_reason: payload.reason || '', owner_email: owner,
          missing_fields: stillMissing });
        out.owner_email = owner;
      } else if (action === 'ask') {
        requireLead(ctx);
        out.draft = draftClarification(q, payload.reason || '', ctx.settings);
        Store.audit(id, ctx.email, 'draft_created', 'email', '', q.requester_email, payload.reason || '');
        setStatus(q, to, ctx.email, payload.reason || '');
      } else if (action === 'reply') {
        requireLead(ctx);
        setStatus(q, to, ctx.email, payload.note || 'Requester replied');
      } else if (action === 'reject') {
        requireLead(ctx);
        if (!payload.reason) throw new Error('Give a reason for rejecting.');
        setStatus(q, to, ctx.email, payload.reason, { in_scope: 'FALSE', signed_off_by: ctx.email, signed_off_at: Store.now(), decision_reason: payload.reason });
      } else {
        if (!ctx.isLead && ctx.email !== q.owner_email) throw new Error('Only the owner or the team lead can update this request.');
        setStatus(q, to, ctx.email, payload.note || '');
      }
      refreshComputed();
      return out;
    });
  }

  /** The mailbox saw the requester reply: Awaiting requester -> Reply received. Only this one move is automatic. */
  function systemReply(id, note) {
    return Store.withLock(function () {
      var q = findRequest(id);
      if (Rules.nextStatus(q.status, 'reply') !== 'reply_received') return null;
      setStatus(q, 'reply_received', 'mailbox', note || 'Requester replied');
      refreshComputed();
      return { request_id: id, status: 'reply_received' };
    });
  }

  /** Lead edits: due date, owner, notes. Every change is logged with its reason. */
  function updateFields(id, fields, reason, viewAs) {
    var ctx = context(viewAs);
    requireLead(ctx);
    return Store.withLock(function () {
      var q = findRequest(id), changed = {};
      ['due_date', 'owner_email', 'notes', 'valor_case_id'].forEach(function (k) {
        if (fields[k] === undefined || String(fields[k]) === String(q[k])) return;
        if (k !== 'notes' && k !== 'valor_case_id' && !reason) throw new Error('Give a reason for the change.');
        changed[k] = fields[k];
        Store.audit(id, ctx.email, 'edit', k, q[k], fields[k], reason || '');
      });
      if (Object.keys(changed).length) {
        changed.updated_at = Store.now();
        Store.update(SHEETS.requests, q._row, changed);
        refreshComputed();
      }
      return { request_id: id, changed: Object.keys(changed) };
    });
  }

  function draftClarification(q, reason, s) {
    var vars = { request_id: q.request_id, requester_name: q.requester_name || 'there', company: q.company,
      deal_size: q.deal_size_usd === '' ? '' : '$' + Number(q.deal_size_usd).toLocaleString('en-US'),
      risk_rating: q.risk_rating, due_date: q.due_date, reason: reason };
    var subject = Rules.fillTemplate(s.clarification_subject, vars);
    var body = Rules.fillTemplate(s.clarification_body, vars);
    if (!q.requester_email) return { created: false, subject: subject, body: body, note: 'No requester email on file; copy the text instead.' };
    var draft = GmailApp.createDraft(q.requester_email, subject, body);
    return { created: true, id: draft.getId(), subject: subject, body: body, url: 'https://mail.google.com/mail/#drafts' };
  }

  // ── read models ──
  function durations() {
    var s = Store.settings();
    var placeholder = Rules.stageTable(Store.readAll(SHEETS.stages));
    var levelOf = {};
    Store.readAll(SHEETS.requests).forEach(function (q) { levelOf[q.request_id] = +q.level || +q.proposed_level || 0; });
    var obs = Rules.observedDurations(Store.readAll(SHEETS.audit), levelOf);
    return Rules.blendDurations(placeholder, obs, +s.observed_min_sample || 8);
  }

  function enrich(all, dur, today, watch) {
    var ranks = Rules.priorityRanks(all);
    return all.map(function (q) {
      var risk = Rules.assessRisk(q, dur.table, today, watch);
      var st = Rules.statusOf(q.status) || { label: q.status };
      var o = {};
      Object.keys(q).forEach(function (k) { o[k] = q[k]; });
      o.status_label = st.label;
      o.open = !!st.open;
      o.priority = ranks[q.request_id] || '';
      o.risk_flag = risk.flag;
      o.projected_finish = risk.projected;
      o.slack_days = risk.slack;
      o.days_in_status = q.status_since ? Math.max(0, Rules.businessDaysBetween(String(q.status_since).slice(0, 10), today)) : '';
      o.days_to_due = q.due_date ? Rules.businessDaysBetween(today, String(q.due_date).slice(0, 10)) : '';
      return o;
    });
  }

  function board(viewAs) {
    var ctx = context(viewAs), today = Store.today(), dur = durations();
    var reqs = enrich(Store.readAll(SHEETS.requests), dur, today, +ctx.settings.watch_days);
    var open = reqs.filter(function (q) { return q.open; });
    var weekEnd = Rules.addBusinessDays(today, 5);
    var kpis = {
      open: open.length,
      needs_signoff: open.filter(function (q) { return q.status === 'pending_signoff' || q.status === 'reply_received'; }).length,
      awaiting: open.filter(function (q) { return q.status === 'awaiting_requester'; }).length,
      at_risk: open.filter(function (q) { return q.risk_flag === 'at_risk'; }).length,
      late: open.filter(function (q) { return q.risk_flag === 'late'; }).length,
      due_week: open.filter(function (q) { return q.due_date && q.due_date >= today && q.due_date <= weekEnd; }).length,
      delivered_30d: reqs.filter(function (q) { return q.status === 'delivered' || q.status === 'closed'; }).length,
    };
    var load = {};
    open.forEach(function (q) { if (q.owner_email && q.status !== 'pending_signoff') load[q.owner_email] = (load[q.owner_email] || 0) + 1; });
    var team = ctx.reviewers.map(function (r) {
      var mine = open.filter(function (q) { return q.owner_email === r.email && q.status !== 'pending_signoff'; });
      return { name: r.name, email: r.email, role: r.role, levels: String(r.levels), active: Rules.truthy(r.active), open: mine.length,
        at_risk: mine.filter(function (q) { return q.risk_flag === 'at_risk' || q.risk_flag === 'late'; }).length };
    });
    return { today: today, requests: reqs, kpis: kpis, team: team, durations: dur,
      stages: Store.readAll(SHEETS.stages), mapping: Rules.currentRules(Store.readAll(SHEETS.mapping), today) };
  }

  function requestDetail(id) {
    var q = findRequest(id);
    var events = Store.readAll(SHEETS.audit).filter(function (e) { return e.request_id === id; });
    events.forEach(function (e, i) { e._i = i; });
    events.sort(function (a, b) { return a.timestamp === b.timestamp ? b._i - a._i : (String(a.timestamp) < String(b.timestamp) ? 1 : -1); });
    return { events: events };
  }

  function preview(d, viewAs) {
    var ctx = context(viewAs);
    var c = Rules.classify(d.deal_size_usd, d.risk_rating, Store.readAll(SHEETS.mapping), Store.today());
    if (c.ok && c.in_scope) {
      var r = Rules.pickReviewer(c.level, ctx.reviewers, Store.readAll(SHEETS.requests));
      c.suggested_owner = r ? r.name : '';
    }
    return c;
  }

  function bootstrap(viewAs) {
    var ctx = context(viewAs);
    return { app: APP, user: { email: ctx.email, name: ctx.name, isLead: ctx.isLead }, demo: ctx.demo, leadEmail: ctx.leadEmail,
      reviewers: ctx.reviewers.map(function (r) { return { name: r.name, email: r.email, role: r.role, levels: String(r.levels), active: Rules.truthy(r.active) }; }),
      statuses: STATUSES, sheetUrl: Store.sheetUrl(), today: Store.today() };
  }

  /** Demo only: move the seeded requests to a spread of states so every view has something in it. */
  function applyDemoProgress_() {
    var lead = context('').leadEmail || 'lead@example.com';
    var byCo = {};
    Store.readAll(SHEETS.requests).forEach(function (q) { byCo[q.company] = q.request_id; });
    var go = function (co, steps) { steps.forEach(function (s) { act(byCo[co], s[0], s[1] || {}, lead); }); };
    go('Harbor Point Logistics', [['approve'], ['start']]);
    go('Cedar Ridge Foods', [['approve']]);
    go('Ironvale Manufacturing', [['approve'], ['start']]);
    go('Tidewater Packaging', [['ask', { reason: 'Deal size and rating fall outside the review grid. Please confirm the exposure.' }]]);
    go('Bluepeak Software', [['ask', { reason: 'Rating in the attachment differs from the email.' }], ['reply', { note: 'Requester says the rating moved to 7 at the last review.' }]]);
    go('Quarry Lane Materials', [['approve'], ['start'], ['deliver']]);
    go('Silverbrook Retail Partners', [['approve'], ['start']]);
    // backdate how long some have sat in their current status, so the risk flags have something to show
    var back = { 'Ironvale Manufacturing': 6, 'Harbor Point Logistics': 3, 'Silverbrook Retail Partners': 7 };
    Store.readAll(SHEETS.requests).forEach(function (q) {
      if (back[q.company]) Store.update(SHEETS.requests, q._row, { status_since: shiftBack_(back[q.company]) });
    });
  }

  function shiftBack_(n) {
    var d = new Date(Store.today() + 'T00:00:00Z'), left = n;
    while (left > 0) { d.setUTCDate(d.getUTCDate() - 1); var w = d.getUTCDay(); if (w !== 0 && w !== 6) left--; }
    return d.toISOString().slice(0, 10) + 'T09:00:00';
  }

  return { createRequest: createRequest, act: act, systemReply: systemReply, updateFields: updateFields, board: board, requestDetail: requestDetail,
    preview: preview, bootstrap: bootstrap, applyDemoProgress_: applyDemoProgress_, durations: durations, enrich: enrich };
})();

/** Write priority, risk flag and projected finish back to the sheet, so people reading the tab see them too. */
function refreshComputed() {
  var s = Store.settings();
  var all = Store.readAll(SHEETS.requests);
  if (!all.length) return;
  var rows = Api.enrich(all, Api.durations(), Store.today(), +s.watch_days);
  var pr = {}, rf = {}, pf = {};
  rows.forEach(function (q) { pr[q._row] = q.priority; rf[q._row] = q.risk_flag; pf[q._row] = q.projected_finish; });
  Store.writeColumn(SHEETS.requests, 'priority', pr);
  Store.writeColumn(SHEETS.requests, 'risk_flag', rf);
  Store.writeColumn(SHEETS.requests, 'projected_finish', pf);
}

/** Run once to refresh priority and risk every weekday morning. */
function installTriggers() {
  ScriptApp.getProjectTriggers().forEach(function (t) { if (t.getHandlerFunction() === 'refreshComputed') ScriptApp.deleteTrigger(t); });
  ScriptApp.newTrigger('refreshComputed').timeBased().everyDays(1).atHour(6).create();
}

// ── client entry points (google.script.run) ──
function wrap_(fn) {
  try { return JSON.stringify({ ok: true, data: fn() }); }
  catch (e) { return JSON.stringify({ ok: false, error: e.message || String(e) }); }
}
function api_bootstrap(viewAs) { return wrap_(function () { return Api.bootstrap(viewAs); }); }
function api_board(viewAs) { return wrap_(function () { return Api.board(viewAs); }); }
function api_request(id) { return wrap_(function () { return Api.requestDetail(id); }); }
function api_preview(form, viewAs) { return wrap_(function () { return Api.preview(form, viewAs); }); }
function api_create(form, viewAs) {
  return wrap_(function () {
    var ctx = Api.bootstrap(viewAs);
    if (!form.company) throw new Error('Company is required.');
    var id = Api.createRequest(form, { actor: ctx.user.email });
    refreshComputed();
    return { request_id: id };
  });
}
function api_act(id, action, payload, viewAs) { return wrap_(function () { return Api.act(id, action, payload, viewAs); }); }
function api_update(id, fields, reason, viewAs) { return wrap_(function () { return Api.updateFields(id, fields, reason, viewAs); }); }
