// In-memory Gmail and Drive, just the calls Mailbox.gs makes.
function makeGmail(drafts) {
  const labels = {}, threads = [];
  const label = (name) => ({ getName: () => name });
  const msgObj = (m) => ({
    getSubject: () => m.subject, getPlainBody: () => m.body, getFrom: () => m.from, getDate: () => m.date,
    getAttachments: () => (m.attachments || []).map((a) => ({ getName: () => a.name })),
  });
  const threadObj = (t) => ({
    getId: () => t.id, getPermalink: () => 'https://mail.google.com/mail/#all/' + t.id,
    getMessages: () => t.messages.map(msgObj),
    getLabels: () => [...t.labels].map(label),
    addLabel: (l) => { t.labels.add(l.getName()); }, removeLabel: (l) => { t.labels.delete(l.getName()); },
  });
  return {
    _threads: threads, _labels: labels,
    addThread(id, messages) { const t = { id, messages, labels: new Set() }; threads.push(t); return t; },
    addMessage(id, m) { threads.find((t) => t.id === id).messages.push(m); },
    labelsOf(id) { return [...threads.find((t) => t.id === id).labels].sort(); },
    createLabel: (n) => (labels[n] = label(n)),
    getUserLabelByName: (n) => labels[n] || null,
    search: (q, start, max) => threads.slice(start, start + max).map(threadObj),
    getThreadById: (id) => { const t = threads.find((x) => x.id === id); return t ? threadObj(t) : null; },
    createDraft: (to, subject, body) => { const d = { to, subject, body, id: 'draft-' + (drafts.length + 1) }; drafts.push(d); return { getId: () => d.id }; },
  };
}

function makeDrive() {
  const folders = {};
  let seq = 0;
  const obj = (f) => ({
    getId: () => f.id, getName: () => f.name, getUrl: () => 'https://drive.google.com/drive/folders/' + f.id,
    createFolder: (name) => obj(add(name, f.id)),
    createFile: (blob) => { f.files.push(blob.getName()); return { getName: () => blob.getName() }; },
    getFoldersByName: (name) => {
      const list = Object.values(folders).filter((x) => x.parent === f.id && x.name === name);
      let i = 0; return { hasNext: () => i < list.length, next: () => obj(list[i++]) };
    },
    moveTo: (dest) => { f.parent = dest.getId(); }, setName: (n) => { f.name = n; },
  });
  function add(name, parent, id) { const f = { id: id || 'fld' + (++seq), name, parent, files: [] }; folders[f.id] = f; return f; }
  return {
    _folders: folders,
    addRoot: (id, name) => add(name, null, id),
    pathOf(id) { const parts = []; let f = folders[id]; while (f) { parts.unshift(f.name); f = folders[f.parent]; } return parts.join('/'); },
    getFolderById: (id) => { if (!folders[id]) throw new Error('No folder ' + id); return obj(folders[id]); },
  };
}

module.exports = { makeGmail, makeDrive };
