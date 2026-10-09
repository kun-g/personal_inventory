/* In-memory location-audit prototype. No network, no inventory writes. */
const LOCATIONS = {
  wardrobe: {
    id: 'wardrobe', name: '卧室衣柜', path: '家里 / 卧室 / 衣柜',
    due: 'overdue', interval: 90, changes: 1, residents: 3,
    items: [
      { id: 'shirt', name: '灰色打底衫', meta: '云灰色 / L · 1 张照片', heldDays: 400 },
      { id: 'jeans', name: '条纹长裤', meta: 'M · 还没有照片', heldDays: 400 },
      { id: 'belt', name: '皮带', meta: '黑色 · 入库 20 天', heldDays: 20 }
    ]
  },
  parts: {
    id: 'parts', name: '元件柜', path: '家里 / 工作室 / 元件柜',
    due: 'overdue', interval: 30, changes: 6, residents: 2,
    items: [
      { id: 'esp', name: 'ESP32-C3', meta: '开发板 · 1 张照片', heldDays: 30 },
      { id: 'wire', name: '杜邦线', meta: '一袋 · 还没有照片', heldDays: 10 }
    ]
  },
  desk: {
    id: 'desk', name: '书桌抽屉', path: '家里 / 书房 / 书桌抽屉',
    due: 'scheduled', interval: 90, changes: 0, residents: 2, wait: '还有 40 天',
    items: [
      { id: 'tape', name: '备用胶带', meta: '1 张照片', heldDays: 200 },
      { id: 'driver', name: '螺丝刀', meta: '十字 · 1 张照片', heldDays: 10 }
    ]
  }
};

const DESTINATIONS = [
  { id: 'desk', name: '书桌抽屉', hint: '家里 / 书房' },
  { id: 'wardrobe', name: '卧室衣柜', hint: '家里 / 卧室' },
  { id: 'parts', name: '元件柜', hint: '家里 / 工作室' },
  { id: 'carry', name: '随身 / 在用', hint: '归到这里之后不再巡检它的在位' }
];

const USAGE = [['often', '常用'], ['sometimes', '偶尔'], ['rare', '很少'], ['unused', '没用过']];
const IDLE_ACTIONS = [['keep', '保留'], ['give', '送人'], ['sell', '卖掉'], ['discard', '丢弃']];

const state = {
  screen: 'home',
  locationId: null,
  index: 0,
  marks: {},
  usage: {},
  idlePick: null,
  extras: [],
  draftName: '',
  draftPhoto: '',
  summary: null,
  findings: [
    { id: 1, name: '条纹长裤', from: '卧室衣柜', fromId: 'wardrobe', note: '格子里没看到', age: 12, needs: false },
    { id: 2, name: '白瓷马克杯', from: '北墙抽屉', fromId: 'home', note: '上次巡检没看到', age: 200, needs: true }
  ],
  audited: {},
  placeId: null,
  destId: 'desk',
  placed: null
};

const app = document.getElementById('app');

function openLocation(id) {
  state.locationId = id;
  state.index = 0;
  state.marks = {};
  state.usage = {};
  state.idlePick = null;
  state.extras = [];
  state.draftName = '';
  state.draftPhoto = '';
  state.summary = null;
  state.screen = 'check';
  render();
}

function currentLocation() {
  return LOCATIONS[state.locationId];
}

function currentItem() {
  const location = currentLocation();
  return location ? location.items[state.index] : null;
}

function markOf(item) {
  return state.marks[item.id] || '';
}

function unresolved(location) {
  return location.items.filter(item => {
    const mark = state.marks[item.id];
    return mark !== 'present' && mark !== 'missing';
  }).length;
}

function usageLabel(code) {
  return (USAGE.find(row => row[0] === code) || [])[1] || '';
}

function setUsage(code) {
  const item = currentItem();
  if (!item) return;
  state.usage[item.id] = state.usage[item.id] === code ? '' : code;
  render();
}

function setMark(result) {
  const item = currentItem();
  if (!item) return;
  state.marks[item.id] = result;
  const location = currentLocation();
  if (result !== 'undecided' && state.index < location.items.length - 1) state.index += 1;
  render();
}

function submitAudit() {
  const location = currentLocation();
  if (!location || unresolved(location)) return;
  const counts = { present: 0, missing: 0, created: 0, pending: 0 };
  location.items.forEach(item => {
    const mark = state.marks[item.id];
    counts[mark] += 1;
    if (mark === 'present') {
      state.findings = state.findings.filter(row => !(row.name === item.name && row.fromId === location.id));
    } else if (!state.findings.some(row => row.name === item.name && row.fromId === location.id)) {
      state.findings.unshift({
        id: Date.now() + counts.missing,
        name: item.name,
        from: location.name,
        fromId: location.id,
        note: '这次巡检没看到',
        age: 0,
        needs: false
      });
    }
  });
  state.extras.forEach(extra => { counts[extra.photo ? 'created' : 'pending'] += 1; });
  const idle = location.items.filter(item => {
    const usage = state.usage[item.id];
    return state.marks[item.id] === 'present' && (usage === 'rare' || usage === 'unused') && item.heldDays >= 90;
  }).map(item => ({
    id: item.id, name: item.name, usage: state.usage[item.id], heldDays: item.heldDays, decision: null
  }));
  state.idlePick = null;
  state.summary = { ...counts, interval: location.interval, name: location.name, idle };
  state.audited[location.id] = true;
  state.screen = 'summary';
  render();
}

function shoot() {
  const canvas = document.createElement('canvas');
  canvas.width = 480;
  canvas.height = 360;
  const pen = canvas.getContext('2d');
  pen.fillStyle = '#e7eddd';
  pen.fillRect(0, 0, 480, 360);
  pen.fillStyle = '#214f3c';
  pen.fillRect(150, 70, 180, 150);
  pen.fillStyle = '#f6f5f0';
  pen.font = '28px sans-serif';
  pen.fillText('实拍', 204, 158);
  state.draftPhoto = canvas.toDataURL('image/jpeg', 0.85);
  render();
}

function addExtra() {
  const name = state.draftName.trim();
  if (!name) return;
  state.extras.push({ name, photo: state.draftPhoto });
  state.draftName = '';
  state.draftPhoto = '';
  render();
}

function confirmIdle() {
  const pick = state.idlePick;
  const summary = state.summary;
  if (!pick || !summary) return;
  const row = summary.idle.find(item => item.id === pick.id);
  if (!row || row.decision) return;
  const label = IDLE_ACTIONS.find(action => action[0] === pick.action)[1];
  row.decision = {
    action: pick.action,
    label,
    note: pick.action === 'keep' ? '状态没变。备注写了「复盘：今天 保留」。' : `已处理。备注写了「处置：${label}」。`
  };
  state.idlePick = null;
  render();
}

function confirmPlace() {
  const finding = state.findings.find(row => row.id === state.placeId);
  const dest = DESTINATIONS.find(row => row.id === state.destId);
  if (!finding || !dest) return;
  state.findings = state.findings.filter(row => row.id !== finding.id);
  state.placed = { name: finding.name, dest: dest.name, carry: dest.id === 'carry' };
  render();
}

function dueLocations() {
  return Object.values(LOCATIONS).filter(location => location.due !== 'scheduled' && !state.audited[location.id]);
}

function render() {
  app.setAttribute('data-screen', state.screen);
  app.innerHTML = screens[state.screen]();
}

const screens = {
  home() {
    const due = dueLocations();
    const old = state.findings.filter(row => row.needs).length;
    const cards = due.map(location => `
      <button class="card" data-open="${location.id}">
        <span class="row"><strong>${location.name}</strong><span class="pill">${location.due === 'overdue' ? '逾期' : '该巡检'}</span></span>
        <p>${location.path} · ${location.residents} 件${location.changes >= 5 ? ` · 30 天内变动 ${location.changes} 次，改为 ${location.interval} 天` : ''}</p>
      </button>`).join('') || '<p class="empty">现在没有到期的位置。</p>';
    const later = Object.values(LOCATIONS).filter(location => !due.includes(location));
    return `
      <header class="top"><p class="eyebrow">有物</p><h1>哪里该巡检了</h1><p class="sub">未定位和随身 / 在用不在这张清单里。</p></header>
      <div class="scroll"><div class="stack">${cards}</div>
        ${later.length ? `<h2>还没到期</h2><div class="stack">${later.map(location => `
          <button class="card" data-open="${location.id}"><strong>${location.name}</strong><p>${state.audited[location.id] ? '刚刚盘过' : location.wait}</p></button>`).join('')}</div>` : ''}
      </div>
      <div class="actions">
        <button class="primary" data-action="scan">扫码打开位置</button>
        <button class="secondary" data-action="findings">待查清单${state.findings.length ? ` · ${state.findings.length}` : ''}${old ? ' · 有超过 180 天的' : ''}</button>
      </div>`;
  },
  scan() {
    return `
      <header class="top"><button class="back" data-action="home">返回</button><p class="eyebrow">扫码</p><h1>对准位置二维码</h1><p class="sub">正式应用里这就是 /?location=位置 id。这里用内存数据模拟。</p></header>
      <div class="scroll"><div class="finder" aria-hidden="true"><div class="qr"></div></div>
        <p class="note">框里是卧室衣柜的标签。</p></div>
      <div class="actions"><button class="primary" data-scan="wardrobe">识别到：卧室衣柜</button></div>`;
  },
  check() {
    const location = currentLocation();
    const item = currentItem();
    const mark = markOf(item);
    const usage = state.usage[item.id] || '';
    const left = unresolved(location);
    const done = location.items.filter(row => state.marks[row.id] === 'present' || state.marks[row.id] === 'missing').length;
    return `
      <header class="top"><button class="back" data-action="home">先离开</button>
        <p class="eyebrow">${location.path}</p><h1>逐件确认</h1>
        <p class="sub">第 ${state.index + 1} / ${location.items.length} 件 · 下次按 ${location.interval} 天</p>
        <div class="progress"><span style="width:${(done / location.items.length) * 100}%"></span></div>
      </header>
      <div class="scroll">
        <p class="item-name">${escapeHtml(item.name)}</p>
        <p class="sub">${item.meta}</p>
        <div class="marks" style="margin-top:16px">
          ${['present', '在', 'missing', '不在', 'undecided', '待定'].reduce((html, token, index, list) => index % 2 ? html : html + `<button class="mark${mark === token ? ' on' : ''}" data-mark="${token}">${list[index + 1]}</button>`, '')}
        </div>
        <p class="sub" style="margin-top:16px">使用频率，可以跳过</p>
        <div class="chips">
          ${USAGE.map(([code, label]) => `<button class="chip${usage === code ? ' on' : ''}" data-usage="${code}">${label}</button>`).join('')}
        </div>
        <div class="stack" style="margin-top:14px">
          ${location.items.map((row, index) => {
            const value = state.marks[row.id];
            const label = value === 'present' ? '在' : value === 'missing' ? '不在' : value === 'undecided' ? '待定' : '还没看';
            const frequency = usageLabel(state.usage[row.id]);
            return `<button class="choice${index === state.index ? ' on' : ''}" data-jump="${index}"><strong>${escapeHtml(row.name)}</strong><p>${label}${frequency ? ` · ${frequency}` : ''}</p></button>`;
          }).join('')}
        </div>
        <p class="note">${left ? `还有 ${left} 件未确认。待定要改成在或不在才能提交。` : '这一格都确认过了。'}</p>
        ${state.extras.length ? `<h2>多出来的</h2><div class="stack">${state.extras.map(extra => `<div class="card"><strong>${escapeHtml(extra.name)}</strong><p>${extra.photo ? '已补拍，提交时登记' : '还没照片，先记待拍照'}</p></div>`).join('')}</div>` : ''}
      </div>
      <div class="actions">
        <button class="secondary" data-action="extra">多出来一件</button>
        <button class="primary" data-action="submit" ${left ? 'disabled' : ''}>提交这次巡检</button>
      </div>`;
  },
  extra() {
    return `
      <header class="top"><button class="back" data-action="check">返回这一格</button><p class="eyebrow">多出来的</p><h1>补拍并登记</h1><p class="sub">有照片才算新的一件。没有照片只留在待拍照。</p></header>
      <div class="scroll">
        <label>名称<input id="extra-name" type="text" maxlength="40" value="${escapeHtml(state.draftName)}" placeholder="例如墙钩"></label>
        ${state.draftPhoto ? `<img class="shot" alt="刚拍的照片" src="${state.draftPhoto}">` : '<div class="finder"><span class="sub">还没拍照</span></div>'}
        ${state.extras.length ? `<h2>这次已经记下</h2><div class="stack">${state.extras.map(extra => `<div class="card"><strong>${escapeHtml(extra.name)}</strong><p>${extra.photo ? '有照片' : '待拍照'}</p></div>`).join('')}</div>` : ''}
      </div>
      <div class="actions">
        <button class="secondary" data-action="shoot">${state.draftPhoto ? '重拍一张' : '拍一张'}</button>
        <button class="primary" data-action="add-extra">加入这次巡检</button>
      </div>`;
  },
  summary() {
    const summary = state.summary;
    const pick = state.idlePick && summary.idle.find(item => item.id === state.idlePick.id && !item.decision);
    const cards = summary.idle.map(item => {
      const chosen = item.decision;
      return `<article class="card">
        <span class="row"><strong>${item.name}</strong><span class="pill">${usageLabel(item.usage)}</span></span>
        <p>入库 ${item.heldDays} 天。常用和偶尔不在这张名单里，入库不满 90 天的也不在。</p>
        ${chosen ? `<p class="banner">${chosen.note}可以撤销。</p><button class="ghost" data-undo="${item.id}">撤销这次处理</button>`
          : `<div class="chips">${IDLE_ACTIONS.map(([action, label]) => `<button class="chip${pick && pick.id === item.id && state.idlePick.action === action ? ' on' : ''}" data-pick="${item.id}:${action}">${label}</button>`).join('')}</div>`}
      </article>`;
    }).join('');
    const confirm = pick ? `<p class="banner">将把${pick.name}${state.idlePick.action === 'keep' ? '保留，状态不变，备注写上「复盘：今天 保留」' : `标成${IDLE_ACTIONS.find(row => row[0] === state.idlePick.action)[1]}，状态改为已处理`}。还没写入。</p>` : '';
    return `
      <header class="top"><p class="eyebrow">${summary.name}</p><h1>这次盘完了</h1><p class="sub">下次巡检：${summary.interval} 天后。没有推送。</p></header>
      <div class="scroll"><div class="stats">
        <div class="stat"><b>${summary.present}</b><span>在</span></div>
        <div class="stat"><b>${summary.missing}</b><span>不在，已进待查</span></div>
        <div class="stat"><b>${summary.created}</b><span>新登记</span></div>
        <div class="stat"><b>${summary.pending}</b><span>待拍照</span></div>
      </div>
      <h2>闲置候选</h2>
      <div class="stack">${cards || '<p class="empty">这一格没有闲置候选。</p>'}</div>
      ${confirm}</div>
      <div class="actions">
        ${pick ? '<button class="primary" data-action="confirm-idle">确认写入</button>' : '<button class="primary" data-action="findings">看待查清单</button>'}
        <button class="secondary" data-action="home">回到待巡检</button>
      </div>`;
  },
  findings() {
    const rows = state.findings.map(row => `
      <article class="card">
        <span class="row"><strong>${row.name}</strong><span class="pill ${row.needs ? '' : 'neutral'}">${row.age} 天</span></span>
        <p>当时在${row.from}。${row.note}</p>
        ${row.needs ? '<p class="banner">已超过 180 天仍未找到。请确认是否处理；不会自动改状态。</p>' : ''}
        <button class="ghost" data-place="${row.id}">找到了，去归位</button>
      </article>`).join('');
    return `
      <header class="top"><button class="back" data-action="home">返回</button><p class="eyebrow">找不到的</p><h1>待查清单</h1><p class="sub">${state.findings.length ? `${state.findings.length} 件还开着` : '没有未关闭的待查'}</p></header>
      <div class="scroll"><div class="stack">${rows || '<p class="empty">待查都关掉了。</p>'}</div></div>`;
  },
  place() {
    const finding = state.findings.find(row => row.id === state.placeId);
    if (state.placed) {
      return `
        <header class="top"><p class="eyebrow">已归位</p><h1>${state.placed.name}</h1><p class="sub">放到了${state.placed.dest}，这件待查已关闭。</p></header>
        <div class="scroll">${state.placed.carry ? '<p class="banner">随身 / 在用之后不再参加在位巡检。</p>' : '<p class="sub">位置和待查是同一次写成的。</p>'}</div>
        <div class="actions"><button class="primary" data-action="findings">回到待查清单</button></div>`;
    }
    if (!finding) return screens.findings();
    return `
      <header class="top"><button class="back" data-action="findings">返回清单</button><p class="eyebrow">找到了</p><h1>${finding.name}</h1><p class="sub">当时记录在${finding.from}。选现在的位置，待查会一起关掉。</p></header>
      <div class="scroll"><div class="stack">${DESTINATIONS.map(dest => `
        <button class="choice${state.destId === dest.id ? ' on' : ''}" data-dest="${dest.id}"><strong>${dest.name}</strong><p>${dest.hint}</p></button>`).join('')}
        <p class="note">未定位不能作为归位处，所以没有这一项。</p></div></div>
      <div class="actions"><button class="primary" data-action="confirm-place">归位并关闭待查</button></div>`;
  }
};

function escapeHtml(value) {
  return value.replace(/[&<>"']/g, character => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[character]));
}

app.addEventListener('click', event => {
  const node = event.target.closest('[data-action], [data-open], [data-scan], [data-mark], [data-usage], [data-pick], [data-undo], [data-place], [data-dest], [data-jump]');
  if (!node || !app.contains(node)) return;
  if (node.dataset.open) return openLocation(node.dataset.open);
  if (node.dataset.scan) return openLocation(node.dataset.scan);
  if (node.dataset.jump) {
    state.index = Number(node.dataset.jump);
    return render();
  }
  if (node.dataset.mark) return setMark(node.dataset.mark);
  if (node.dataset.usage) return setUsage(node.dataset.usage);
  if (node.dataset.pick) {
    const [id, action] = node.dataset.pick.split(':');
    state.idlePick = { id, action };
    return render();
  }
  if (node.dataset.undo) {
    const row = state.summary && state.summary.idle.find(item => item.id === node.dataset.undo);
    if (row) row.decision = null;
    state.idlePick = null;
    return render();
  }
  if (node.dataset.place) {
    state.placeId = Number(node.dataset.place);
    state.placed = null;
    state.destId = 'desk';
    state.screen = 'place';
    return render();
  }
  if (node.dataset.dest) {
    state.destId = node.dataset.dest;
    return render();
  }
  const action = node.dataset.action;
  if (action === 'home') state.screen = 'home';
  else if (action === 'scan') state.screen = 'scan';
  else if (action === 'findings') { state.placed = null; state.screen = 'findings'; }
  else if (action === 'check') state.screen = 'check';
  else if (action === 'extra') state.screen = 'extra';
  else if (action === 'shoot') return shoot();
  else if (action === 'add-extra') return addExtra();
  else if (action === 'submit') return submitAudit();
  else if (action === 'confirm-idle') return confirmIdle();
  else if (action === 'confirm-place') return confirmPlace();
  render();
});

app.addEventListener('input', event => {
  if (event.target.id === 'extra-name') state.draftName = event.target.value;
});

const requested = new URLSearchParams(location.search).get('location');
if (requested && LOCATIONS[requested]) openLocation(requested);
else render();
