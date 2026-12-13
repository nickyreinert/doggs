// "Re-classify": classifies the documents selected in the list (multi-selection, else the open document): count and cost estimate, confirm, then run Claude only for them.
// Id validation happens on the server (/api/reclassify/*); the selection itself lives in app.js (`multi`, `state.selected`).
(() => {
  const el = id => document.getElementById(id);
  const sel = { chosen: new Set(), counted: 0, estimateUsd: null, estimateTokens: null, model: '', confirming: false, running: false, timer: null, poll: null };
  const fmtUsd = v => v == null ? uiText('rcUnknown') : (v < 0.01 && v > 0 ? '< 0.01' : v.toFixed(2)) + ' USD';
  const headers = { 'Content-Type': 'application/json' };

  function render() {
    const n = sel.counted;
    el('reclassifySummary').textContent = n ? uiText('rcSummary', { n, cost: fmtUsd(sel.estimateUsd), model: sel.model, remaining: sel.remaining == null ? null : Number(sel.remaining).toFixed(2) }) : '';
    el('reclassifyRun').disabled = !n || sel.running;
    el('reclassifyRun').textContent = uiText(sel.confirming ? 'rcRunConfirm' : 'rcRun');
    const confirm = el('reclassifyConfirmText');
    confirm.hidden = !sel.confirming;
    confirm.textContent = uiText('rcConfirmText', { n, cost: fmtUsd(sel.estimateUsd) });
    el('reclassifyStop').hidden = !sel.running;
    el('reclassifyCancel').textContent = uiText(sel.confirming ? 'rcBack' : 'rcClose');
  }

  async function updateEstimate() {
    const ids = [...sel.chosen];
    if (!ids.length) { sel.estimateUsd = null; sel.counted = 0; render(); return; }
    try {
      const d = await (await fetch('/api/reclassify/estimate', { method: 'POST', headers, body: JSON.stringify({ ids }) })).json();
      sel.counted = d.count ?? 0;  // ids the server accepts (duplicate copies are dropped); this is what will run
      sel.estimateUsd = d.estimate?.usd ?? null; sel.model = d.estimate?.model || ''; sel.remaining = d.estimate?.budget?.remaining_eur ?? null;
    } catch (e) { sel.estimateUsd = null; sel.counted = 0; }
    render();
  }

  async function load() {
    sel.chosen = new Set(multi.size ? multi : state.selected ? [state.selected.id] : []);
    sel.confirming = false; sel.estimateUsd = null; sel.model = ''; sel.counted = 0;
    el('reclassifyProgress').textContent = '';
    render();
    await updateEstimate();
    el('reclassifyProgress').textContent = sel.running ? uiText('rcAlreadyRunning') : '';
  }

  async function pollStatus() {
    const s = (await (await fetch('/api/status')).json()).reclassify;
    if (!s) return;
    sel.running = s.state === 'running';
    const failed = s.failed?.length ? uiText('rcFailed', { n: s.failed.length, reasons: [...new Set(s.failed.map(f => f.reason))].join('; ') }) : '';
    if (s.state !== 'idle') el('reclassifyProgress').textContent = uiText('rcProgress', { current: s.current, total: s.total, ok: s.ok, ocr: s.ocr_ran, failed, state: s.state });
    if (!sel.running) { clearInterval(sel.poll); sel.poll = null; if (s.state !== 'idle') refresh(); }
    render();
  }

  async function run() {
    if (!sel.confirming) { sel.confirming = true; render(); return; }
    const ids = [...sel.chosen];
    const r = await fetch('/api/reclassify', { method: 'POST', headers, body: JSON.stringify({ ids, confirm: true, expected_count: sel.counted }) });
    const d = await r.json().catch(() => ({}));
    sel.confirming = false;
    if (!r.ok || !d.started) { el('reclassifyProgress').textContent = d.message || uiText('rcCouldNotStart'); render(); return; }
    sel.running = true; render();
    sel.poll = setInterval(pollStatus, 1500); pollStatus();
  }

  el('reclassifyButton').onclick = () => {
    if (!multi.size && !state.selected) { showToast(uiText('rcNothingSelected')); return; }
    el('reclassifyDialog').showModal(); load();
  };
  el('reclassifyRun').onclick = run;
  el('reclassifyStop').onclick = () => fetch('/api/reclassify/stop', { method: 'POST' });
  el('reclassifyCancel').onclick = () => { if (sel.confirming) { sel.confirming = false; render(); } else el('reclassifyDialog').close(); };
  el('reclassifyClose').onclick = () => el('reclassifyDialog').close();
})();
