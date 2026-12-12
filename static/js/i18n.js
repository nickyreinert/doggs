// All UI strings that JavaScript builds at runtime live here (the UI is English only; document content such as titles,
// categories and tags stays in its original language). Static labels and tooltips are in templates/index.html.
// A value is a string or a function of the parameters; use t('key', params).
(function () {
const UI = {
  // List and drag and drop
  dupeBadgeTip: ({ total, dupes }) => `${total} copies of this document (${dupes} ${dupes > 1 ? 'duplicates' : 'duplicate'}). Click to compare them.`,
  fileTip: ({ title, name }) => `${title}\nFile: ${name}`,
  fileMetaTip: ({ name }) => 'File: ' + name,
  tagActionsLabel: ({ tag }) => 'Actions for ' + tag,
  tagAlreadyOnDocument: 'Already on this document',
  tagAddToMany: ({ tag, n }) => `Add ${tag} to ${n} documents`,
  tagAddToOne: ({ tag }) => `Add ${tag} to this document`,
  tagFilterDocuments: ({ tag }) => 'Filter documents by ' + tag,
  tagRemoveFromDocument: ({ tag }) => 'Remove ' + tag + ' from this document',
  tagUndoRename: 'Undo this rename',
  duplicateYearTip: 'Duplicates are stored together and not sorted by year. Edit the original to move it.',
  removeThisDocument: 'Remove this document',
  selectionCount: ({ n, shown, hidden }) => `${n} documents selected` + (hidden > 0 ? ` (${shown} shown, ${hidden} not in the current list)` : ''),
  // Editor
  ocrStartedAll: 'OCR started for all pages; the text is saved automatically.',
  ocrStarted: 'OCR started; the text is saved automatically.',
  ocrStartFailed: 'Could not start OCR.',
  // Footer status
  ollamaItem: ({ role, state }) => `Ollama (${role}): ${state}`,
  ollamaRoleLocalLlm: 'local LLM',
  ollamaRoleSearch: 'search/embeddings',
  ollamaConnected: 'connected',
  ollamaUnavailable: 'unavailable',
  statusUnavailable: 'Status unavailable',
  setupStatusUnavailable: 'Setup status unavailable',
  backendLocalLlm: ({ label, model }) => `${label} ${model} · not counted in the Claude budget`,
  backendLocalTip: 'Classification with the local model. It is not counted in the Claude budget.',
  backendHeuristicTip: 'Classification without Claude, using heuristics only.',
  claudeTip: ({ start, end }) => `Claude status: model, whether automatic runs are allowed, and today's estimated budget. A local estimate from token counts and configured prices; the Claude CLI does not show the real quota. Automatic calls run ${start}-${end} (Europe/Berlin), manual actions at any time.`,
  pipelineCollapse: 'Collapse the pipeline (Ctrl+Space)',
  pipelineExpand: 'Expand the pipeline (Ctrl+Space)',
  pausePipeline: 'Pause pipeline',
  resumePipeline: 'Resume pipeline',
  // Dialogs
  confirmRescanSelected: ({ n }) => `Re-scan ${n} selected document${n === 1 ? '' : 's'}? This runs OCR (first page) and heuristics only and corrects generated filenames in the archive. Claude is NOT called.`,
  confirmRescanAll: ({ n }) => `Re-scan all ${n} documents? This runs OCR (first page) and heuristics only and corrects generated filenames in the archive. Claude is NOT called.`,
  rescanLabelSelected: 'Re-scan selected (no Claude)',
  rescanLabelAll: 'Re-scan all (no Claude)',
  rescanTipSelected: ({ n }) => `Re-scans the ${n} selected document${n === 1 ? '' : 's'} only: quick OCR of the first page and heuristics (date, tags, filename). Does NOT call Claude and causes no Claude cost. (Ctrl+R)`,
  rescanTipAll: 'No documents are selected, so this re-scans the whole archive (all documents): quick OCR of the first page and heuristics (date, tags, filename). Does NOT call Claude and causes no Claude cost. Select documents first to re-scan only those. (Ctrl+R)',
  // Re-classify dialog
  rcAllLabel: ({ total }) => total ? `Select all ${total} documents` : 'No documents found',
  rcSummary: ({ n, cost, model, remaining }) => `${n} documents selected · estimated cost at most ${cost}${model ? ` (model ${model})` : ''}${remaining == null ? '' : ` · remaining budget today about ${remaining} EUR (local estimate; the Claude CLI does not show the real quota)`}`,
  rcRun: 'Re-classify',
  rcRunConfirm: 'Yes, start now',
  rcConfirmText: ({ n, cost }) => `Re-classify ${n} documents with Claude now? Estimated cost at most ${cost}. The local daily budget only applies to automatic runs; this manual action runs at any time. Original files are never deleted; if a document fails, its previous results are kept.`,
  rcBack: 'Back',
  rcClose: 'Close',
  rcSearching: 'Searching …',
  rcMore: ({ shown, total }) => `Showing ${shown} of ${total} documents; “Select all” applies to all ${total}.`,
  rcAlreadyRunning: 'A re-classification is already running.',
  rcFailed: ({ n, reasons }) => ` · ${n} skipped (previous results are kept): ${reasons}`,
  rcProgress: ({ current, total, ok, ocr, failed, state }) => `${current} / ${total} processed, ${ok} updated${ocr ? ` · OCR ran once for ${ocr} document(s) without stored text` : ''}${failed}${state === 'complete' ? ' · done' : state === 'cancelled' ? ' · stopped' : ''}`,
  rcCouldNotStart: 'Could not be started.',
  rcUnknown: 'unknown',
};
window.uiText = (key, params = {}) => { const v = UI[key]; return typeof v === 'function' ? v(params) : v; };
})();
