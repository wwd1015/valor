/**
 * Phase 2: the shared mailbox and Drive. Built, NOT wired.
 *
 * Nothing here runs on its own. It acts only when:
 *   - Settings mailbox_mode is 'dry_run' (reports what it would do, writes nothing) or 'live', and
 *   - someone runs runMailbox() / the menu item, or installMailboxTrigger() has been run once.
 *
 * One run, in order:
 *   1. New threads matching mailbox_query: parse the first email (Intake.gs). A usable one becomes a request
 *      in Pending sign-off, its attachments are saved to a folder under drive_intake_folder_id, and the thread
 *      is labelled. An unusable one gets the Needs triage label and no row.
 *   2. Known threads: a requester reply while the request is Awaiting requester moves it to Reply received.
 *   3. Requests signed off since the last run: the Drive folder is renamed and moved under drive_filed_folder_id.
 *   4. Every request's thread gets the Gmail label for its current status.
 * Each step is idempotent: a thread is handled once (its id is stored on the row, or it carries the Processed
 * label), and a run that stops halfway is finished by the next one.
 */

var Mailbox = (function () {
  var LABELS = { processed: 'Processed', new: 'New', awaiting: 'Awaiting requester', reply: 'Reply received',
    filed: 'Filed', delivered: 'Delivered', rejected: 'Rejected', triage: 'Needs triage' };
  var STATUS_LABEL = { pending_signoff: 'new', awaiting_requester: 'awaiting', reply_received: 'reply', assigned: 'filed',
    in_valuation: 'filed', delivered: 'delivered', closed: 'delivered', rejected: 'rejected' };
  var STATUS_KEYS = ['new', 'awaiting', 'reply', 'filed', 'delivered', 'rejected'];

  function labelName(s, key) { return (s.label_prefix || 'VR') + '/' + LABELS[key]; }
  function label(s, key) {
    var n = labelName(s, key);
    return GmailApp.getUserLabelByName(n) || GmailApp.createLabel(n);
  }
  function threadLabels(thread) { return thread.getLabels().map(function (l) { return l.getName(); }); }
  function folderIdFromUrl(url) { var m = String(url || '').match(/folders\/([A-Za-z0-9_-]+)/); return m ? m[1] : ''; }
  function childFolder(parent, name) {
    var it = parent.getFoldersByName(name);
    return it.hasNext() ? it.next() : parent.createFolder(name);
  }

  function messageOf(m) {
    return { subject: m.getSubject(), body: m.getPlainBody(), from: m.getFrom(), date: Store.stamp(m.getDate()).slice(0, 10),
      attachments: m.getAttachments({ includeInlineImages: false }).map(function (a) { return { name: a.getName() }; }) };
  }

  /** Runs one pass. opts.mode overrides the setting ('dry_run' from the menu). Returns a report. */
  function run(opts) {
    opts = opts || {};
    var s = Store.settings();
    var mode = opts.mode || s.mailbox_mode || 'off';
    var report = { mode: mode, created: [], triaged: [], replies: [], filed: [], relabelled: 0, errors: [] };
    if (mode !== 'dry_run' && mode !== 'live') { report.note = 'Mailbox is off (Settings: mailbox_mode). Nothing was read.'; return report; }
    var live = mode === 'live';
    var reqs = Store.readAll(SHEETS.requests);
    var byThread = {};
    reqs.forEach(function (q) { if (q.thread_id) byThread[q.thread_id] = q; });
    var processed = labelName(s, 'processed'), triage = labelName(s, 'triage');
    var reviewerEmails = Store.readAll(SHEETS.reviewers).map(function (r) { return String(r.email).toLowerCase(); });

    // 1 and 2: threads in the mailbox
    var threads = GmailApp.search(s.mailbox_query, 0, +s.mailbox_batch || 25);
    threads.forEach(function (t) {
      var tid = t.getId();
      try {
        var known = byThread[tid];
        if (known) { if (Rules.truthy(s.reply_detection)) detectReply(t, known, s, reviewerEmails, live, report); return; }
        var names = threadLabels(t);
        if (names.indexOf(processed) >= 0 || names.indexOf(triage) >= 0) return;
        var first = t.getMessages()[0];
        var msg = messageOf(first);
        var p = Intake.parse(msg);
        if (!p.ok) {
          report.triaged.push({ thread_id: tid, subject: msg.subject, problems: p.problems });
          if (live) { t.addLabel(label(s, 'triage')); t.addLabel(label(s, 'processed')); }
          return;
        }
        var item = { thread_id: tid, company: p.fields.company, missing: p.missing, problems: p.problems, attachments: msg.attachments.length };
        report.created.push(item);
        if (!live) return;
        var f = p.fields;
        var id = Api.createRequest({
          company: f.company, requester_name: f.requester_name, requester_email: f.requester_email, received_date: f.received_date,
          deal_size_usd: f.deal_size_usd, risk_rating: f.risk_rating, due_date: f.due_date,
          thread_link: t.getPermalink(), thread_id: tid, intake_source: 'mailbox', missing_fields: p.missing.join(', '),
          notes: p.problems.join('; '),
        }, { actor: 'mailbox', reason: 'From the shared mailbox: "' + msg.subject + '"' });
        item.request_id = id;
        if (s.drive_intake_folder_id && msg.attachments.length) {
          var folder = DriveApp.getFolderById(s.drive_intake_folder_id).createFolder(Intake.folderName(s.folder_name_template, { request_id: id, company: f.company }));
          first.getAttachments({ includeInlineImages: false }).forEach(function (a) { folder.createFile(a); });
          var row = Store.readAll(SHEETS.requests).filter(function (q) { return q.request_id === id; })[0];
          Store.update(SHEETS.requests, row._row, { drive_folder: folder.getUrl() });
          Store.audit(id, 'mailbox', 'attachments_saved', 'drive_folder', '', folder.getUrl(), msg.attachments.length + ' file(s)');
        }
        t.addLabel(label(s, 'processed'));
      } catch (e) {
        report.errors.push({ thread_id: tid, error: e.message || String(e) });
      }
    });

    // 3: file signed-off requests in Drive
    reqs = Store.readAll(SHEETS.requests);
    reqs.forEach(function (q) {
      if (q.drive_filed_at || !q.drive_folder || !s.drive_filed_folder_id) return;
      if (['assigned', 'in_valuation', 'delivered', 'closed'].indexOf(q.status) < 0) return;
      var name = Intake.folderName(s.filed_name_template, { request_id: q.request_id, company: q.company, level: q.level });
      report.filed.push({ request_id: q.request_id, name: name });
      if (!live) return;
      try {
        var folder = DriveApp.getFolderById(folderIdFromUrl(q.drive_folder));
        var year = childFolder(DriveApp.getFolderById(s.drive_filed_folder_id), String(q.received_date || Store.today()).slice(0, 4));
        folder.moveTo(year);
        folder.setName(name);
        Store.update(SHEETS.requests, q._row, { drive_filed_at: Store.now(), drive_folder: folder.getUrl() });
        Store.audit(q.request_id, 'mailbox', 'filed', 'drive_folder', q.drive_folder, folder.getUrl(), 'Moved to ' + year.getName() + '/' + name);
      } catch (e) { report.errors.push({ request_id: q.request_id, error: e.message || String(e) }); }
    });

    // 4: labels follow status
    reqs.forEach(function (q) {
      if (!q.thread_id) return;
      var want = STATUS_LABEL[q.status];
      if (!want) return;
      try {
        var t = GmailApp.getThreadById(q.thread_id);
        if (!t) return;
        var names = threadLabels(t), wantName = labelName(s, want);
        var stale = STATUS_KEYS.filter(function (k) { return k !== want && names.indexOf(labelName(s, k)) >= 0; });
        if (names.indexOf(wantName) >= 0 && !stale.length) return;
        report.relabelled++;
        if (!live) return;
        stale.forEach(function (k) { t.removeLabel(label(s, k)); });
        if (names.indexOf(wantName) < 0) t.addLabel(label(s, want));
      } catch (e) { report.errors.push({ request_id: q.request_id, error: e.message || String(e) }); }
    });

    if (live && (report.created.length || report.replies.length || report.filed.length)) refreshComputed();
    return report;
  }

  function detectReply(t, q, s, reviewerEmails, live, report) {
    if (q.status !== 'awaiting_requester') return;
    var since = String(q.status_since || '');
    var mailbox = String(s.mailbox_address || '').toLowerCase();
    var reply = t.getMessages().filter(function (m) {
      var from = Intake.parseFrom(m.getFrom()).email;
      return Store.stamp(m.getDate()) > since && from !== mailbox && reviewerEmails.indexOf(from) < 0;
    }).pop();
    if (!reply) return;
    var note = 'Reply from ' + Intake.parseFrom(reply.getFrom()).email + ': ' + String(reply.getPlainBody()).split(/\r?\n/).filter(Boolean).slice(0, 2).join(' ').slice(0, 200);
    report.replies.push({ request_id: q.request_id, note: note });
    if (live) Api.systemReply(q.request_id, note);
  }

  return { run: run, labelName: labelName, folderIdFromUrl: folderIdFromUrl };
})();

/** Menu: report only. Writes nothing to Gmail, Drive or the sheet. */
function mailboxDryRun() {
  var r = Mailbox.run({ mode: 'dry_run' });
  SpreadsheetApp.getUi().alert('Mailbox dry run', mailboxSummary_(r), SpreadsheetApp.getUi().ButtonSet.OK);
}

/** Runs one pass in the configured mode. This is what the schedule calls once installed. */
function runMailbox() {
  var r = Mailbox.run();
  console.log(JSON.stringify(r));
  return r;
}

/** Wiring, deliberately separate: run once, by hand, only when mailbox_mode is 'live' and the test mailbox passed. */
function installMailboxTrigger() {
  if (Store.settings().mailbox_mode !== 'live') throw new Error('Set mailbox_mode to live in Settings first.');
  removeMailboxTrigger();
  ScriptApp.newTrigger('runMailbox').timeBased().everyMinutes(10).create();
}
function removeMailboxTrigger() {
  ScriptApp.getProjectTriggers().forEach(function (t) { if (t.getHandlerFunction() === 'runMailbox') ScriptApp.deleteTrigger(t); });
}

function mailboxSummary_(r) {
  if (r.note) return r.note;
  var lines = ['Mode: ' + r.mode];
  lines.push('New requests: ' + r.created.length);
  r.created.forEach(function (c) { lines.push('  · ' + c.company + (c.missing.length ? ' (missing: ' + c.missing.join(', ') + ')' : '') + ', ' + c.attachments + ' attachment(s)'); });
  lines.push('Needs triage: ' + r.triaged.length);
  r.triaged.forEach(function (c) { lines.push('  · "' + c.subject + '": ' + c.problems.join('; ')); });
  lines.push('Replies detected: ' + r.replies.length);
  lines.push('Folders to file: ' + r.filed.length);
  lines.push('Threads to relabel: ' + r.relabelled);
  if (r.errors.length) lines.push('Errors: ' + r.errors.map(function (e) { return e.error; }).join('; '));
  return lines.join('\n');
}
