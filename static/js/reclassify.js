// "Re-classify": classifies the documents selected in the list (multi-selection, else the open document).
// One confirmation step: the dialog shows count and cost estimate, and its "Re-classify" button starts the run.
// Progress is rendered in the footer status line by refreshStatus() (app.js) from /api/status; this file polls while a run is active.
// Id validation happens on the server (/api/reclassify/*); the selection itself lives in app.js (`multi`, `state.selected`).
(() => {
  const el = id => document.getElementById(id);
  const sel = { chosen: new Set(), counted: 0, estimateUsd: null, model: '', remaining: null, running: false, poll: null };
  const fmtUsd = v => v == null ? uiText('rcUnknown') : (v < 0.01 && v > 0 ? '< 0.01' : v.toFixed(2)) + ' USD';
  const headers = { 'Content-Type': 'application/json' };

  function renderDialog() {
    const n = sel.counted;
    el('reclassifySummary').textContent = n ? uiText('rcSummary', { n, cost: fmtUsd(sel.estimateUsd), model: sel.model, remaining: sel.remaining == null ? null : Number(sel.remaining).toFixed(2) }) : '';
    el('reclassifyConfirmText').textContent = n ? uiText('rcConfirmText', { n, cost: fmtUsd(sel.estimateUsd) }) : '';
    el('reclassifyRun').disabled = !n;
  }

  async function updateEstimate() {
    const ids = [...sel.chosen];
    if (!ids.length) { sel.estimateUsd = null; sel.counted = 0; renderDialog(); return; }
    try {
      const d = await (await fetch('/api/reclassify/estimate', { method: 'POST', headers, body: JSON.stringify({ ids }) })).json();
      sel.counted = d.count ?? 0;  // ids the server accepts (duplicate copies are dropped); this is what will run
      sel.estimateUsd = d.estimate?.usd ?? null; sel.model = d.estimate?.model || ''; sel.remaining = d.estimate?.budget?.remaining_eur ?? null;
    } catch (e) { sel.estimateUsd = null; sel.counted = 0; }
    renderDialog();
  }

  async function load(ids) {
    sel.chosen = new Set(ids || (multi.size ? multi : state.selected ? [state.selected.id] : []));
    sel.estimateUsd = null; sel.model = ''; sel.counted = 0;
    renderDialog();
    await updateEstimate();
  }

  function startPolling() {
    if (sel.poll) return;
    sel.poll = setInterval(pollStatus, 1500);
    pollStatus();
  }

  async function pollStatus() {
    const s = (await refreshStatus())?.reclassify;  // refreshStatus renders the footer line from the same response
    if (!s || s.state === 'idle') return;
    sel.running = s.state === 'running';
    if (sel.running) return;
    // Run finished (complete, cancelled or error): stop polling, refresh the list; the footer returns to its normal status.
    clearInterval(sel.poll); sel.poll = null;
    refresh();
  }

  async function run() {
    const ids = [...sel.chosen];
    el('reclassifyRun').disabled = true;
    const r = await fetch('/api/reclassify', { method: 'POST', headers, body: JSON.stringify({ ids, confirm: true, expected_count: sel.counted }) });
    const d = await r.json().catch(() => ({}));
    if (!r.ok || !d.started) { showToast(d.message || uiText('rcCouldNotStart')); renderDialog(); return; }
    el('reclassifyDialog').close();
    sel.running = true;
    startPolling();
  }

  el('reclassifyButton').onclick = () => {
    if (!multi.size && !state.selected) { showToast(uiText('rcNothingSelected')); return; }
    if (sel.running) { showToast(uiText('rcAlreadyRunning')); return; }
    el('reclassifyDialog').showModal(); load();
  };
  el('runLlm').onclick = () => {  // "Re-classify this document" in the preview: same dialog, this one document
    if (!state.selected) return;
    if (sel.running) { showToast(uiText('rcAlreadyRunning')); return; }
    el('reclassifyDialog').showModal(); load([state.selected.id]);
  };
  el('reclassifyRun').onclick = run;
  el('reclassifyStop').onclick = () => fetch('/api/reclassify/stop', { method: 'POST' });
  el('reclassifyCancel').onclick = () => el('reclassifyDialog').close();
  el('reclassifyClose').onclick = () => el('reclassifyDialog').close();

  // Resume polling only if a run is already in progress when the page loads.
  (async () => {
    const s = (await refreshStatus())?.reclassify;
    if (s?.state === 'running') { sel.running = true; startPolling(); }
  })();
})();
