let REVIEW_ID, LOCAL_KEY, CONFLICT_KEY
const Core = ReviewCore
let saving = false
const CHOICES = [
  ['existing', '已有同一件'],
  ['new', '新物品'],
  ['ignore', '忽略'],
  ['reshoot', '需补拍'],
]
let REGIONS = []
const STATE_LABEL = {
  already_updated: '快照已关联库存，修改后同步原记录',
  unmatched: '快照里没有对应记录',
  possible_match: '疑似已有，等你确认是不是同一件',
  uncertain: '还不能确定，先不要当成新物品',
}

const state = {
  seed: null,
  processing: null,
  answers: {},
  manual: [],
  revision: 0,
  savedAt: null,
  dirty: false,
  expanded: null,
  region: '',
  openOnly: false,
  query: '',
  banner: null,
  undo: null,
  conflict: null,
  conflictArchive: [],
  mergeSession: null,
  pickQuery: '',
  base: {answers: {}, manual: []},
  mergeConflicts: [],
  storageError: false,
  unreadableStores: {},
  boxInputs: {},
}

const app = document.querySelector('#app')
const lightbox = document.querySelector('#lightbox')

function blankAnswer(candidate) { return Core.blankAnswer(candidate || {}) }


function fmtTime(seconds) {
  if (seconds == null || Number.isNaN(Number(seconds))) return ''
  const total = Number(seconds)
  const minutes = Math.floor(total / 60)
  const rest = total - minutes * 60
  const text = rest.toFixed(2).padStart(5, '0')
  return minutes + ':' + text
}

function pendingCandidates() {
  return state.seed.candidates
}

function answerFor(id, candidate) {
  return state.answers[id] || blankAnswer(candidate)
}

function isComplete(row) {
  if (!row || !row.choice) return false
  if (row.choice === 'existing') return Boolean(row.target_item_id)
  if (row.choice === 'new') return Boolean((row.name || '').trim())
  return true
}

function visiblePending() {
  const query = state.query.trim().toLowerCase()
  return pendingCandidates().filter(row => {
    if (state.region && row.region !== state.region) return false
    const answer = answerFor(row.review_id, row)
    if (state.openOnly && !needsAction(row, answer)) return false
    if (!query) return true
    return [row.review_id, row.name, answer.name, answer.model, answer.notes, row.next_check].join(' ').toLowerCase().includes(query)
  }).concat(visibleManual(query))
}

function visibleManual(query) {
  return state.manual.filter(row => {
    if (state.region && row.region !== state.region) return false
    if (state.openOnly && !needsAction({review_id: row.id}, row)) return false
    if (!query) return true
    return [row.id, row.name, row.model, row.notes].join(' ').toLowerCase().includes(query)
  }).map(row => ({ ...row, review_id: row.id, manual: true, inventory_state: 'unmatched', number: row.id, images: manualImages(row), timestamps_seconds: [], next_check: '手动补充' }))
}

function progress() {
  const rows = pendingCandidates().map(row => answerFor(row.review_id, row)).concat(state.manual)
  const done = rows.filter(isComplete).length
  return { done, total: rows.length }
}

function itemById(id) {
  return state.seed.inventory.find(row => row.id === id)
}

function itemsByName(name) {
  return state.seed.inventory.filter(row => row.name === name)
}

function locationPath(id) {
  const row = state.seed.locations.find(item => item.id === id)
  return row ? row.path : ''
}

function writeStore(key, value) {
  if (Object.keys(state.unreadableStores).length) return false
  try { localStorage.setItem(key, JSON.stringify(value)); return true }
  catch { state.storageError = true; setBanner('bad', '本机草稿存储不可用，请立即保存或下载 JSON 后再关闭页面。'); return false }
}

function persistLocal() {
  writeStore(LOCAL_KEY, {base_revision: state.revision, dirty: state.dirty,
    answers: state.answers, manual: state.manual, base: state.base, mergeConflicts: state.mergeConflicts, mergeSession: state.mergeSession, boxInputs: state.boxInputs})
}

function markDirty() {
  state.dirty = true
  persistLocal()
  const button = document.querySelector('#save')
  if (button && !saving) button.textContent = '保存核对 · 有修改'
  const status = document.querySelector('#review-status')
  const { done, total } = progress()
  if (status) {
    status.textContent = done === total && total > 0 ? '核对完成，有修改尚未保存' : '核对中，有修改尚未保存'
    status.className = 'muted'
  }

}

function clone(value) {
  return JSON.parse(JSON.stringify(value))
}

function readStore(key) {
  let raw
  try {
    raw = localStorage.getItem(key)
    if (!raw) return null
    const parsed = JSON.parse(raw)
    if (!parsed || typeof parsed !== 'object') throw Error('格式无效')
    return parsed
  } catch {
    state.storageError = true
    state.unreadableStores[key] = raw ?? '存储不可读取'
    return null
  }
}

function choiceLabel(choice) {
  return CHOICES.find(item => item[0] === choice)?.[1] || ''
}

function summaryText() {
  const lines = [state.seed.title, '修订 ' + state.revision, '核对标注；实际库存状态见处理回执。', '']
  for (const candidate of pendingCandidates()) {
    const row = state.answers[candidate.review_id]
    if (!row || !row.choice) continue
    const label = CHOICES.find(item => item[0] === row.choice)?.[1] || row.choice
    const target = itemById(row.target_item_id)
    lines.push([candidate.review_id, candidate.region, label, row.name || candidate.name, target ? '→ ' + target.name : '', row.notes].filter(Boolean).join(' · '))
  }
  for (const row of state.manual) {
    const label = CHOICES.find(item => item[0] === row.choice)?.[1] || '未选'
    lines.push([row.id, row.region, '补充', label, row.name, row.notes].filter(Boolean).join(' · '))
  }
  if (lines.length === 4) lines.push('还没有作答。')
  return lines.join('\n')
}

function wireAnswer(row) { return Core.wireAnswer(row) }

function downloadDraft() {
  const blob = new Blob([JSON.stringify({
    schema_version: 2,
    review_id: REVIEW_ID,
    revision: state.revision,
    scope: '页面上的草稿，不一定已经写入 answers.json',
    answers: state.answers,
    manual: state.manual,
    boxInputs: state.boxInputs,
    unreadableStores: state.unreadableStores,
    conflict: state.conflict,
    conflictArchive: state.conflictArchive,
    mergeSession: state.mergeSession,
    mergeConflicts: state.mergeConflicts,
  }, null, 2)], { type: 'application/json' })
  const link = document.createElement('a')
  link.href = URL.createObjectURL(blob)
  link.download = 'inventory-review-draft.json'
  link.click()
  URL.revokeObjectURL(link.href)
  setBanner('ok', '已开始下载当前草稿。助理读取的是「保存核对结果」写入的 answers.json。')
}

async function copySummary() {
  const text = summaryText()
  const box = document.querySelector('#summary')
  box.value = text
  box.hidden = false
  try {
    await navigator.clipboard.writeText(text)
    setBanner('ok', '核对摘要已复制。')
  } catch {
    setBanner('bad', '复制失败，摘要已放在下面，可以手动复制。页面上的修改还在。')
  }
}

function setBanner(kind, text) {
  state.banner = { kind, text }
  const node = document.querySelector('#banner')
  if (!node) return
  node.className = 'banner ' + kind
  node.textContent = text
  node.hidden = false
}

function allCandidates() {
  return [...state.seed.candidates, ...state.manual.map(r => ({...r, review_id: r.id, number: r.id, images: manualImages(r)}))]
}
function manualImages(row) {
  return (state.seed.candidates.find(c => c.review_id === row.parent_review_id)?.images || []).map(i => ({...i, boxes: [], box_warning: ''}))
}
function allAnswers() { return {...state.answers, ...Object.fromEntries(state.manual.map(r => [r.id, r]))} }
function splitSource(candidate) {
  return candidate.parent_review_id ? '从 ' + candidate.parent_review_id + ' 拆出' : ''
}
function imageHtml(candidate, image, interactive = true) {
  const targets = Core.targetsFor(allCandidates(), allAnswers(), image.photo_id, candidate.review_id)
  const current = targets.filter(t => t.active)
  const tags = targets.sort((a,b) => Number(a.active) - Number(b.active)).map(t => {
    const [x,y,w,h] = t.box.map(v => v * 100)
    const style = `left:${x}%;top:${y}%;width:${w}%;height:${h}%;--box-color:${t.color}`
    const attrs = interactive ? `data-target-candidate="${escapeAttr(t.id)}"` : ''
    return `<${interactive ? 'button type="button"' : 'span'} class="bbox ${t.active ? 'active' : 'other'}" style="${style}" ${attrs} aria-label="${escapeAttr(t.number + ' ' + t.name)}"><span>${escapeHtml(t.number)} ${escapeHtml(t.name)}</span></${interactive ? 'button' : 'span'}>`
  }).join('')
  const warning = !current.length ? (image.box_warning || '无定位框') : ''
  return `<span class="image-stage"><img src="${escapeAttr(image.url)}" alt="${escapeAttr(candidate.name)}">${tags}</span>${warning ? `<span class="no-box">${escapeHtml(warning)}</span>` : ''}`
}
function openImage(url, seconds, candidateId, photoId) {
  const candidate = allCandidates().find(c => c.review_id === candidateId)
  const image = candidate?.images.find(i => i.photo_id === photoId)
  lightbox.querySelector('#lightbox-image').innerHTML = candidate && image ? imageHtml(candidate, image) : `<img src="${escapeAttr(url)}" alt="库存照片">`
  lightbox.querySelector('#lightbox-time').textContent = candidate ? `${candidate.number || candidate.review_id} · ${answerFor(candidateId, candidate).name} · ${seconds == null ? '' : fmtTime(seconds)}` : ''
  const legend = lightbox.querySelector('#lightbox-legend')
  legend.innerHTML = candidate && image ? legendHtml(image.photo_id, candidateId) : ''
  bindTargets(lightbox, true)
  if (!lightbox.open) lightbox.showModal()
}
function legendHtml(photoId, currentId) {
  return allCandidates().filter(c => c.images.some(i => i.photo_id === photoId)).map(c => `<button type="button" data-target-candidate="${escapeAttr(c.review_id)}" aria-pressed="${c.review_id === currentId}" style="--box-color:${Core.colorFor(c.review_id)}">${escapeHtml(c.number || c.review_id)} · ${escapeHtml(allAnswers()[c.review_id]?.name || c.name)}${Core.boxesFor(c, allAnswers()[c.review_id], photoId).length ? '' : '（无定位）'}</button>`).join('')
}
function bindTargets(root, inLightbox = false) {
  root.querySelectorAll('[data-target-candidate]').forEach(button => button.addEventListener('click', () => {
    const id = button.dataset.targetCandidate
    state.expanded = id
    state.query = ''; state.region = ''; state.openOnly = false
    render()
    if (inLightbox) lightbox.close()
    document.querySelector(`[data-id="${CSS.escape(id)}"]`)?.scrollIntoView({block: 'nearest'})
  }))
}

function suggestions(candidate) {
  if (candidate.target_item_id) {
    const item = itemById(candidate.target_item_id)
    return item ? [item] : []
  }
  const names = candidate.possible_existing || []
  return names.flatMap(itemsByName)
}


function sameAnswer(a, b) { return Core.sameAnswer(a, b) }
function processingFor(id) {
  return state.processing?.entries?.find(row => row.review_id === id) || null
}
const receiptLabels = {created: '已入库', existing: '已核实已有', ignored: '已处理忽略', reshoot: '待补拍', split_pending: '拆分待确认', failed: '处理失败'}
function needsAction(candidate, answer) {
  if (answer.choice === 'reshoot') return true
  const entry = processingFor(candidate.review_id)
  if (entry) return !sameAnswer(answer, entry.source) || ['reshoot', 'split_pending', 'failed'].includes(entry.kind)
  if (candidate.inventory_state === 'already_updated' && !state.answers[candidate.review_id]) return false
  return !isComplete(answer) || ['new', 'existing'].includes(answer.choice)
}
function processingHtml(candidate, answer) {
  const entry = processingFor(candidate.review_id)
  if (!entry) return candidate.inventory_state === 'already_updated' ? '<p class="processing-note">快照已关联库存 · 后续修改同步原记录</p>' : ''
  const changed = !sameAnswer(answer, entry.source)
  const detail = entry.item_id ? ` · 库存 ${entry.item_id}` : ''
  return `<p class="processing-note ${changed ? 'changed' : ''}">${escapeHtml(receiptLabels[entry.kind] + detail)}${changed ? ' · 标注已变更，待同步' : ''}</p>`
}
function processingSummaryHtml() {
  const p = state.processing
  if (!p?.round_count) return ''
  const actual = p.inventory_results || []
  return `<details id="processing-summary"><summary>实际库存回执 ${actual.length} 项</summary>
    <div class="receipt-list">${actual.map(row => `<div><strong>${escapeHtml(row.name || row.review_id)}</strong> · ${escapeHtml(receiptLabels[row.kind])}<small>${escapeHtml(row.review_id)} → ${escapeHtml(row.item_id)}</small></div>`).join('') || '暂无实际库存处理结果'}</div></details>`
}
function conflictHtml() {
  return state.mergeConflicts.map((c, index) => `<div class="merge-conflict">${escapeHtml(c.id)} · ${escapeHtml(c.field)} 有两份修改
    <pre>本机：${escapeHtml(JSON.stringify(c.local))}\n服务器：${escapeHtml(JSON.stringify(c.remote))}</pre>
    <button data-resolve="${index}" data-side="local">采用本机此字段</button><button data-resolve="${index}" data-side="remote">采用服务器此字段</button></div>`).join('')
}
function render() {
  REGIONS = [...new Set([...state.seed.candidates, ...state.manual].map(r => r.region).filter(Boolean))]
  const { done, total } = progress()
  const pending = visiblePending()
  app.innerHTML = `<header>
    <div class="heading"><h1>${escapeHtml(state.seed.title)}</h1><span class="progress">已作答 ${done}/${total} 项</span>
      <button class="primary" id="save" ${saving ? 'disabled' : ''}>保存核对${state.dirty ? ' · 有修改' : ''}</button><button id="undo" ${state.undo ? '' : 'disabled'}>撤销</button></div>
    <div id="review-status" class="muted">${state.dirty ? '有未保存标注' : state.revision ? '核对已保存 · 修订 ' + state.revision : '数量与单位可后补'} · 保存后由助理处理入库</div>
    <div id="banner" class="banner" hidden role="status"></div>
    ${state.conflict ? `<div class="banner warn" id="conflict-bar">本机冲突草稿完整保留。<select id="conflict-choice" aria-label="未解决的冲突草稿" ${state.mergeConflicts.length ? 'disabled' : ''}>${unresolvedDrafts().map((draft, index) => `<option value="${escapeAttr(draft.conflict_id)}" ${draft.conflict_id === state.conflict.conflict_id ? 'selected' : ''}>草稿 ${index + 1} · 基于修订 ${draft.base_revision}</option>`).join('')}</select><button id="download-conflict">下载冲突草稿</button><button id="restore-conflict" ${state.mergeConflicts.length ? 'disabled' : ''}>合并草稿</button></div>` : ''}
    ${conflictHtml()}
    <div class="filters"><input id="query" type="search" placeholder="搜索名称、备注、编号" value="${escapeAttr(state.query)}">
    <select id="region"><option value="">全部区域</option>${REGIONS.map(r => `<option value="${escapeAttr(r)}" ${r === state.region ? 'selected' : ''}>${escapeHtml(r)}</option>`).join('')}</select>
    <label><input id="open-only" type="checkbox" ${state.openOnly ? 'checked' : ''}>待处理</label>
    <button id="refresh-receipt">刷新回执</button></div>
    <details class="more"><summary>补充、导出与说明</summary><div class="actions"><button id="download">下载 JSON</button><button id="copy">复制摘要</button><button id="add">补充遗漏项</button><button id="prev">上一项</button><button id="next">下一项</button></div>
    <textarea id="summary" hidden></textarea><div class="notes">${state.seed.comparison_notes.map(escapeHtml).join('\n')}</div></details>
    ${processingSummaryHtml()}
  </header><section id="pending">${pending.map(cardHtml).join('') || '<p class="muted">此筛选下没有条目。</p>'}</section>`
  if (state.banner) setBanner(state.banner.kind, state.banner.text)
  if (state.storageError) setBanner('bad', '本机草稿存储不可用或原草稿损坏，原内容未覆盖，请下载 JSON 保留副本。')
  bind()
}

function uniqueMatch(candidate) {
  if (candidate.target_item_id) {
    const item = itemById(candidate.target_item_id)
    return item || null
  }
  const names = candidate.possible_existing || []
  if (names.length !== 1) return null
  const found = itemsByName(names[0])
  return found.length === 1 ? found[0] : null
}

function actionButton(act, label, id, pressed, target) {
  const targetAttr = target ? ` data-target="${escapeAttr(target)}"` : ''
  return `<button type="button" data-act="${act}" data-id="${escapeAttr(id)}"${targetAttr} aria-pressed="${pressed ? 'true' : 'false'}">${label}</button>`
}

function dispositionText(answer) {
  if (!answer || !answer.choice) return '未选处理'
  if (answer.choice === 'existing') {
    const item = itemById(answer.target_item_id)
    return item ? '已有：' + item.name : '已有：待选择'
  }
  return choiceLabel(answer.choice) || answer.choice
}

function cardHtml(candidate) {
  const answer = candidate.manual ? candidate : answerFor(candidate.review_id, candidate)
  const id = candidate.review_id
  const open = state.expanded === id
  const images = candidate.images || []
  const thumb = images.find(image => image.url)
  const missingCount = images.filter(image => !image.url).length
  const source = splitSource(candidate)
  const complete = isComplete(answer)
  const unique = uniqueMatch(candidate)
  const match = unique
    ? actionButton('confirm', '确认已有', id, answer.choice === 'existing' && answer.target_item_id === unique.id, unique.id) + `<span class="target-name">${escapeHtml(unique.name)}</span>`
    : actionButton('pick', '选择已有', id, answer.choice === 'existing')
  return `<article class="card" data-id="${escapeAttr(id)}" data-choice="${escapeAttr(answer.choice || '')}" data-complete="${complete ? 'yes' : 'no'}">
    <div class="line">
      <button type="button" class="row" data-toggle="${escapeAttr(id)}">
        ${thumb ? `<span class="thumb">${imageHtml(candidate, thumb, false)}</span>` : '<span class="thumb"></span>'}
        <span class="text"><strong><span class="candidate-number" style="background:${Core.colorFor(id)}">${escapeHtml(candidate.number || id)}</span> ${escapeHtml(answer.name || candidate.name || '未命名补充项')}</strong>
          <span class="tag">${escapeHtml(candidate.region || '')}</span>
          ${source ? `<span class="tag">${escapeHtml(source)}</span>` : ''}
          ${missingCount ? `<span class="tag open">${missingCount} 张照片失效</span>` : ''}
          <span class="tag ${complete ? 'done' : 'open'}">${complete ? '已作答' : '未完成'}</span>
          <span class="tag disposition">${escapeHtml(dispositionText(answer))}</span>
          <span class="muted">${escapeHtml(id)}</span>
        </span>
      </button>
      <div class="quick">
        ${actionButton('new', '新物品', id, answer.choice === 'new')}
        ${actionButton('ignore', '忽略', id, answer.choice === 'ignore')}
        ${actionButton('reshoot', '需补拍', id, answer.choice === 'reshoot')}
        ${match}
      </div>
    </div>
    ${processingHtml(candidate, answer)}
    ${open ? bodyHtml(candidate, answer) : ''}
  </article>`
}

function shotHtml(candidate, answer, image, othersAvailable) {
  if (!image.url) {
    const reason = image.unavailable || '照片无法显示'
    const rest = othersAvailable ? '其余照片仍可核对。' : ''
    return `<figure class="shot shot-missing">
      <span class="image-stage image-missing" role="img" aria-label="${escapeAttr(reason)}"><span class="missing-photo">${escapeHtml(image.photo_id)}：${escapeHtml(reason)}</span></span>
      <p class="hint">${escapeHtml(reason)}。${escapeHtml(rest)}</p>
    </figure>`
  }
  return `<figure class="shot">
      ${imageHtml(candidate, image)}
      <div class="legend">${legendHtml(image.photo_id, candidate.review_id)}</div>
      <button type="button" data-zoom="${escapeAttr(image.url)}" data-candidate="${escapeAttr(candidate.review_id)}" data-photo="${escapeAttr(image.photo_id)}" data-seconds="${escapeAttr(image.seconds ?? '')}">放大${image.seconds == null ? '' : ' ' + fmtTime(image.seconds)}</button>
      <details><summary>调整定位框</summary><label>[x,y,w,h] · 0..1 · 多个框用数组
      <textarea data-boxes="${escapeAttr(image.photo_id)}">${escapeHtml(state.boxInputs[candidate.review_id]?.[image.photo_id] ?? JSON.stringify(Core.boxesFor(candidate, answer, image.photo_id)))}</textarea></label>
      <button data-clear-boxes="${escapeAttr(image.photo_id)}">清除本项此图定位</button><small>坐标基于整张显示图；留 [] 表示无定位。编辑后保存核对。</small></details>
    </figure>`
}
function bodyHtml(candidate, answer) {
  const images = candidate.images || []
  const othersAvailable = images.some(image => image.url)
  const shots = images.map(image => shotHtml(candidate, answer, image, othersAvailable && !image.url)).join('')
  const suggested = suggestions(candidate)
  const compare = suggested.map(item => inventoryPanel(item)).join('')
  return `<div class="body">
    <p class="hint">库存现状：${escapeHtml(processingFor(candidate.review_id) ? receiptLabels[processingFor(candidate.review_id).kind] + (processingFor(candidate.review_id).item_id ? ' · 已关联 ' + processingFor(candidate.review_id).item_id : '') : STATE_LABEL[candidate.inventory_state] || '待核对')}</p>
    <p class="hint">${escapeHtml([splitSource(candidate), candidate.manual ? '手动补充' : (candidate.next_check || '')].filter(Boolean).join('。'))} 这一条是核对项，不要把组数当成实物件数。</p>
<div class="shots">${shots || '<p class="hint">无可用来源图：请检查媒体白名单或补充照片。</p>'}</div>
    ${compare ? `<h3>可能对应的库存</h3><div class="compare">${compare}</div>` : ''}
    <div class="choice">${CHOICES.map(([value, label]) => `<label><input type="radio" name="choice-${escapeAttr(candidate.review_id)}" value="${value}" ${answer.choice === value ? 'checked' : ''}> ${label}</label>`).join('')}</div>
    ${answer.choice === 'existing' ? pickerHtml(candidate, answer) : ''}
    ${fieldsHtml(candidate, answer)}
    <div class="actions">
      ${candidate.manual ? '' : '<button type="button" data-split="' + escapeAttr(candidate.review_id) + '">把这一组拆出一条</button>'}
    </div>
  </div>`
}

function inventoryPanel(item) {
  const photos = (item.photos || []).map(url => `<figure><button type="button" data-zoom="${escapeAttr(url)}"><img src="${escapeAttr(url)}" alt="${escapeAttr(item.name)}"></button></figure>`).join('')
  return `<div class="panel"><strong>${escapeHtml(item.name)}</strong>
    <div>型号 ${escapeHtml(item.model || '空')}</div>
    <div>位置 ${escapeHtml(item.location_path || locationPath(item.location_id) || '空')}</div>
    <div>数量 ${escapeHtml(item.precision === 'unknown' || item.quantity == null ? '未知' : item.quantity + (item.unit || ''))}</div>
    <div class="exist-photos">${photos || '<span class="muted">这份快照没有照片</span>'}</div>
  </div>`
}

function pickerHtml(candidate, answer) {
  const query = (state.pickQuery || '').trim().toLowerCase()
  const preferred = new Set(suggestions(candidate).map(item => item.id))
  const items = state.seed.inventory.filter(item => {
    if (!query) return preferred.has(item.id) || preferred.size === 0
    return (item.name + ' ' + (item.model || '')).toLowerCase().includes(query)
  }).slice(0, 12)
  return `<div class="panel"><input id="pick-query" type="search" placeholder="在 ${state.seed.inventory.length} 条快照库存里找" value="${escapeAttr(state.pickQuery || '')}">
    <div class="picker">${items.map(item => `<button type="button" data-pick="${escapeAttr(item.id)}" aria-pressed="${answer.target_item_id === item.id}">${escapeHtml(item.name)} · ${escapeHtml(item.model || '无型号')} · ${escapeHtml(item.location_path || '')}</button>`).join('') || '<p class="muted">没有匹配的库存记录</p>'}</div>
  </div>`
}

function fieldsHtml(candidate, answer) {
  const locations = state.seed.locations.map(row => `<option value="${escapeAttr(row.id)}" ${answer.location_id === row.id ? 'selected' : ''}>${escapeHtml(row.path)}</option>`).join('')
  const quantity = answer.quantity == null ? '' : answer.quantity
  return `<div class="fields two">
    <label>名称<input data-field="name" value="${escapeAttr(answer.name || '')}"></label>
    <label>分类<input data-field="category" value="${escapeAttr(answer.category || '')}"></label>
    <label>型号<input data-field="model" value="${escapeAttr(answer.model || '')}"></label>
    <label>位置<select data-field="location_id"><option value="">未选</option>${locations}</select></label>
    <label>数量精度<select data-field="precision">
      <option value="unknown" ${answer.precision === 'unknown' ? 'selected' : ''}>未知</option>
      <option value="exact" ${answer.precision === 'exact' ? 'selected' : ''}>精确</option>
      <option value="estimate" ${answer.precision === 'estimate' ? 'selected' : ''}>估计</option>
    </select></label>
    <label>数量<input data-field="quantity" inputmode="decimal" ${answer.precision === 'unknown' ? 'disabled' : ''} value="${escapeAttr(quantity)}"></label>
    <label>单位<input data-field="unit" value="${escapeAttr(answer.unit || '')}"></label>
    <label>备注<textarea data-field="notes">${escapeHtml(answer.notes || '')}</textarea></label>
  </div>`
}


function escapeHtml(value) {
  return String(value ?? '').replace(/[&<>"']/g, char => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[char]))
}

function escapeAttr(value) {
  return escapeHtml(value)
}

function currentAnswer(id) {
  const manual = state.manual.find(row => row.id === id)
  if (manual) return manual
  const candidate = state.seed.candidates.find(row => row.review_id === id)
  if (!state.answers[id]) state.answers[id] = blankAnswer(candidate)
  return state.answers[id]
}

function bind() {
  bindTargets(app)
  document.querySelector('#refresh-receipt').addEventListener('click', refreshReceipt)
  app.querySelectorAll('[data-resolve]').forEach(button => button.addEventListener('click', () => {
    const c = state.mergeConflicts[Number(button.dataset.resolve)]
    const value = c[button.dataset.side]
    if (c.field === '*') {
      if (c.id.startsWith('m-')) { state.manual = state.manual.filter(r => r.id !== c.id); if (value) state.manual.push(clone(value)) }
      else if (value) state.answers[c.id] = clone(value)
      else delete state.answers[c.id]
    } else {
      const row = currentAnswer(c.id)
      if (value === undefined) delete row[c.field]; else row[c.field] = clone(value)
    }
    state.mergeConflicts.splice(Number(button.dataset.resolve), 1)
    if (state.mergeSession) {
      state.mergeSession.result = clone({answers: state.answers, manual: state.manual})
      state.mergeSession.ready = state.mergeConflicts.length === 0
    }
    markDirty(); render()
  }))
  app.querySelectorAll('[data-boxes]').forEach(field => field.addEventListener('input', () => {
    if (state.undo?.kind === 'remove-manual') state.undo = null
    let boxes
    const id = state.expanded
    state.boxInputs[id] = {...state.boxInputs[id], [field.dataset.boxes]: field.value}
    markDirty()
    try { boxes = JSON.parse(field.value); if (!Array.isArray(boxes) || !boxes.every(Core.validBox)) throw Error() }
    catch { field.setCustomValidity('请输入有效的归一化框数组'); field.reportValidity(); return }
    field.setCustomValidity('')
    delete state.boxInputs[id][field.dataset.boxes]
    const row = currentAnswer(state.expanded)
    row.boxes = {...row.boxes, [field.dataset.boxes]: boxes}
    markDirty()
  }))
  app.querySelectorAll('[data-clear-boxes]').forEach(button => button.addEventListener('click', () => {
    rememberUndo(state.expanded, ['boxes'])
    const row = currentAnswer(state.expanded)
    row.boxes = {...row.boxes, [button.dataset.clearBoxes]: []}
    if (state.boxInputs[state.expanded]) delete state.boxInputs[state.expanded][button.dataset.clearBoxes]
    markDirty(); render()
  }))
  document.querySelector('#query').addEventListener('input', event => {
    state.query = event.target.value
    const pos = event.target.selectionStart
    render()
    const node = document.querySelector('#query')
    node.focus()
    node.setSelectionRange(pos, pos)
  })
  document.querySelector('#region').addEventListener('change', event => { state.region = event.target.value; render() })
  document.querySelector('#open-only').addEventListener('change', event => { state.openOnly = event.target.checked; render() })
  document.querySelector('#save').addEventListener('click', save)
  document.querySelector('#undo').addEventListener('click', undoLast)
  document.querySelector('#download-conflict')?.addEventListener('click', downloadConflict)
  document.querySelector('#restore-conflict')?.addEventListener('click', restoreConflict)
  document.querySelector('#conflict-choice')?.addEventListener('change', event => {
    state.conflict = unresolvedDrafts().find(draft => draft.conflict_id === event.target.value)
    render()
  })
  document.querySelector('#download').addEventListener('click', downloadDraft)
  document.querySelector('#copy').addEventListener('click', copySummary)
  document.querySelector('#add').addEventListener('click', addManual)
  document.querySelector('#prev').addEventListener('click', () => move(-1))
  document.querySelector('#next').addEventListener('click', () => move(1))
  for (const button of document.querySelectorAll('[data-toggle]')) {
    button.addEventListener('click', () => {
      const id = button.dataset.toggle
      state.expanded = state.expanded === id ? null : id
      render()
    })
  }
  for (const button of document.querySelectorAll('[data-zoom]')) {
    button.addEventListener('click', () => openImage(button.dataset.zoom, button.dataset.seconds == null || button.dataset.seconds === '' ? null : Number(button.dataset.seconds), button.dataset.candidate, button.dataset.photo))
  }
  for (const input of document.querySelectorAll('input[type="radio"]')) {
    input.addEventListener('change', () => {
      rememberUndo(state.expanded, ['choice'])
      currentAnswer(state.expanded).choice = input.value
      markDirty()
      render()
    })
  }
  for (const field of document.querySelectorAll('[data-field]')) {
    field.addEventListener('input', () => updateField(field))
    field.addEventListener('change', () => updateField(field))
  }
  const pickQuery = document.querySelector('#pick-query')
  if (pickQuery) pickQuery.addEventListener('input', event => {
    state.pickQuery = event.target.value
    const pos = event.target.selectionStart
    render()
    const node = document.querySelector('#pick-query')
    if (node) {
      node.focus()
      node.setSelectionRange(pos, pos)
    }
  })
  for (const button of document.querySelectorAll('[data-pick]')) {
    button.addEventListener('click', () => {
      rememberUndo(state.expanded, ['choice', 'target_item_id'])
      const row = currentAnswer(state.expanded)
      row.choice = 'existing'
      row.target_item_id = button.dataset.pick
      markDirty()
      render()
    })
  }
  for (const button of document.querySelectorAll('[data-split]')) {
    button.addEventListener('click', () => split(button.dataset.split))
  }
  for (const button of document.querySelectorAll('[data-act]')) {
    button.addEventListener('click', event => {
      event.preventDefault()
      event.stopPropagation()
      const id = button.dataset.id
      if (button.dataset.act === 'pick') {
        openPicker(id)
        return
      }
      if (button.dataset.act === 'confirm') {
        applyQuick(id, 'existing', button.dataset.target)
        return
      }
      applyQuick(id, button.dataset.act)
    })
  }
}

function rememberUndo(id, keys) {
  const manual = state.manual.find(row => row.id === id)
  const stored = manual || (Object.prototype.hasOwnProperty.call(state.answers, id) ? state.answers[id] : null)
  const baseline = stored || blankAnswer(state.seed.candidates.find(c => c.review_id === id))
  const before = {}
  for (const key of keys) before[key] = baseline[key] !== undefined ? clone(baseline[key]) : undefined
  state.undo = { kind: 'fields', id, before }
}

function undoLast() {
  const entry = state.undo
  if (!entry) return
  state.undo = null
  if (entry.kind === 'remove-manual') {
    state.manual = state.manual.filter(row => row.id !== entry.id)
    if (state.expanded === entry.id) state.expanded = null
  } else if (entry.kind === 'fields') {
    const manual = state.manual.find(row => row.id === entry.id)
    const row = manual || state.answers[entry.id]
    if (row) {
      for (const [key, value] of Object.entries(entry.before)) value === undefined ? delete row[key] : row[key] = value
    }
  }
  markDirty()
  render()
  setBanner('ok', '已撤销上一步的处理方式。后来补上的备注和名称还留着。')
  document.querySelector(`[data-id="${CSS.escape(entry.id)}"]`)?.scrollIntoView({ block: 'nearest' })
}

function applyQuick(id, choice, targetId) {
  const current = state.manual.find(row => row.id === id) || state.answers[id]
  const same = current && current.choice === choice && (!targetId || current.target_item_id === targetId)
  if (same) return
  rememberUndo(id, targetId ? ['choice', 'target_item_id'] : ['choice'])
  const row = currentAnswer(id)
  row.choice = choice
  if (targetId) row.target_item_id = targetId
  markDirty()
  render()
}

function openPicker(id) {
  const current = state.manual.find(row => row.id === id) || state.answers[id]
  if (!current || current.choice !== 'existing') {
    rememberUndo(id, ['choice'])
    currentAnswer(id).choice = 'existing'
    markDirty()
  }
  state.expanded = id
  render()
  document.querySelector(`[data-id="${CSS.escape(id)}"]`)?.scrollIntoView({ block: 'nearest' })
}

function downloadConflict() {
  if (!state.conflict) return
  const blob = new Blob([JSON.stringify({current: state.conflict, archive: state.conflictArchive}, null, 2)], { type: 'application/json' })
  const link = document.createElement('a')
  link.href = URL.createObjectURL(blob)
  link.download = 'inventory-review-conflict.json'
  link.click()
  URL.revokeObjectURL(link.href)
  setBanner('ok', '已开始下载冲突草稿。这份草稿仍留在本机。')
}

function restoreConflict() {
  if (!state.conflict || state.mergeConflicts.length) return
  const before = clone({answers: state.answers, manual: state.manual})
  const merged = Core.mergeDrafts(state.conflict.base || {answers: {}, manual: []}, state.conflict, {answers: state.answers, manual: state.manual})
  state.answers = merged.answers; state.manual = merged.manual; state.mergeConflicts = merged.conflicts; state.boxInputs = {...state.boxInputs, ...state.conflict.boxInputs}
  state.mergeSession = {conflict_id: state.conflict.conflict_id, before,
    result: clone({answers: state.answers, manual: state.manual}), ready: merged.conflicts.length === 0}
  markDirty(); render()
  setBanner('warn', merged.conflicts.length ? '两份修改有冲突，请逐字段选择；两份原草稿仍可下载。' : '已合并草稿，请核对后保存。')
}

function updateField(field) {
  if (state.undo && state.undo.kind === 'remove-manual') state.undo = null
  const row = currentAnswer(state.expanded)
  const key = field.dataset.field
  if (key === 'precision') {
    row.precision = field.value
    if (field.value === 'unknown') {
      row.quantity = null
    }
  } else if (key === 'quantity') {
    row.quantity = field.value.trim() === '' ? null : Number.isFinite(Number(field.value)) ? Number(field.value) : field.value
  } else {
    row[key] = field.value
  }
  markDirty()
  if (key === 'precision') render()
}

function addManual(parent) {
  const id = 'm-' + crypto.randomUUID().replace(/-/g, '').slice(0, 12)
  const region = typeof parent === 'string' ? (state.seed.candidates.find(row => row.review_id === parent)?.region || '补充') : (state.region || '补充')
  state.manual.push({ ...blankAnswer(null), id, region, parent_review_id: typeof parent === 'string' ? parent : '' })
  state.undo = { kind: 'remove-manual', id }
  state.expanded = id
  state.query = ''
  markDirty()
  render()
}

function split(parent) {
  addManual(parent)
}

function move(step) {
  const rows = visiblePending()
  if (!rows.length) return
  const index = rows.findIndex(row => row.review_id === state.expanded)
  const start = index < 0 ? -1 : index
  const next = rows[(start + step + rows.length) % rows.length]
  state.expanded = next.review_id
  render()
  document.querySelector(`[data-id="${CSS.escape(next.review_id)}"]`)?.scrollIntoView({ block: 'nearest' })
}

async function save() {
  if (saving) return
  if (state.mergeConflicts.length) { setBanner('bad', '请先逐字段解决草稿冲突。'); return }
  const invalidBox = Object.entries(state.boxInputs).find(([, photos]) => Object.keys(photos).length)
  if (invalidBox) { state.expanded = invalidBox[0]; state.query = ''; state.region = ''; state.openOnly = false; render(); setBanner('bad', invalidBox[0] + ' 的定位框格式无效，原输入已保留，请修正后保存。'); return }
  const invalid = app.querySelector(':invalid')
  if (invalid) { invalid.reportValidity(); return }
  saving = true
  const payload = {schema_version: 2, review_id: REVIEW_ID, base_revision: state.revision,
    answers: Object.fromEntries(Object.entries(state.answers).map(([id, row]) => [id, wireAnswer(row)])),
    manual: state.manual.map(row => ({...wireAnswer(row), id: row.id, region: row.region, parent_review_id: row.parent_review_id || ''}))}
  const submitted = clone({answers: state.answers, manual: state.manual, boxInputs: state.boxInputs, mergeConflicts: state.mergeConflicts, mergeSession: state.mergeSession})
  document.querySelector('#save').disabled = true
  try {
    const response = await fetch('/api/answers', {method: 'POST', headers: {'Content-Type': 'application/json', 'X-Review-Client': 'inventory-review'}, body: JSON.stringify(payload)})
    const body = await response.json()
    if (response.status === 409) {
      archiveConflict()
      setBanner('bad', '另一处已保存更新，本机输入已保留。载入服务器后可合并两份草稿。')
      const button = document.createElement('button')
      button.textContent = '载入服务器并保留本机草稿'
      button.onclick = () => applyServer(body)
      document.querySelector('#banner').append(button)
      return
    }
    if (!response.ok) {
      if (body.entry_id) {
        state.expanded = body.entry_id; state.region = ''; state.query = ''; state.openOnly = false
        render()
        document.querySelector(`[data-id="${CSS.escape(body.entry_id)}"]`)?.scrollIntoView({block: 'center'})
      }
      setBanner('bad', body.error || '保存失败，草稿保留')
      return
    }
    Object.assign(state, Core.finishSave(state, submitted, body))
    settleConflict(submitted, body)
    persistLocal(); render()
    if (state.storageError) setBanner('bad', '核对已保存到服务器；本机草稿存储异常，原内容未覆盖，请下载 JSON 保留副本。')
    else setBanner('ok', state.dirty ? '提交时的标注已保存；保存期间的新修改仍待保存。' : '核对已保存；实际入库见回执。')
  } catch { setBanner('bad', '保存失败：连接或响应异常，页面草稿保留。') }
  finally { saving = false; const button = document.querySelector('#save'); if (button) button.disabled = false }
}
function unresolvedDrafts() { return state.conflictArchive.filter(draft => draft.resolved_revision === undefined) }
function readConflictArchive() {
  const stored = readStore(CONFLICT_KEY)
  const list = (Array.isArray(stored) ? stored : stored ? [stored] : []).map((draft, index) => ({...draft, conflict_id: draft.conflict_id || 'legacy-' + index}))
  // A second tab may have archived or resolved another draft since this tab loaded.
  state.conflictArchive = [...new Map([...state.conflictArchive, ...list].map(draft => [draft.conflict_id, draft])).values()]
}
function selectConflict() {
  const drafts = unresolvedDrafts()
  state.conflict = drafts.find(draft => draft.conflict_id === state.conflict?.conflict_id) || drafts[0] || null
}
function settleConflict(submitted, saved) {
  const session = submitted.mergeSession
  if (!session?.ready || submitted.mergeConflicts.length || !Core.mergedChangesIncluded(session.before, session.result, saved)) return
  readConflictArchive()
  const archive = clone(state.conflictArchive)
  const draft = archive.find(draft => draft.conflict_id === session.conflict_id)
  if (!draft) return
  draft.resolved_revision = saved.revision
  if (!writeStore(CONFLICT_KEY, archive)) return
  state.conflictArchive = archive
  if (Core.equal(state.mergeSession, session)) state.mergeSession = null
  selectConflict()
}
function archiveConflict() {
  readConflictArchive()
  const draft = clone({base_revision: state.revision, dirty: true, answers: state.answers, manual: state.manual, base: state.base, boxInputs: state.boxInputs})
  if (!unresolvedDrafts().some(({conflict_id, ...content}) => Core.equal(content, draft))) {
    state.conflictArchive.push({...draft, conflict_id: crypto.randomUUID()})
  }
  writeStore(CONFLICT_KEY, state.conflictArchive)
  selectConflict()
}
function applyServer(body) {
  if (state.dirty) archiveConflict()
  adoptSaved(body)
  state.undo = null
  persistLocal(); render()
  setBanner('warn', '服务器标注已载入。本机输入保留在冲突草稿，可合并或下载。')
}
function adoptSaved(saved) {
  state.revision = saved.revision
  state.savedAt = saved.saved_at || null
  state.answers = clone(saved.answers || {})
  state.manual = clone(saved.manual || [])
  state.base = clone(saved)
  state.dirty = false
  state.boxInputs = {}
  state.mergeConflicts = []
  state.mergeSession = null
}
async function refreshReceipt() {
  try {
    const response = await fetch('/api/processing')
    if (!response.ok) throw Error()
    state.processing = await response.json()
    render()
  } catch { setBanner('bad', '回执无法读取，核对标注仍保留。') }
}
async function load() {
  const seedResponse = await fetch('/api/seed')
  if (!seedResponse.ok) throw Error('seed 无法读取')
  state.seed = await seedResponse.json()
  REVIEW_ID = state.seed.review_id
  LOCAL_KEY = 'inventory-review:' + state.seed.storage_id + ':' + REVIEW_ID
  CONFLICT_KEY = LOCAL_KEY + ':conflicts'
  REGIONS = [...new Set(state.seed.candidates.map(c => c.region).filter(Boolean))]
  document.title = state.seed.title
  const local = readStore(LOCAL_KEY)
  readConflictArchive()
  selectConflict()
  const savedResponse = await fetch('/api/answers')
  if (!savedResponse.ok) throw Error('原答案文件无法读取，未覆盖本机草稿')
  const saved = await savedResponse.json()
  if (!Number.isInteger(saved.revision) || !saved.answers || !Array.isArray(saved.manual)) throw Error('答案结构无效')
  try { const response = await fetch('/api/processing'); if (!response.ok) throw Error(); state.processing = await response.json() }
  catch { state.banner = {kind: 'bad', text: '回执读取失败；核对标注仍保留。'} }
  adoptSaved(saved)
  if (local?.dirty && local.base_revision === saved.revision) {
    state.answers = local.answers; state.manual = local.manual; state.base = local.base || state.base
    state.mergeConflicts = local.mergeConflicts || []; state.boxInputs = local.boxInputs || {}; state.dirty = true
    state.mergeSession = local.mergeSession || null
    state.banner = {kind: 'warn', text: '本机未保存草稿已恢复。'}
  } else if (local?.dirty) {
    // Archive before replacing the local recovery slot with server data.
    state.answers = local.answers; state.manual = local.manual; state.base = local.base || {answers: {}, manual: []}; state.revision = local.base_revision; state.boxInputs = local.boxInputs || {}
    archiveConflict(); adoptSaved(saved)
    state.banner = {kind: 'warn', text: '本机旧草稿已保留；可下载或合并，服务器标注未覆盖。'}
  }
  persistLocal(); render()
}
lightbox.querySelector('#lightbox-close').addEventListener('click', () => lightbox.close())
window.addEventListener('beforeunload', event => { if (state.dirty) { event.preventDefault(); event.returnValue = '' } })
load().catch(error => { app.textContent = '核对数据没有加载：' + error.message })
