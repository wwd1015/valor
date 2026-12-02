/**
 * Valor Front Office: valuation request intake and tracker (phase 1).
 * Config: every name, list and default lives here so it is easy to find and replace.
 */

var APP = {
  name: 'Valor Front Office',
  tagline: 'Valuation request intake',
  idPrefix: 'VR',
};

var SHEETS = {
  requests: 'Requests',
  mapping: 'Mapping',
  reviewers: 'Reviewers',
  stages: 'Stages',
  audit: 'Audit log',
  settings: 'Settings',
};

/** Request columns, in sheet order. Computed columns (priority, risk, projected) are refreshed by the app. */
var REQUEST_COLUMNS = [
  'request_id', 'received_date', 'company', 'requester_name', 'requester_email',
  'deal_size_usd', 'risk_rating', 'due_date', 'thread_link', 'drive_folder', 'notes',
  'proposed_in_scope', 'proposed_level', 'rule_id', 'rule_version',
  'in_scope', 'level', 'signed_off_by', 'signed_off_at', 'decision_reason',
  'owner_email', 'status', 'status_since', 'created_by', 'updated_at', 'valor_case_id',
  'priority', 'risk_flag', 'projected_finish',
  // phase 2: mailbox and Drive
  'thread_id', 'intake_source', 'missing_fields', 'drive_filed_at',
];

var MAPPING_COLUMNS = ['rule_id', 'size_band', 'size_min_usd', 'size_max_usd', 'rating_band', 'rating_min', 'rating_max',
  'in_scope', 'level', 'version', 'effective_date'];
var REVIEWER_COLUMNS = ['name', 'email', 'role', 'levels', 'active'];
var STAGE_COLUMNS = ['stage', 'label', 'level_1_days', 'level_2_days', 'level_3_days'];
var AUDIT_COLUMNS = ['timestamp', 'request_id', 'actor', 'event', 'field', 'from_value', 'to_value', 'reason'];

/** Workflow states. `stage` ties a status to a row of the Stages sheet for at-risk timing. */
var STATUSES = [
  { key: 'pending_signoff', label: 'Pending sign-off', stage: 'signoff', open: true },
  { key: 'awaiting_requester', label: 'Awaiting requester', stage: 'clarify', open: true },
  { key: 'reply_received', label: 'Reply received', stage: 'clarify', open: true },
  { key: 'assigned', label: 'Assigned', stage: 'queue', open: true },
  { key: 'in_valuation', label: 'In valuation', stage: 'valuation', open: true },
  { key: 'delivered', label: 'Delivered', stage: null, open: false },
  { key: 'closed', label: 'Closed', stage: null, open: false },
  { key: 'rejected', label: 'Rejected', stage: null, open: false },
];

/** Stage order for the remaining-time estimate. `clarify` only counts while a request is in it. */
var STAGE_ORDER = ['clarify', 'signoff', 'queue', 'valuation'];

/** Which statuses each status may move to, and which role may move it. */
var TRANSITIONS = {
  pending_signoff: { approve: 'assigned', ask: 'awaiting_requester', reject: 'rejected' },
  awaiting_requester: { reply: 'reply_received', reject: 'rejected' },
  reply_received: { approve: 'assigned', ask: 'awaiting_requester', reject: 'rejected' },
  assigned: { start: 'in_valuation' },
  in_valuation: { deliver: 'delivered' },
  delivered: { close: 'closed' },
  closed: {},
  rejected: {},
};

/** Defaults written to the Settings sheet at setup; the sheet wins after that. */
var DEFAULT_SETTINGS = {
  team_lead_email: '',          // blank = demo mode: anyone can sign off
  demo_mode: 'TRUE',            // TRUE shows a "view as" picker in the header
  watch_days: '2',              // slack at or under this many business days = Watch
  observed_min_sample: '8',     // switch a stage to observed medians once this many cases finish it
  clarification_subject: 'Valuation request {request_id}: please confirm details',
  // ── phase 2: mailbox and Drive. Built, NOT wired: mailbox_mode stays 'off' until someone changes it here. ──
  mailbox_mode: 'off',          // off | dry_run (report only, writes nothing) | live
  // PLACEHOLDER: the shared mailbox address and the search that finds new requests
  mailbox_address: 'valuation-requests@example.com',
  mailbox_query: 'to:valuation-requests@example.com newer_than:30d',
  mailbox_batch: '25',          // threads per run (Apps Script runs are capped at 6 minutes)
  reply_detection: 'TRUE',      // a requester reply in the thread moves Awaiting requester -> Reply received
  label_prefix: 'VR',           // PLACEHOLDER: Gmail labels become VR/New, VR/Filed, ...
  // PLACEHOLDER: Drive folder IDs (the long id in the folder's URL). Blank = attachments are not saved.
  drive_intake_folder_id: '',   // every request's attachments land here on arrival
  drive_filed_folder_id: '',    // on sign-off the request folder moves here, under a year folder
  folder_name_template: '{request_id} {company}',           // PLACEHOLDER: the team's naming rule
  filed_name_template: '{request_id} {company} L{level}',   // name after sign-off
  clarification_body: 'Hi {requester_name},\n\nThanks for the valuation request for {company}. Before we take it on, please confirm the details below, or reply with any changes:\n\n- Deal size: {deal_size}\n- Risk rating: {risk_rating}\n- Requested date: {due_date}\n\n{reason}\n\nThanks,\nValuation team',
};
