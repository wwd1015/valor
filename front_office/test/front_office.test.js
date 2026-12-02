const test = require('node:test');
const assert = require('node:assert/strict');
const { load } = require('./gas-mock');

const NOW = '2026-12-02T14:00:00Z'; // a Wednesday

function fresh(user) { const g = load({ user, now: NOW }); g.setupTracker(); return g; }
const parse = (s) => { const r = JSON.parse(s); if (!r.ok) throw new Error(r.error); return r.data; };

test('business days skip weekends', () => {
  const { Rules } = load({ now: NOW });
  assert.equal(Rules.addBusinessDays('2026-12-04', 1), '2026-12-07'); // Fri + 1 = Mon
  assert.equal(Rules.addBusinessDays('2026-12-05', 0), '2026-12-07'); // Sat rolls to Mon
  assert.equal(Rules.businessDaysBetween('2026-12-02', '2026-12-09'), 5);
  assert.equal(Rules.businessDaysBetween('2026-12-09', '2026-12-02'), -5);
});

test('grid classifies scope and level, bands are [min, max)', () => {
  const g = fresh();
  const map = g.Store.readAll('Mapping');
  const c = (s, r) => g.Rules.classify(s, r, map, '2026-12-02');
  assert.deepEqual([c(5e6, 2).in_scope, c(5e6, 2).level], [false, '']);
  assert.equal(c(10e6, 5).level, 1);          // lower edge belongs to the higher band
  assert.equal(c(9.99e6, 9).level, 2);
  assert.equal(c(500e6, 10).level, 3);         // open-ended top band
  assert.equal(c('', 5).ok, false);
  assert.equal(c(20e6, 12).ok, false);         // rating outside every band
});

test('newer rule version wins once effective', () => {
  const { Rules } = load({ now: NOW });
  const rows = [
    { rule_id: 'A', size_min_usd: 0, size_max_usd: '', rating_min: 1, rating_max: 11, in_scope: 'TRUE', level: 1, version: 1, effective_date: '2026-01-01' },
    { rule_id: 'A', size_min_usd: 0, size_max_usd: '', rating_min: 1, rating_max: 11, in_scope: 'TRUE', level: 3, version: 2, effective_date: '2027-01-01' },
  ];
  assert.equal(Rules.classify(1, 1, rows, '2026-12-02').level, 1);
  assert.equal(Rules.classify(1, 1, rows, '2027-02-01').level, 3);
});

test('assignment picks the lightest-loaded reviewer in the level pool', () => {
  const { Rules } = load({ now: NOW });
  const reviewers = [
    { name: 'A', email: 'a', levels: '1,2', active: 'TRUE' },
    { name: 'B', email: 'b', levels: '2', active: 'TRUE' },
    { name: 'C', email: 'c', levels: '2', active: 'FALSE' },
  ];
  const reqs = [{ owner_email: 'a', status: 'in_valuation' }];
  assert.equal(Rules.pickReviewer(2, reviewers, reqs).email, 'b');
  assert.equal(Rules.pickReviewer(1, reviewers, reqs).email, 'a');
  assert.equal(Rules.pickReviewer(3, reviewers, reqs), null);
});

test('risk flags: late, at risk, watch, on track', () => {
  const g = fresh();
  const table = g.Rules.stageTable(g.Store.readAll('Stages'));
  const r = (q) => g.Rules.assessRisk(q, table, '2026-12-02', 2).flag;
  assert.equal(r({ status: 'in_valuation', level: 2, due_date: '2026-12-01', status_since: '2026-12-02' }), 'late');
  assert.equal(r({ status: 'in_valuation', level: 3, due_date: '2026-12-09', status_since: '2026-12-02' }), 'at_risk'); // 12 days left, 5 available
  assert.equal(r({ status: 'in_valuation', level: 1, due_date: '2026-12-10', status_since: '2026-12-02' }), 'watch');   // 5 left, 6 available
  assert.equal(r({ status: 'assigned', level: 1, due_date: '2027-01-15', status_since: '2026-12-02' }), 'on_track');
  assert.equal(r({ status: 'delivered', level: 1, due_date: '2026-11-01' }), 'done');
  assert.equal(r({ status: 'assigned', level: 1 }), 'no_date');
});

test('time already spent in a stage reduces what is left', () => {
  const g = fresh();
  const table = g.Rules.stageTable(g.Store.readAll('Stages'));
  const q = { status: 'in_valuation', level: 2 };
  assert.equal(g.Rules.remainingDays({ ...q, status_since: '2026-12-02' }, table, '2026-12-02'), 8);
  assert.equal(g.Rules.remainingDays({ ...q, status_since: '2026-11-25' }, table, '2026-12-02'), 3);
});

test('priority follows due date, nearest first', () => {
  const { Rules } = load({ now: NOW });
  const ranks = Rules.priorityRanks([
    { request_id: 'x', status: 'assigned', due_date: '2026-12-20' },
    { request_id: 'y', status: 'assigned', due_date: '2026-12-05' },
    { request_id: 'z', status: 'assigned', due_date: '' },
    { request_id: 'w', status: 'closed', due_date: '2026-12-01' },
  ]);
  assert.deepEqual(JSON.parse(JSON.stringify(ranks)), { y: 1, x: 2, z: 3 });
});

test('observed medians replace placeholders only past the sample size', () => {
  const { Rules } = load({ now: NOW });
  const audit = [];
  for (let i = 0; i < 3; i++) {
    audit.push({ request_id: 'r' + i, event: 'status_change', to_value: 'in_valuation', timestamp: '2026-11-02T09:00:00' });
    audit.push({ request_id: 'r' + i, event: 'status_change', to_value: 'delivered', timestamp: ['2026-11-06', '2026-11-09', '2026-11-12'][i] + 'T09:00:00' });
  }
  const obs = Rules.observedDurations(audit, { r0: 1, r1: 1, r2: 1 });
  assert.equal(obs.table.valuation[1], 5);
  assert.equal(obs.counts.valuation[1], 3);
  const placeholder = { valuation: { 1: 9, 2: 9, 3: 9 } };
  assert.equal(Rules.blendDurations(placeholder, obs, 3).table.valuation[1], 5);
  assert.equal(Rules.blendDurations(placeholder, obs, 4).table.valuation[1], 9);
});

test('end to end: create, sign off with override, ask, reply, confirm, work, audit trail', () => {
  const g = fresh('lead@example.com');
  const v = 'lead@example.com';
  const { request_id: id } = parse(g.api_create({ company: 'Acme', requester_name: 'Pat', requester_email: 'pat@example.com',
    deal_size_usd: 30e6, risk_rating: 6, due_date: '2026-12-31' }, v));
  assert.equal(id, 'VR-2026-0001');
  let b = parse(g.api_board(v));
  let q = b.requests[0];
  assert.equal(q.status, 'pending_signoff');
  assert.equal(q.proposed_level, 1);

  // override without a reason is refused
  assert.throws(() => parse(g.api_act(id, 'approve', { level: 2 }, v)), /reason/);

  // ask the requester: a draft is created, nothing is sent
  parse(g.api_act(id, 'ask', { reason: 'Rating looks stale' }, v));
  assert.equal(g.__drafts.length, 1);
  assert.match(g.__drafts[0].body, /Acme/);
  parse(g.api_act(id, 'reply', { note: 'Rating now 7' }, v));

  // confirm with new data: rating 7 moves it to level 2 by the grid, so it counts as an override
  assert.throws(() => parse(g.api_act(id, 'approve', { risk_rating: 7 }, v)), /reason/);
  const res = parse(g.api_act(id, 'approve', { risk_rating: 7, reason: 'Requester confirmed rating 7' }, v));
  b = parse(g.api_board(v));
  q = b.requests[0];
  assert.equal(q.status, 'assigned');
  assert.equal(q.level, 2);
  assert.equal(q.risk_rating, 7);
  assert.ok(['blake@example.com', 'casey@example.com', 'drew@example.com'].includes(res.owner_email));

  // a non-owner who is not the lead cannot move it
  const other = q.owner_email === 'drew@example.com' ? 'blake@example.com' : 'drew@example.com';
  assert.throws(() => parse(g.api_act(id, 'start', {}, other)), /owner/);
  parse(g.api_act(id, 'start', {}, q.owner_email));
  parse(g.api_act(id, 'deliver', {}, q.owner_email));

  const ev = parse(g.api_request(id)).events.map((e) => e.event);
  for (const e of ['created', 'classified', 'draft_created', 'override', 'signed_off_override', 'assigned', 'status_change']) assert.ok(ev.includes(e), e);
  // the computed columns land in the sheet
  const row = g.Store.readAll('Requests')[0];
  assert.equal(row.risk_flag, 'done');
});

test('only the lead signs off; out of scope cannot be approved', () => {
  const g = fresh();
  const { request_id: id } = parse(g.api_create({ company: 'Tiny', deal_size_usd: 1e6, risk_rating: 2, due_date: '2026-12-31' }, 'lead@example.com'));
  assert.throws(() => parse(g.api_act(id, 'approve', {}, 'drew@example.com')), /team lead/);
  assert.throws(() => parse(g.api_act(id, 'approve', {}, 'lead@example.com')), /out-of-scope/);
  assert.throws(() => parse(g.api_act(id, 'reject', {}, 'lead@example.com')), /reason/);
  parse(g.api_act(id, 'reject', { reason: 'Below threshold, confirmed' }, 'lead@example.com'));
  assert.equal(parse(g.api_board('lead@example.com')).requests[0].status, 'rejected');
});

test('demo seed produces every state', () => {
  const g = fresh();
  g.seedDemoRequests();
  const b = parse(g.api_board('lead@example.com'));
  const st = new Set(b.requests.map((q) => q.status));
  for (const s of ['pending_signoff', 'awaiting_requester', 'reply_received', 'assigned', 'in_valuation', 'delivered']) assert.ok(st.has(s), s);
  const flags = new Set(b.requests.map((q) => q.risk_flag));
  assert.ok(flags.has('late') && flags.has('at_risk'));
});
