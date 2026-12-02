const test = require('node:test');
const assert = require('node:assert/strict');
const { load } = require('./gas-mock');

const NOW = '2026-12-02T14:00:00Z';
const plain = (x) => JSON.parse(JSON.stringify(x));
const parse = (s) => { const r = JSON.parse(s); if (!r.ok) throw new Error(r.error); return r.data; };

function setting(g, key, value) {
  const sh = g.__ss.getSheetByName('Settings');
  const row = sh._data.findIndex((r) => r[0] === key);
  if (row >= 0) sh._data[row][1] = value; else sh._data.push([key, value]);
}

function fresh() {
  const g = load({ user: 'lead@example.com', now: NOW });
  g.setupTracker();
  g.__drive.addRoot('INTAKE', 'Intake');
  g.__drive.addRoot('FILED', 'Valuations');
  setting(g, 'drive_intake_folder_id', 'INTAKE');
  setting(g, 'drive_filed_folder_id', 'FILED');
  return g;
}

const goodEmail = {
  from: 'Jordan Pike <Jordan.Pike@example.com>', subject: 'Valuation request: Harbor Point Logistics',
  body: 'Hi team,\n\nCompany: Harbor Point Logistics\nDeal size: $85M\nRisk rating: 6\nRequested date: 12/18/2026\n\nThanks',
  date: new Date('2026-12-01T15:00:00Z'), attachments: [{ name: 'financials.xlsx' }, { name: 'rating_memo.pdf' }],
};

test('parser: label variants, amounts, dates, sender', () => {
  const { Intake } = load({ now: NOW });
  assert.equal(Intake.parseAmount('$85M'), 85e6);
  assert.equal(Intake.parseAmount('USD 1.2bn'), 1.2e9);
  assert.equal(Intake.parseAmount('85,000,000'), 85e6);
  assert.equal(Intake.parseAmount('40 mm'), 40e6);
  assert.equal(Intake.parseAmount('tbd'), '');
  assert.equal(Intake.parseDate('12/18/2026'), '2026-12-18');
  assert.equal(Intake.parseDate('2026-12-18'), '2026-12-18');
  assert.equal(Intake.parseDate('Dec 18, 2026'), '2026-12-18');
  assert.equal(Intake.parseDate('18 December 2026'), '2026-12-18');
  assert.equal(Intake.parseDate('2/31/2026'), '');
  assert.deepEqual(plain(Intake.parseFrom('"Pike, Jordan" <JP@Example.com>')), { name: 'Pike, Jordan', email: 'jp@example.com' });

  const p = Intake.parse({ subject: 'Valuation Request - Cedar Ridge Foods', from: 'Sam <sam@example.com>',
    body: '> Borrower: Cedar Ridge Foods\n* Exposure: 32 million\n* RR: 7\n* Needed by: Jan 8, 2027' });
  assert.equal(p.ok, true);
  assert.equal(p.fields.company, 'Cedar Ridge Foods');
  assert.equal(p.fields.deal_size_usd, 32e6);
  assert.equal(p.fields.risk_rating, 7);
  assert.equal(p.fields.due_date, '2027-01-08');
  assert.deepEqual(plain(p.missing), []);

  const subj = Intake.parse({ subject: 'Valuation request: Bluepeak Software', from: 'x@example.com', body: 'Please see attached.' });
  assert.equal(subj.fields.company, 'Bluepeak Software');
  assert.deepEqual(plain(subj.missing), ['deal_size_usd', 'risk_rating', 'due_date']);

  const bad = Intake.parse({ subject: 'Lunch?', from: 'x@example.com', body: 'Deal size: lots' });
  assert.equal(bad.ok, false);
  assert.match(bad.problems.join(' '), /company/);
  assert.match(bad.problems.join(' '), /deal size/);
});

test('mode off reads nothing; dry run reports and writes nothing', () => {
  const g = fresh();
  g.__gmail.addThread('T1', [goodEmail]);
  const off = g.Mailbox.run();
  assert.equal(off.mode, 'off');
  assert.match(off.note, /off/);

  const dry = g.Mailbox.run({ mode: 'dry_run' });
  assert.equal(dry.created.length, 1);
  assert.equal(dry.created[0].company, 'Harbor Point Logistics');
  assert.equal(g.Store.readAll('Requests').length, 0);
  assert.deepEqual(g.__gmail.labelsOf('T1'), []);
  assert.equal(Object.keys(g.__drive._folders).length, 2);
});

test('live: a request email becomes a row, attachments land in Drive, thread is labelled; second run is a no-op', () => {
  const g = fresh();
  setting(g, 'mailbox_mode', 'live');
  g.__gmail.addThread('T1', [goodEmail]);
  g.__gmail.addThread('T2', [{ from: 'noise@example.com', subject: 'Out of office', body: 'Back Monday', date: new Date('2026-12-01T16:00:00Z') }]);

  const r = g.Mailbox.run();
  assert.equal(r.created.length, 1);
  assert.equal(r.triaged.length, 1);
  assert.equal(r.errors.length, 0);
  const [q] = g.Store.readAll('Requests');
  assert.equal(q.company, 'Harbor Point Logistics');
  assert.equal(q.requester_email, 'jordan.pike@example.com');
  assert.equal(q.deal_size_usd, 85e6);
  assert.equal(q.due_date, '2026-12-18');
  assert.equal(q.received_date, '2026-12-01');
  assert.equal(q.intake_source, 'mailbox');
  assert.equal(q.thread_id, 'T1');
  assert.equal(q.status, 'pending_signoff');
  assert.equal(q.proposed_level, 2);
  const folder = Object.values(g.__drive._folders).find((f) => f.name.startsWith('VR-2026-0001'));
  assert.equal(g.__drive.pathOf(folder.id), 'Intake/VR-2026-0001 Harbor Point Logistics');
  assert.deepEqual(folder.files, ['financials.xlsx', 'rating_memo.pdf']);
  assert.match(q.drive_folder, /folders\//);
  assert.deepEqual(g.__gmail.labelsOf('T1'), ['VR/New', 'VR/Processed']);
  assert.deepEqual(g.__gmail.labelsOf('T2'), ['VR/Needs triage', 'VR/Processed']);

  const again = g.Mailbox.run();
  assert.equal(again.created.length + again.triaged.length, 0);
  assert.equal(g.Store.readAll('Requests').length, 1);
});

test('live: missing deal data is entered at sign-off without counting as an override', () => {
  const g = fresh();
  setting(g, 'mailbox_mode', 'live');
  g.__gmail.addThread('T3', [{ from: 'Sam <sam@example.com>', subject: 'Valuation request: Bluepeak Software',
    body: 'Requested date: 2026-12-30', date: new Date('2026-12-01T15:00:00Z'), attachments: [{ name: 'pack.pdf' }] }]);
  g.Mailbox.run();
  let [q] = g.Store.readAll('Requests');
  assert.equal(q.missing_fields, 'deal_size_usd, risk_rating');
  assert.equal(q.proposed_in_scope, '');
  const res = parse(g.api_act(q.request_id, 'approve', { deal_size_usd: 60e6, risk_rating: 5, in_scope: true }, 'lead@example.com'));
  [q] = g.Store.readAll('Requests');
  assert.equal(q.status, 'assigned');
  assert.equal(q.level, 2);                  // S3R2 by the grid
  assert.equal(q.missing_fields, '');
  assert.ok(res.owner_email);
  const ev = parse(g.api_request(q.request_id)).events.map((e) => e.event);
  assert.ok(ev.includes('data_entered'));
  assert.ok(ev.includes('signed_off'));
  assert.ok(!ev.includes('override'));
});

test('live: requester reply moves Awaiting requester to Reply received; team replies do not', () => {
  const g = fresh();
  setting(g, 'mailbox_mode', 'live');
  g.__gmail.addThread('T1', [goodEmail]);
  g.Mailbox.run();
  const id = g.Store.readAll('Requests')[0].request_id;
  parse(g.api_act(id, 'ask', { reason: 'Confirm rating' }, 'lead@example.com'));
  g.__setNow('2026-12-02T16:00:00Z');
  g.__gmail.addMessage('T1', { from: 'Blake Senior <blake@example.com>', subject: 'Re', body: 'Chasing', date: new Date('2026-12-02T16:30:00Z') });
  assert.equal(g.Mailbox.run().replies.length, 0);
  g.__gmail.addMessage('T1', { from: 'Jordan Pike <jordan.pike@example.com>', subject: 'Re', body: 'Rating moved to 7 last week.\nThanks', date: new Date('2026-12-02T17:00:00Z') });
  const r = g.Mailbox.run();
  assert.equal(r.replies.length, 1);
  const q = g.Store.readAll('Requests')[0];
  assert.equal(q.status, 'reply_received');
  assert.deepEqual(g.__gmail.labelsOf('T1'), ['VR/Processed', 'VR/Reply received']);
  const ev = parse(g.api_request(id)).events.find((e) => e.to_value === 'reply_received');
  assert.equal(ev.actor, 'mailbox');
  assert.match(ev.reason, /Rating moved to 7/);
});

test('live: sign-off files the folder under the year, renamed, and relabels the thread', () => {
  const g = fresh();
  setting(g, 'mailbox_mode', 'live');
  g.__gmail.addThread('T1', [goodEmail]);
  g.Mailbox.run();
  const id = g.Store.readAll('Requests')[0].request_id;
  parse(g.api_act(id, 'approve', {}, 'lead@example.com'));
  const r = g.Mailbox.run();
  assert.equal(r.filed.length, 1);
  const q = g.Store.readAll('Requests')[0];
  assert.ok(q.drive_filed_at);
  const folder = Object.values(g.__drive._folders).find((f) => f.name.startsWith('VR-2026-0001'));
  assert.equal(g.__drive.pathOf(folder.id), 'Valuations/2026/VR-2026-0001 Harbor Point Logistics L2');
  assert.deepEqual(g.__gmail.labelsOf('T1'), ['VR/Filed', 'VR/Processed']);
  assert.equal(g.Mailbox.run().filed.length, 0);    // filed once
});

test('setup migrates a phase 1 sheet: new columns and settings are added, data kept', () => {
  const g = load({ now: NOW });
  g.setupTracker();
  const req = g.__ss.getSheetByName('Requests');
  req._data[0] = req._data[0].slice(0, 29);                 // a phase 1 header row
  req._data.push(['VR-2026-0001', '2026-12-01', 'Old Co']);
  const set = g.__ss.getSheetByName('Settings');
  set._data.splice(1, set._data.length, ['team_lead_email', 'lead@example.com']);
  g.setupTracker();
  assert.ok(req._data[0].includes('thread_id'));
  assert.equal(req._data[1][2], 'Old Co');
  assert.equal(g.Store.settings().mailbox_mode, 'off');
  assert.ok(set._data.some((r) => r[0] === 'mailbox_mode'));
});
