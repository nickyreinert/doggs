// "Tag review": Claude suggests KEEP/DROP per tag. Review only; /api/tags/review/apply runs after a second click on Apply.
(() => {
  const el = id => document.getElementById(id);
  const headers = { 'Content-Type': 'application/json' };
  const st = { entries: [], confirming: false, busy: false };
  const checked = () => [...document.querySelectorAll('#tagReviewList input:checked')].map(i => i.value);
  const allBoxes = () => [...document.querySelectorAll('#tagReviewList input')];
  const groups = [];  // {label, boxes, button}: one per verdict + reason, rendered as a header above its rows

  function setBoxes(boxes, on) {
    for (const b of boxes) b.checked = on;
    st.confirming = false; renderApply();
  }

  function renderGroups() {
    for (const g of groups) {
      const all = g.boxes.every(b => b.checked);
      g.button.textContent = uiText(all ? 'trGroupClear' : 'trGroupSelect', { label: g.label, n: g.boxes.length });
    }
  }

  function renderApply() {
    const n = checked().length, run = el('tagReviewRun'), confirm = el('tagReviewConfirmText');
    renderGroups();
    if (!st.entries.length) return;
    run.disabled = !n || st.busy;
    run.textContent = uiText(st.confirming ? 'trApplyConfirmButton' : 'trApply', { n });
    confirm.hidden = !st.confirming;
    confirm.textContent = uiText('trApplyConfirm', { n });
  }

  function showEntries() {
    const list = el('tagReviewList'), drop = st.entries.filter(e => e.verdict === 'DROP');
    const byReason = new Map();
    for (const e of [...drop, ...st.entries.filter(e => e.verdict !== 'DROP')]) {
      const reason = (e.reason || '').trim() || 'no reason given', label = `${e.verdict}: ${reason}`, key = label.toLowerCase();
      if (!byReason.has(key)) byReason.set(key, { label, entries: [] });
      byReason.get(key).entries.push(e);
    }
    list.textContent = ''; groups.length = 0;
    for (const g of byReason.values()) {
      const header = document.createElement('div'), button = document.createElement('button');
      button.type = 'button'; button.className = 'button small';
      button.onclick = () => setBoxes(g.boxes, !g.boxes.every(b => b.checked));
      header.className = 'tag-review-group'; header.append(button); list.append(header);
      g.button = button; g.boxes = [];
      for (const e of g.entries) {
        const row = document.createElement('label'), box = document.createElement('input'), name = document.createElement('span'), why = document.createElement('span');
        row.className = 'tag-review-row'; box.type = 'checkbox'; box.value = e.tag; box.checked = false;  // nothing preselected
        box.onchange = () => { st.confirming = false; renderApply(); };
        name.textContent = `${e.tag} (${e.count})`; name.className = e.verdict === 'DROP' ? 'tag-review-drop' : '';
        why.className = 'meta'; why.textContent = `${e.verdict}: ${e.reason}`;
        row.append(box, name, why); list.append(row); g.boxes.push(box);
      }
      groups.push(g);
    }
    el('tagReviewBulk').hidden = false;
    el('tagReviewSummary').textContent = uiText('trResult', { drop: drop.length, keep: st.entries.length - drop.length });
    st.confirming = false; renderApply();
  }

  async function open() {
    Object.assign(st, { entries: [], confirming: false, busy: false });
    el('tagReviewList').textContent = ''; el('tagReviewProgress').textContent = ''; el('tagReviewConfirmText').hidden = true;
    el('tagReviewBulk').hidden = true; groups.length = 0;
    el('tagReviewRun').textContent = uiText('trStart'); el('tagReviewRun').disabled = true;
    el('tagReviewDialog').showModal();
    try {
      const d = await (await fetch('/api/tags/review')).json();
      el('tagReviewSummary').textContent = uiText('trSummary', { tags: d.tags, calls: d.calls });
      el('tagReviewRun').disabled = !d.tags;
    } catch (e) { el('tagReviewSummary').textContent = uiText('trFailed', {}); }
  }

  async function run() {
    if (st.entries.length) return apply();
    st.busy = true; el('tagReviewRun').disabled = true; el('tagReviewProgress').textContent = uiText('trRunning');
    try {
      const r = await fetch('/api/tags/review', { method: 'POST', headers, body: JSON.stringify({ confirm: true }) });
      const d = await r.json().catch(() => ({}));
      if (!r.ok) { el('tagReviewProgress').textContent = uiText('trFailed', { message: d.message }); el('tagReviewRun').disabled = false; }
      else { st.entries = d.entries || []; el('tagReviewProgress').textContent = ''; showEntries(); }
    } catch (e) { el('tagReviewProgress').textContent = uiText('trFailed', {}); el('tagReviewRun').disabled = false; }
    st.busy = false; renderApply();
  }

  async function apply() {
    const tags = checked();
    if (!tags.length) return;
    if (!st.confirming) { st.confirming = true; renderApply(); return; }
    const r = await fetch('/api/tags/review/apply', { method: 'POST', headers, body: JSON.stringify({ tags, confirm: true, expected_count: tags.length }) });
    const d = await r.json().catch(() => ({}));
    st.confirming = false;
    if (!r.ok) { el('tagReviewProgress').textContent = uiText('trFailed', { message: d.message }); renderApply(); return; }
    el('tagReviewDialog').close(); showToast(uiText('trApplied', { n: d.applied })); refresh();
  }

  el('tagReviewButton').onclick = open;
  el('tagReviewRun').onclick = run;
  el('tagReviewSelectAll').onclick = () => setBoxes(allBoxes(), true);
  el('tagReviewSelectNone').onclick = () => setBoxes(allBoxes(), false);
  el('tagReviewCancel').onclick = () => { if (st.confirming) { st.confirming = false; renderApply(); } else el('tagReviewDialog').close(); };
  el('tagReviewClose').onclick = () => el('tagReviewDialog').close();
})();
