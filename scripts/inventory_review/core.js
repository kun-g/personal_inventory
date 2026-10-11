/* Shared, deterministic annotation/overlay logic. No inventory writes. */
(function (root) {
  'use strict'
  const fields = ['choice', 'target_item_id', 'name', 'model', 'category', 'location_id', 'precision', 'quantity', 'unit', 'notes', 'boxes']
  const clone = value => JSON.parse(JSON.stringify(value))
  function wireAnswer(row = {}) {
    const result = Object.fromEntries(fields.filter(k => k !== 'boxes').map(k => [k, row[k] ?? (k === 'quantity' ? null : k === 'precision' ? 'unknown' : '')]))
    if (row.boxes !== undefined) result.boxes = clone(row.boxes)
    return result
  }
  function blankAnswer(candidate = {}) {
    return wireAnswer({choice: candidate.inventory_state === 'already_updated' ? 'existing' : '', target_item_id: candidate.inventory_state === 'already_updated' ? candidate.target_item_id : '', name: candidate.name, model: candidate.model, category: candidate.category,
      location_id: candidate.location_id, notes: candidate.notes,
      precision: candidate.precision || 'unknown', quantity: candidate.precision ? candidate.quantity : null, unit: candidate.unit})
  }
  function stable(value) {
    if (Array.isArray(value)) return '[' + value.map(stable).join(',') + ']'
    if (value && typeof value === 'object') return '{' + Object.keys(value).sort().map(k => JSON.stringify(k) + ':' + stable(value[k])).join(',') + '}'
    return JSON.stringify(value)
  }
  const equal = (a, b) => stable(a) === stable(b)
  const sameAnswer = (a, b) => Boolean(a && b) && equal({...wireAnswer(a), boxes: a.boxes || {}}, {...wireAnswer(b), boxes: b.boxes || {}})
  function validBox(box) {
    return Array.isArray(box) && box.length === 4 && box.every(Number.isFinite) &&
      box[0] >= 0 && box[1] >= 0 && box[2] > 0 && box[3] > 0 && box[0] + box[2] <= 1 && box[1] + box[3] <= 1
  }
  const palette = ['#bc3445', '#007c79', '#7654b3', '#ab5c00', '#1765b4', '#a02785', '#4f7610']
  function colorFor(id) {
    let hash = 0
    for (const c of id) hash = (hash * 31 + c.codePointAt(0)) >>> 0
    return palette[hash % palette.length]
  }
  function boxesFor(candidate, answer, photoId) {
    const image = candidate.images?.find(i => i.photo_id === photoId)
    if (!image) return [] // An answer cannot attach a box to another image.
    const boxes = answer?.boxes?.[photoId] ?? image.boxes ?? []
    return Array.isArray(boxes) ? boxes.filter(validBox) : []
  }
  function targetsFor(candidates, answers, photoId, currentId) {
    return candidates.flatMap(c => boxesFor(c, answers[c.review_id], photoId).map((box, index) => ({
      id: c.review_id, number: c.number || c.review_id, name: answers[c.review_id]?.name || c.name,
      box, index, color: colorFor(c.review_id), active: c.review_id === currentId,
    })))
  }
  function flat(document) {
    return {...document.answers, ...Object.fromEntries((document.manual || []).map(r => [r.id, r]))}
  }
  function mergeDrafts(base, local, remote) {
    const b = flat(base), l = flat(local), r = flat(remote), merged = {}, conflicts = []
    for (const id of new Set([...Object.keys(b), ...Object.keys(l), ...Object.keys(r)])) {
      const bv = b[id], lv = l[id], rv = r[id]
      if (equal(lv, bv)) { if (rv) merged[id] = clone(rv); continue }
      if (equal(rv, bv) || equal(lv, rv)) { if (lv) merged[id] = clone(lv); continue }
      if (!lv || !rv) {
        merged[id] = clone(lv || rv)
        conflicts.push({id, field: '*', local: lv, remote: rv})
        continue
      }
      merged[id] = {}
      for (const field of new Set([...Object.keys(bv || {}), ...Object.keys(lv), ...Object.keys(rv)])) {
        const before = bv?.[field], left = lv[field], right = rv[field]
        const value = equal(left, before) ? right : left
        if (value !== undefined) merged[id][field] = clone(value)
        if (!equal(left, before) && !equal(right, before) && !equal(left, right)) conflicts.push({id, field, local: left, remote: right})
      }
    }
    return {answers: Object.fromEntries(Object.entries(merged).filter(([, r]) => !r.id)),
      manual: Object.values(merged).filter(r => r.id), conflicts}
  }
  function finishSave(current, submitted, response) {
    // Compare content, not timing: edits made while fetch was pending survive.
    const unchanged = equal(current.answers, submitted.answers) && equal(current.manual, submitted.manual) &&
      equal(current.boxInputs, submitted.boxInputs) && equal(current.mergeConflicts, submitted.mergeConflicts) && equal(current.mergeSession, submitted.mergeSession)
    return {answers: clone(unchanged ? response.answers : current.answers),
      manual: clone(unchanged ? response.manual : current.manual), dirty: !unchanged,
      revision: response.revision, savedAt: response.saved_at, base: clone(response)}
  }
  function mergedChangesIncluded(before, merged, saved) {
    const normalize = document => Object.fromEntries(Object.entries(flat(document)).map(([id, row]) =>
      [id, {...wireAnswer(row), ...(row.id ? {id: row.id, region: row.region || '', parent_review_id: row.parent_review_id || ''} : {})}]))
    const b = normalize(before), m = normalize(merged), s = normalize(saved)
    for (const id of new Set([...Object.keys(b), ...Object.keys(m)])) {
      if (equal(b[id], m[id])) continue
      if (!m[id]) { if (s[id]) return false; continue }
      if (!s[id]) return false
      for (const field of new Set([...Object.keys(b[id] || {}), ...Object.keys(m[id])])) {
        if (!equal(b[id]?.[field], m[id][field]) && !equal(m[id][field], s[id][field])) return false
      }
    }
    return true
  }
  const api = {fields, clone, wireAnswer, blankAnswer, sameAnswer, equal, validBox, colorFor, boxesFor, targetsFor, mergeDrafts, finishSave, mergedChangesIncluded}
  if (typeof module !== 'undefined') module.exports = api
  else root.ReviewCore = api
})(typeof globalThis !== 'undefined' ? globalThis : this)
