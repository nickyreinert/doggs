// Small custom tooltip: elements carry data-tip="text" (set with setTip() for dynamic text).
// Shows immediately on mouse hover and keyboard focus, hides on leave, blur, Escape, press and scroll.
// Native title attributes are not used; a leftover title is converted to data-tip on first hover/focus.
(() => {
  const GAP = 10, MARGIN = 8;
  let tip, current = null, seq = 0;

  function ensure() {
    if (tip) return tip;
    tip = document.createElement('div');
    tip.id = 'tooltip';
    tip.className = 'tooltip';
    tip.setAttribute('role', 'tooltip');
    tip.hidden = true;
    tip.innerHTML = '<span class="tooltip-text"></span><span class="tooltip-arrow"></span>';
    document.body.append(tip);
    return tip;
  }

  // Tooltip carriers: nearest ancestor with data-tip (or a stray title that is converted).
  function carrier(node) {
    if (!(node instanceof Element)) return null;
    const el = node.closest('[data-tip], [title]');
    if (!el || el.tagName === 'IFRAME') return null;
    if (!el.hasAttribute('data-tip') && el.hasAttribute('title')) {
      el.dataset.tip = el.getAttribute('title');
      el.removeAttribute('title');
    }
    return el.dataset.tip ? el : null;
  }

  function place(el) {
    const box = el.getBoundingClientRect(), t = ensure();
    const w = t.offsetWidth, h = t.offsetHeight;
    const above = box.top - h - GAP >= MARGIN || box.bottom + h + GAP > innerHeight;
    const top = above ? box.top - h - GAP : box.bottom + GAP;
    const center = box.left + box.width / 2;
    const left = Math.max(MARGIN, Math.min(center - w / 2, innerWidth - w - MARGIN));
    t.style.left = left + 'px';
    t.style.top = Math.max(MARGIN, top) + 'px';
    t.style.setProperty('--arrow-x', Math.max(12, Math.min(center - left, w - 12)) + 'px');
    t.classList.toggle('below', !above);
  }

  function show(el) {
    const t = ensure(), text = el.dataset.tip;
    if (!text) return hide();
    const host = el.closest('dialog[open]') || document.body;  // a modal dialog sits above the page, so the tip must live inside it
    if (t.parentNode !== host) host.append(t);
    if (current && current !== el) current.removeAttribute('aria-describedby');
    current = el;
    t.firstChild.textContent = text;
    t.hidden = false;
    t.classList.remove('visible');
    el.setAttribute('aria-describedby', t.id);
    place(el);
    t.classList.add('visible');
  }

  function hide() {
    if (!tip) return;
    tip.hidden = true;
    tip.classList.remove('visible');
    if (current) current.removeAttribute('aria-describedby');
    current = null;
  }

  document.addEventListener('mouseover', e => { const el = carrier(e.target); el ? (el !== current && show(el)) : hide(); });
  document.addEventListener('mouseout', e => { if (current && !current.contains(e.relatedTarget)) hide(); });
  document.addEventListener('focusin', e => { const el = carrier(e.target); el ? show(el) : hide(); });
  document.addEventListener('focusout', hide);
  document.addEventListener('pointerdown', hide, true);
  document.addEventListener('keydown', e => { if (e.key === 'Escape') hide(); }, true);
  document.addEventListener('scroll', hide, true);
  addEventListener('resize', hide);

  // Set or clear the tooltip text of an element from script.
  window.setTip = (el, text) => {
    if (!el) return;
    el.removeAttribute('title');
    if (text) el.dataset.tip = text; else delete el.dataset.tip;
    if (current === el) text ? show(el) : hide();
  };
})();
