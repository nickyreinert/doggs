// "Neu klassifizieren": choose a subset of documents, see count and cost estimate, confirm, then run Claude only for them.
// Filtering and id validation happen on the server (/api/reclassify/*); this file only holds the selection.
(() => {
  const el = id => document.getElementById(id);
  const sel = { ids: [], chosen: new Set(), estimateUsd: null, estimateTokens: null, model: '', confirming: false, running: false, timer: null, poll: null };
  const fmtUsd = v => v == null ? 'unbekannt' : (v < 0.01 && v > 0 ? '< 0,01' : v.toFixed(2).replace('.', ',')) + ' USD';
  const headers = { 'Content-Type': 'application/json' };

  function filterQuery() {
    const p = new URLSearchParams();
    if (state.q) p.set('q', state.q);
    if (state.categories.size) p.set('categories', [...state.categories].join(','));
    if (state.types.size) p.set('types', [...state.types].join(','));
    if (state.tags.size) p.set('tokens', [...state.tags].join(','));
    p.set('years', el('reclassifyYears').value);
    return p;
  }

  function render() {
    const total = sel.ids.length, n = sel.chosen.size, all = el('reclassifyAll');
    all.checked = total > 0 && n === total; all.indeterminate = n > 0 && n < total; all.disabled = !total || sel.running;
    el('reclassifyAllLabel').textContent = total ? `Alle ${total} Dokumente auswählen` : 'Keine Dokumente gefunden';
    el('reclassifySummary').textContent = n ? `${n} Dokumente ausgewählt · geschätzte Kosten höchstens ${fmtUsd(sel.estimateUsd)}${sel.model ? ` (Modell ${sel.model})` : ''}${sel.remaining == null ? '' : ` · Rest-Budget heute ca. ${Number(sel.remaining).toFixed(2)} EUR (lokale Schätzung, die Claude-CLI zeigt das echte Kontingent nicht an)`}` : '';
    el('reclassifyRun').disabled = !n || sel.running;
    el('reclassifyRun').textContent = sel.confirming ? 'Ja, jetzt starten' : 'Neu klassifizieren';
    const confirm = el('reclassifyConfirmText');
    confirm.hidden = !sel.confirming;
    confirm.textContent = `${n} Dokumente jetzt mit Claude neu klassifizieren? Geschätzte Kosten höchstens ${fmtUsd(sel.estimateUsd)}. Das lokale Tagesbudget gilt nur für automatische Läufe; diese manuelle Aktion läuft zu jeder Zeit. Originaldateien werden nicht gelöscht; schlägt ein Dokument fehl, bleiben seine alten Ergebnisse erhalten.`;
    el('reclassifyStop').hidden = !sel.running;
    el('reclassifyCancel').textContent = sel.confirming ? 'Zurück' : 'Schließen';
    document.querySelectorAll('#reclassifyList input').forEach(box => { box.checked = sel.chosen.has(box.dataset.id); box.disabled = sel.running; });
  }

  async function updateEstimate() {
    const ids = [...sel.chosen];
    if (!ids.length) { sel.estimateUsd = null; render(); return; }
    try {
      const d = await (await fetch('/api/reclassify/estimate', { method: 'POST', headers, body: JSON.stringify({ ids }) })).json();
      sel.estimateUsd = d.estimate?.usd ?? null; sel.model = d.estimate?.model || ''; sel.remaining = d.estimate?.budget?.remaining_eur ?? null;
    } catch (e) { sel.estimateUsd = null; }
    render();
  }

  function changed() {
    sel.confirming = false; render();
    clearTimeout(sel.timer); sel.timer = setTimeout(updateEstimate, 250);
  }

  async function load() {
    el('reclassifyProgress').textContent = 'Suche …';
    const d = await (await fetch('/api/reclassify/candidates?' + filterQuery())).json();
    sel.ids = d.ids; sel.chosen = new Set(); sel.confirming = false; sel.estimateUsd = null; sel.model = d.estimate?.model || '';
    const list = el('reclassifyList'); list.textContent = '';
    for (const item of d.items) {
      const li = document.createElement('li'), label = document.createElement('label'), box = document.createElement('input');
      box.type = 'checkbox'; box.dataset.id = item.id;
      box.onchange = () => { box.checked ? sel.chosen.add(item.id) : sel.chosen.delete(item.id); changed(); };
      label.append(box, ` ${item.year} · ${item.name} `);
      const cat = document.createElement('span'); cat.className = 'meta'; cat.textContent = item.category || ''; label.append(cat);
      li.append(label); list.append(li);
    }
    const more = el('reclassifyMore');
    more.hidden = d.total <= d.items.length;
    more.textContent = `Es werden ${d.items.length} von ${d.total} Dokumenten aufgelistet; „Alle auswählen“ gilt für alle ${d.total}.`;
    el('reclassifyProgress').textContent = d.running ? 'Es läuft bereits eine Neuklassifizierung.' : '';
    render();
  }

  async function pollStatus() {
    const s = (await (await fetch('/api/status')).json()).reclassify;
    if (!s) return;
    sel.running = s.state === 'running';
    const failed = s.failed?.length ? ` · ${s.failed.length} übersprungen (alte Ergebnisse bleiben): ${[...new Set(s.failed.map(f => f.reason))].join('; ')}` : '';
    if (s.state !== 'idle') el('reclassifyProgress').textContent = `${s.current} / ${s.total} verarbeitet, ${s.ok} aktualisiert${s.ocr_ran ? ` · bei ${s.ocr_ran} Dokument(en) ohne gespeicherten Text lief einmalig OCR` : ''}${failed}${s.state === 'complete' ? ' · fertig' : s.state === 'cancelled' ? ' · gestoppt' : ''}`;
    if (!sel.running) { clearInterval(sel.poll); sel.poll = null; if (s.state !== 'idle') refresh(); }
    render();
  }

  async function run() {
    if (!sel.confirming) { sel.confirming = true; render(); return; }
    const ids = [...sel.chosen];
    const r = await fetch('/api/reclassify', { method: 'POST', headers, body: JSON.stringify({ ids, confirm: true, expected_count: ids.length }) });
    const d = await r.json().catch(() => ({}));
    sel.confirming = false;
    if (!r.ok || !d.started) { el('reclassifyProgress').textContent = d.message || 'Konnte nicht gestartet werden.'; render(); return; }
    sel.running = true; render();
    sel.poll = setInterval(pollStatus, 1500); pollStatus();
  }

  el('reclassifyButton').onclick = () => {
    el('reclassifyYears').value = [...state.years].join(', ');
    el('reclassifyDialog').showModal(); load();
  };
  el('reclassifyYears').onchange = load;
  document.querySelectorAll('[data-year-preset]').forEach(b => b.onclick = () => { el('reclassifyYears').value = b.dataset.yearPreset; load(); });
  el('reclassifyAll').onchange = e => { sel.chosen = e.target.checked ? new Set(sel.ids) : new Set(); changed(); };
  el('reclassifyRun').onclick = run;
  el('reclassifyStop').onclick = () => fetch('/api/reclassify/stop', { method: 'POST' });
  el('reclassifyCancel').onclick = () => { if (sel.confirming) { sel.confirming = false; render(); } else el('reclassifyDialog').close(); };
  el('reclassifyClose').onclick = () => el('reclassifyDialog').close();
})();
