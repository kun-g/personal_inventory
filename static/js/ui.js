// DOM helpers, icons, toasts and history-backed layers (sheets close with the browser back gesture).

export function h(tag, props, ...children) {
  const [name, ...tokens] = tag.split(/(?=[.#])/);
  const el = document.createElement(/^[.#]/.test(name) ? 'div' : name || 'div');
  if (/^[.#]/.test(name)) tokens.unshift(name);
  const classes = [];
  for (const t of tokens) { if (t[0] === '#') el.id = t.slice(1); else classes.push(t.slice(1)); }
  if (classes.length) el.className = classes.join(' ');
  if (props && (typeof props !== 'object' || props instanceof Node || Array.isArray(props))) { children.unshift(props); props = null; }
  for (const [k, v] of Object.entries(props || {})) {
    if (v === undefined || v === null || v === false) continue;
    if (k === 'on') for (const [ev, fn] of Object.entries(v)) el.addEventListener(ev, fn);
    else if (k === 'class') el.className += (el.className ? ' ' : '') + v;
    else if (k === 'dataset') Object.assign(el.dataset, v);
    else if (k === 'style') Object.assign(el.style, v);
    else if (typeof v === 'boolean') { if (k in el) el[k] = v; else el.setAttribute(k, ''); }
    else if (k === 'value' || k === 'textContent' || typeof v === 'function') el[k] = v;
    else el.setAttribute(k, v);
  }
  append(el, children);
  return el;
}

function append(el, children) {
  for (const c of children.flat(Infinity)) {
    if (c === null || c === undefined || c === false) continue;
    el.append(c instanceof Node ? c : String(c));
  }
}

export function replace(el, ...children) { el.replaceChildren(); append(el, children); return el; }

const ICONS = {
  camera: 'M4 8h3l2-3h6l2 3h3v11H4z M12 17a4 4 0 1 0 0-8 4 4 0 0 0 0 8z',
  image: 'M4 5h16v14H4z M4 16l5-5 4 4 2-2 5 5 M15.5 9.5a1 1 0 1 0 0-.01',
  plus: 'M12 5v14 M5 12h14',
  x: 'M6 6l12 12 M18 6L6 18',
  check: 'M5 12.5l4.5 4.5L19 7.5',
  right: 'M9 6l6 6-6 6',
  left: 'M15 6l-6 6 6 6',
  down: 'M6 9l6 6 6-6',
  search: 'M11 18a7 7 0 1 0 0-14 7 7 0 0 0 0 14z M16.5 16.5L21 21',
  pin: 'M12 21s-7-6.2-7-11.5a7 7 0 0 1 14 0C19 14.8 12 21 12 21z M12 12a2.5 2.5 0 1 0 0-5 2.5 2.5 0 0 0 0 5z',
  inbox: 'M4 13l2.5-7h11L20 13v6H4z M4 13h5l1 2h4l1-2h5',
  grid: 'M4 4h7v7H4z M13 4h7v7h-7z M4 13h7v7H4z M13 13h7v7h-7z',
  tree: 'M5 4h6v5H5z M13 15h6v5h-6z M13 8h6v4h-6z M8 9v8.5h5 M8 10h5',
  offline: 'M3 3l18 18 M8.5 16.5a5 5 0 0 1 7 0 M5 12.5a10 10 0 0 1 5-2.6 M19 12.5a10 10 0 0 0-3.2-2 M12 20h.01',
  spark: 'M12 3l1.8 5.2L19 10l-5.2 1.8L12 17l-1.8-5.2L5 10l5.2-1.8z M18.5 15.5l.8 2.2 2.2.8-2.2.8-.8 2.2-.8-2.2-2.2-.8 2.2-.8z',
  trash: 'M5 7h14 M10 7V4.5h4V7 M7 7l1 13h8l1-13',
  more: 'M6 12h.01 M12 12h.01 M18 12h.01',
  print: 'M7 9V4h10v5 M5 9h14v7h-3v4H8v-4H5z',
  refresh: 'M20 11a8 8 0 1 0-2.3 5.6 M20 4v7h-7',
  merge: 'M6 4v4a4 4 0 0 0 4 4h4 M18 4v4a4 4 0 0 1-4 4 M12 12v8',
  split: 'M12 4v6 M12 10l-6 6v4 M12 10l6 6v4',
  archive: 'M4 5h16v4H4z M5 9v10h14V9 M10 13h4',
  edit: 'M4 20h4L19 9l-4-4L4 16z M13 7l4 4',
  carry: 'M7 3h10v18H7z M11 18h2',
  question: 'M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18z M9.5 9.5a2.5 2.5 0 1 1 3.5 2.3c-.6.3-1 .9-1 1.6v.6 M12 17h.01',
  upload: 'M12 16V4 M7 9l5-5 5 5 M5 20h14',
  history: 'M4 12a8 8 0 1 0 2.3-5.6 M4 4v5h5 M12 8v4l3 2',
  scan: 'M4 8V4h4 M16 4h4v4 M20 16v4h-4 M8 20H4v-4 M7 12h10',
};

export function icon(name, cls = '') {
  const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  svg.setAttribute('viewBox', '0 0 24 24');
  svg.setAttribute('class', `icon ${cls}`.trim());
  svg.setAttribute('aria-hidden', 'true');
  const path = document.createElementNS('http://www.w3.org/2000/svg', 'path');
  path.setAttribute('d', ICONS[name] || '');
  svg.append(path);
  return svg;
}

// ---------- toast (always above layers) ----------
let toastTimer;
export function toast(message, { kind = 'info', action, duration = 3800 } = {}) {
  const host = document.getElementById('toast');
  replace(host, h('span', message), action ? h('button.toast-action', { type: 'button', on: { click: () => { hide(); action.run(); } } }, action.label) : null);
  host.className = `toast show ${kind}`;
  clearTimeout(toastTimer);
  const hide = () => { host.className = 'toast'; };
  toastTimer = setTimeout(hide, action ? duration * 2 : duration);
}

// ---------- layers: sheets and inline expansions share one history stack ----------
const layers = [];
addEventListener('popstate', e => {
  const depth = e.state?.layer || 0;
  while (layers.length > depth) layers.pop().close();
});

export function pushLayer(close) {
  const layer = { close };
  layers.push(layer);
  history.pushState({ ...(history.state || {}), layer: layers.length }, '');
  return layer;
}

export function dismissLayer(layer) {
  const i = layers.indexOf(layer);
  if (i < 0) return;
  if (i === layers.length - 1) history.back();
  else { layers.splice(i, 1); layer.close(); }
}

export function dropAllLayers() {
  while (layers.length) layers.pop().close();
  if (history.state?.layer) history.replaceState({ ...history.state, layer: 0 }, '');
}

export function openSheet({ title, body, footer, className = '', onClose }) {
  const root = document.getElementById('layers');
  const close = h('button.icon-btn.sheet-close', { type: 'button', 'aria-label': '关闭' }, icon('left'));
  const head = h('header.sheet-head', close, h('h2', title));
  const scroller = h('div.sheet-body', body);
  const sheet = h(`section.sheet${className ? '.' + className : ''}`, { role: 'dialog', 'aria-modal': 'true', 'aria-label': title }, head, scroller, footer ? h('footer.sheet-foot', footer) : null);
  const backdrop = h('div.backdrop');
  root.append(backdrop, sheet);
  document.body.classList.add('has-sheet');
  requestAnimationFrame(() => { sheet.classList.add('in'); backdrop.classList.add('in'); });
  const layer = pushLayer(() => {
    sheet.remove(); backdrop.remove();
    if (!root.querySelector('.sheet')) document.body.classList.remove('has-sheet');
    onClose?.();
  });
  close.onclick = () => dismissLayer(layer);
  backdrop.onclick = () => dismissLayer(layer);
  return { sheet, head, body: scroller, close: () => dismissLayer(layer), setTitle: t => { head.querySelector('h2').textContent = t; }, setFooter: f => {
    let foot = sheet.querySelector('.sheet-foot');
    if (!foot) { foot = h('footer.sheet-foot'); sheet.append(foot); }
    replace(foot, f);
  } };
}

export function lightbox(urls, start = 0) {
  let i = start;
  const img = h('img', { alt: '' });
  const counter = h('span.lb-count');
  const show = () => { img.src = urls[i]; counter.textContent = urls.length > 1 ? `${i + 1} / ${urls.length}` : ''; };
  const box = h('div.lightbox', { on: { click: e => { if (e.target === box || e.target === img) layerClose(); } } },
    img, counter,
    urls.length > 1 ? h('button.lb-prev.icon-btn', { type: 'button', 'aria-label': '上一张', on: { click: () => { i = (i + urls.length - 1) % urls.length; show(); } } }, icon('left')) : null,
    urls.length > 1 ? h('button.lb-next.icon-btn', { type: 'button', 'aria-label': '下一张', on: { click: () => { i = (i + 1) % urls.length; show(); } } }, icon('right')) : null,
    h('button.lb-close.icon-btn', { type: 'button', 'aria-label': '关闭', on: { click: () => layerClose() } }, icon('x')));
  let startX = null;
  box.addEventListener('touchstart', e => { startX = e.touches[0].clientX; }, { passive: true });
  box.addEventListener('touchend', e => {
    if (startX === null || urls.length < 2) return;
    const dx = e.changedTouches[0].clientX - startX;
    if (Math.abs(dx) > 50) { i = (i + (dx < 0 ? 1 : urls.length - 1)) % urls.length; show(); }
    startX = null;
  });
  show();
  document.getElementById('layers').append(box);
  const layer = pushLayer(() => box.remove());
  const layerClose = () => dismissLayer(layer);
}

export function field(label, control, extra) {
  return h('label.field', h('span.field-label', label), control, extra);
}

export function segmented(options, value, onChange, { name = '', small = false } = {}) {
  const wrap = h(`div.seg${small ? '.seg-sm' : ''}`, { role: 'radiogroup', 'aria-label': name });
  const render = v => {
    for (const b of wrap.children) b.setAttribute('aria-checked', String(b.dataset.value === v));
  };
  for (const [v, text] of Object.entries(options)) {
    wrap.append(h('button', { type: 'button', role: 'radio', dataset: { value: v }, on: { click: () => { render(v); onChange(v); } } }, text));
  }
  render(value);
  wrap.setValue = render;
  return wrap;
}

export function busy(button, promiseFn) {
  return async (...args) => {
    if (button.disabled) return;
    button.disabled = true;
    button.classList.add('loading');
    try { return await promiseFn(...args); } finally { button.disabled = false; button.classList.remove('loading'); }
  };
}

export function autogrow(textarea) {
  const fit = () => { textarea.style.height = 'auto'; textarea.style.height = `${Math.min(textarea.scrollHeight + 2, 240)}px`; };
  textarea.addEventListener('input', fit);
  requestAnimationFrame(fit);
  return textarea;
}
