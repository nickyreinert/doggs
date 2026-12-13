// "Re-classify": classifies the documents selected in the list (multi-selection, else the open document).
// One confirmation step: the dialog shows count and cost estimate, and its "Re-classify" button starts the run.
// Progress is shown in the bar at the bottom of the page, polled from /api/status while a run is active.
// Id validation happens on the server (/api/reclassify/*); the selection itself lives in app.js (`multi`, `state.selected`).
(() => {
  const el = id => document.getElementById(id);
  const sel = { chosen: new Set(), counted: 0, estimateUsd: null, model: '', remaining: null, running: false, poll: null, hideTimer: null };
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

  async function load() {
    sel.chosen = new Set(multi.size ? multi : state.selected ? [state.selected.id] : []);
    sel.estimateUsd = null; sel.model = ''; sel.counted = 0;
    renderDialog();
    await updateEstimate();
  }

  function showBar(s) {
    const bar = el('rcProgress');
    const total = s.total || 0, current = s.current || 0;
    const failed = s.failed?.length ? uiText('rcFailed', { n: s.failed.length, reasons: [...new Set(s.failed.map(f => f.reason))].join('; ') }) : '';
    clearTimeout(sel.hideTimer);
    bar.hidden = false;
    el('rcProgressFill').style.width = total ? (100 * current / total) + '%' : '0%';
    el('rcProgressText').textContent = uiText('rcProgress', { current, total, ok: s.ok || 0, ocr: s.ocr_ran || 0, failed, state: s.state });
    el('reclassifyStop').hidden = s.state !== 'running';
  }

  function startPolling() {
    if (sel.poll) return;
    sel.poll = setInterval(pollStatus, 1500);
    pollStatus();
  }

  async function pollStatus() {
    let s;
    try { s = (await (await fetch('/api/status')).json()).reclassify; } catch (e) { return; }
    if (!s || s.state === 'idle') return;
    showBar(s);
    sel.running = s.state === 'running';
    if (sel.running) return;
    // Run finished (complete, cancelled or error): stop polling, refresh the list, keep the final state briefly.
    clearInterval(sel.poll); sel.poll = null;
    refresh();
    sel.hideTimer = setTimeout(() => { el('rcProgress').hidden = true; }, 10000);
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
  el('reclassifyRun').onclick = run;
  el('reclassifyStop').onclick = () => fetch('/api/reclassify/stop', { method: 'POST' });
  el('reclassifyCancel').onclick = () => el('reclassifyDialog').close();
  el('reclassifyClose').onclick = () => el('reclassifyDialog').close();

  // Resume the bar only if a run is already in progress when the page loads.
  (async () => {
    try {
      const s = (await (await fetch('/api/status')).json()).reclassify;
      if (s?.state === 'running') { sel.running = true; showBar(s); startPolling(); }
    } catch (e) { /* status unavailable: the bar stays hidden until a run starts */ }
  })();
})();
