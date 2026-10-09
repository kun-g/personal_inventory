"use strict";
let reviewBatches = [],
  reviewFilter = "pending",
  reviewFocus = null,
  reviewSaving = false,
  reviewPoll = false,
  reviewTargetBatch = null;
const reviewDirty = new Set(),
  reviewConflicts = new Map();
let reviewTimer,
  reviewSync = Promise.resolve();
const linkedCandidate = (b, r) =>
  !r.saved &&
  r.photos.length &&
  r.photos.every((p) => b.existing_links?.[p]?.length);
const activeFeedback = (b) =>
  (b.feedback || []).find((j) => ["queued", "running"].includes(j.status));
const reviewEditable = (b) =>
  b.status === "ready" && !activeFeedback(b) && !reviewConflicts.has(b.id);
function reviewPending(b) {
  return b.candidates.filter((r) => !r.saved && !linkedCandidate(b, r));
}
function reviewSelected() {
  return reviewBatches.flatMap((b) =>
    reviewPending(b)
      .filter((r) => r.selected && reviewEditable(b))
      .map((r) => ({ b, r })),
  );
}
async function preserveReviewConflict(b) {
  reviewConflicts.set(b.id, structuredClone(b));
  reviewDirty.delete(b.id);
  await store("draft", "readwrite", (s) =>
    s.put(structuredClone(b), "batch-conflict:" + b.id),
  );
  batchMessage("批次已更新，已保留你的填写。关闭核对后可重新打开。");
  renderReviewRecovery();
}
function renderReviewRecovery() {
  const el = $("review-recovery");
  el.classList.toggle("hidden", !reviewConflicts.size);
  el.innerHTML = [...reviewConflicts]
    .map(
      ([id]) =>
        `<p>有一份未提交的填写，与最新版本不同。</p><button class="secondary" data-recover-review="${id}">查看保留的填写</button>`,
    )
    .join("");
  for (const b of el.querySelectorAll("button"))
    b.onclick = () => {
      const draft = reviewConflicts.get(b.dataset.recoverReview);
      $("review-detail").innerHTML =
        `<h3>已保留的填写</h3><label>可复制<textarea readonly rows="12">${escapeHTML(
          draft.candidates
            .filter((r) => !r.saved)
            .map(
              (r) =>
                `${r.name}\n${r.model} · ${r.category}\n${quantityText(r)} · ${pathName(r.location_id)}\n${r.notes}`,
            )
            .join("\n\n"),
        )}</textarea></label><button id="clear-review-conflict" class="secondary">已核对，使用服务器版本</button>`;
      $("review-dialog").showModal();
      $("clear-review-conflict").onclick = async () => {
        await store("draft", "readwrite", (s) => {
          s.delete("batch-conflict:" + draft.id);
          s.delete("batch-review:" + draft.id);
        });
        reviewConflicts.delete(draft.id);
        $("review-dialog").close();
        renderReviewRecovery();
        await loadBatchList();
      };
    };
}
async function loadBatchList() {
  if (reviewSaving) return;
  await reviewSync;
  const rows = await api("/api/batches"),
    next = [];
  for (const b of rows) {
    const current = reviewBatches.find((row) => row.id === b.id);
    // An in-flight poll must not detach the object currently edited by a sheet,
    // or roll back a newer local save that finished after the poll began.
    if (
      current &&
      (current.version > b.version ||
        ($("review-dialog").open &&
          reviewFocus?.b === current &&
          current.version === b.version))
    ) {
      next.push(current);
      continue;
    }
    const local = await store("draft", "readonly", (s) =>
      s.get("batch-review:" + b.id),
    );
    const conflict = await store("draft", "readonly", (s) =>
      s.get("batch-conflict:" + b.id),
    );
    if (conflict) reviewConflicts.set(b.id, conflict);
    if (
      local &&
      local.version !== b.version &&
      JSON.stringify(local.candidates) !== JSON.stringify(b.candidates)
    )
      await preserveReviewConflict(local);
    next.push(
      local?.version === b.version && !reviewConflicts.has(b.id)
        ? { ...b, candidates: local.candidates }
        : b,
    );
  }
  reviewBatches = next;
  renderReviewList();
  renderReviewRecovery();
}
async function openReviewBatch(bid) {
  await loadBatchList();
  reviewTargetBatch = bid;
  reviewFilter = "pending";
  renderReviewList();
  switchView("batch");
  document
    .querySelector(`[data-review-batch="${bid}"]`)
    ?.scrollIntoView({ block: "start" });
}
function renderReviewList() {
  let count = 0,
    existing = new Map(),
    html = "";
  for (const b of reviewBatches) {
    for (const entries of Object.values(b.existing_links || {}))
      for (const entry of entries) existing.set(entry.id, entry);
    for (const r of b.candidates.filter((r) => r.saved))
      existing.set(r.id, { id: r.id, name: r.name });
    const rows = reviewPending(b);
    count += rows.length;
    if (reviewFilter !== "pending") continue;
    const job = activeFeedback(b);
    if (
      b.status === "ready" &&
      !rows.length &&
      !job &&
      !(b.feedback || []).some((j) => j.status === "failed") &&
      b.id !== reviewTargetBatch
    )
      continue;
    html += `<section data-review-batch="${b.id}" tabindex="-1"><div class="batch-heading"><span>${escapeHTML(pathName(b.location_id))}</span><span>${b.photos.length} 张照片 · ${escapeHTML(new Date(b.created_at).toLocaleDateString("zh-CN", { month: "numeric", day: "numeric" }))}</span></div>`;
    if (b.id === reviewTargetBatch)
      html += '<p class="notice">已定位原批次</p>';
    if (b.status !== "ready") {
      const failed = b.status === "failed";
      html += `<div class="panel soft" role="status"><h3>${failed ? "自动整理未完成" : "后台整理中"}</h3><p class="small muted">照片已保存 · ${b.progress || 0} / ${b.photos.length}</p><progress max="${b.photos.length}" value="${b.progress || 0}"></progress>${b.error ? `<p class="small">${escapeHTML(b.error)}</p>` : ""}<div class="actions">${failed ? `<button class="secondary" data-batch-retry="${b.id}">重新整理</button>` : ""}<button class="secondary" data-manual="${b.id}">转为手动整理</button></div></div>`;
    }
    if (job)
      html += `<p class="notice">重新整理中 · ${escapeHTML(job.opinion)}</p>`;
    for (const j of (b.feedback || []).filter((j) => j.status === "failed"))
      html += `<div class="notice">重新整理失败：${escapeHTML(j.error)}<p>${escapeHTML(j.opinion)}</p><button data-feedback-retry="${j.id}" data-batch="${b.id}" class="secondary">重试</button></div>`;
    html += rows
      .map(
        (r) =>
          `<article class="review-row"><label class="review-check"><input type="checkbox" data-review-select="${r.id}" data-batch="${b.id}" aria-label="选择${escapeHTML(r.name)}" ${r.selected ? "checked" : ""} ${reviewEditable(b) ? "" : "disabled"}></label><img src="/photos/${escapeHTML(r.photos[0])}" alt="${escapeHTML(r.name)}" loading="lazy"><div class="review-row-info"><strong>${escapeHTML(r.name)}</strong><p>${escapeHTML(pathName(r.location_id))}</p><small>${escapeHTML((r.category || "待分类").split("/").pop())} · ${escapeHTML(quantityText(r))}</small></div><button class="text-button" data-review-open="${r.id}" data-batch="${b.id}">核对 ›</button></article>`,
      )
      .join("");
    html += "</section>";
  }
  $("review-heading-count").textContent = count;
  $("review-badge").textContent = count;
  $("review-badge").classList.toggle("hidden", !count);
  $("review-summary").textContent =
    `${count} 条建议待核对 · ${existing.size} 条已关联库存`;
  if (reviewFilter === "existing")
    html = [...existing.values()]
      .map(
        (r) =>
          `<div class="review-row"><div class="review-row-info"><strong>${escapeHTML(r.name)}</strong><p>已在库存</p></div><button class="secondary" data-existing-item="${r.id}">查看物品</button></div>`,
      )
      .join("");
  $("batch-list").innerHTML =
    html ||
    `<div class="empty">${icon("list")}<h3>${reviewFilter === "existing" ? "暂无关联记录" : "都整理好了"}</h3><p>下次收集的物品，会在这里等你核对。</p></div>`;
  $("review-all").classList.toggle("active", reviewFilter === "pending");
  $("review-existing").classList.toggle("active", reviewFilter === "existing");
  for (const input of document.querySelectorAll("[data-review-select]"))
    input.onchange = () => {
      const b = reviewBatches.find((b) => b.id === input.dataset.batch);
      b.candidates.find((r) => r.id === input.dataset.reviewSelect).selected =
        input.checked;
      persistReview(b).catch(() => {});
      renderReviewActions();
    };
  for (const button of document.querySelectorAll("[data-review-open]"))
    button.onclick = () =>
      openReview(button.dataset.batch, button.dataset.reviewOpen);
  for (const button of document.querySelectorAll("[data-existing-item]"))
    button.onclick = async () => {
      try {
        await refresh();
        await openItem(button.dataset.existingItem);
      } catch (e) {
        toast(e.message);
      }
    };
  for (const button of document.querySelectorAll("[data-manual]"))
    button.onclick = async () => {
      button.disabled = true;
      try {
        await api("/api/batches/" + button.dataset.manual + "/manual", {
          method: "POST",
          body: { operation_id: uid() },
        });
        await loadBatchList();
      } catch (e) {
        button.disabled = false;
        batchMessage(e.message);
      }
    };
  for (const button of document.querySelectorAll("[data-batch-retry]"))
    button.onclick = async () => {
      button.disabled = true;
      try {
        await api("/api/batches/" + button.dataset.batchRetry + "/retry", {
          method: "POST",
          body: { operation_id: uid() },
        });
        await loadBatchList();
      } catch (e) {
        button.disabled = false;
        batchMessage(e.message);
      }
    };
  for (const button of document.querySelectorAll("[data-feedback-retry]"))
    button.onclick = () => {
      const b = reviewBatches.find((b) => b.id === button.dataset.batch),
        j = b.feedback.find((j) => j.id === button.dataset.feedbackRetry);
      openFeedback(b, j.candidate_ids, j.opinion);
    };
  renderReviewActions();
}
function renderReviewActions() {
  const n = reviewSelected().length;
  $("review-selected").textContent = `已选 ${n} 条`;
  $("review-commit").disabled = !n || reviewSaving;
  $("review-merge").disabled = n < 2 || reviewSaving;
  $("review-actions").classList.toggle(
    "hidden",
    reviewFilter !== "pending" || !n,
  );
}
async function persistReview(b) {
  try {
    await store("draft", "readwrite", (s) =>
      s.put(structuredClone(b), "batch-review:" + b.id),
    );
    reviewDirty.add(b.id);
    clearTimeout(reviewTimer);
    reviewTimer = setTimeout(() => flushReviewDrafts(), 1200);
  } catch (e) {
    batchMessage("本机草稿保存失败，请保持页面打开。");
    throw e;
  }
}
function flushReviewDrafts() {
  reviewSync = reviewSync
    .catch(() => {})
    .then(async () => {
      for (const id of [...reviewDirty]) {
        const b = reviewBatches.find((b) => b.id === id);
        if (!b || !reviewEditable(b) || reviewSaving) continue;
        if (
          b.candidates.some(
            (r) =>
              !r.saved &&
              (!r.name?.trim() ||
                !r.unit?.trim() ||
                (r.precision !== "unknown" &&
                  (r.quantity === null ||
                    r.quantity === "" ||
                    !Number.isFinite(Number(r.quantity))))),
          )
        )
          continue;
        const snapshot = structuredClone(b);
        reviewDirty.delete(id);
        try {
          const saved = await api("/api/batches/" + id, {
            method: "PUT",
            body: {
              version: snapshot.version,
              candidates: snapshot.candidates,
              operation_id: uid(),
            },
          });
          b.version = saved.version;
          if (reviewFocus?.b.id === id) reviewFocus.b.version = saved.version;
          await store("draft", "readwrite", (s) =>
            s.put(structuredClone(b), "batch-review:" + id),
          );
        } catch (e) {
          if (e.status === 409) await preserveReviewConflict(b);
          else reviewDirty.add(id);
          batchMessage(e.message);
        }
      }
    });
  return reviewSync;
}
function reviewStatus(text) {
  $("review-detail-status").textContent = text;
}
function readReviewForm(b, r) {
  for (const f of [
    "name",
    "model",
    "category",
    "notes",
    "unit",
    "condition",
    "precision",
  ])
    r[f] = $("review-" + f).value;
  r.location_id = $("review-location").value;
  r.quantity =
    r.precision === "unknown"
      ? null
      : $("review-quantity").value === ""
        ? null
        : Number($("review-quantity").value);
}
function openReview(bid, rid) {
  const b = reviewBatches.find((b) => b.id === bid),
    r = b?.candidates.find((r) => r.id === rid);
  if (!r) return;
  reviewFocus = { b, r };
  reviewStatus("");
  const history = (r.feedback_history || [])
    .map(
      (h) =>
        `<div class="review-history"><strong>修改意见</strong><p>${escapeHTML(h.opinion)}</p></div>`,
    )
    .join("");
  $("review-detail").innerHTML =
    `<div class="photo-preview detail-gallery">${r.photos.map((p) => `<div class="photo-wrap"><a href="/photos/${escapeHTML(p)}" target="_blank" rel="noopener"><img src="/photos/${escapeHTML(p)}" alt="批次第 ${b.photos.indexOf(p) + 1} 张"></a><span class="photo-number">批次第 ${b.photos.indexOf(p) + 1} 张</span></div>`).join("")}</div>${history}<form id="review-form"><fieldset ${reviewEditable(b) ? "" : "disabled"}><label>名称<input id="review-name" required maxlength="150" value="${escapeHTML(r.name)}"></label><label>存放位置<select id="review-location">${locationOptions()}</select></label><div class="form-grid"><label>数量精度<select id="review-precision"><option value="unknown">未知</option><option value="exact">精确</option><option value="estimate">估计</option></select></label><label>数量<input id="review-quantity" type="number" min="0" step="any" inputmode="decimal" value="${r.quantity ?? ""}"></label><label>单位<input id="review-unit" required maxlength="20" value="${escapeHTML(r.unit)}"></label></div><button id="review-one" class="chip one-button" type="button">设为 1 件</button><div class="form-grid two"><label>型号<input id="review-model" maxlength="150" value="${escapeHTML(r.model)}"></label><label>分类<input id="review-category" maxlength="80" list="review-categories" value="${escapeHTML(r.category)}"><datalist id="review-categories"></datalist></label></div><label>实物状态<select id="review-condition"><option value="untested">待测试</option><option value="usable">可用</option><option value="broken">损坏</option><option value="disposed">已处理</option><option value="incoming">待发货</option></select></label><label>备注<textarea id="review-notes" maxlength="5000">${escapeHTML(r.notes)}</textarea></label><details><summary>候选管理</summary><button id="review-split" type="button" class="secondary">再拆一条</button><button id="review-delete" type="button" class="text-button danger">删除误识别候选</button></details><div class="edit-actions"><button id="review-feedback-button" class="secondary full" type="button">识别有误，重新整理</button><button class="primary full" type="submit">确认入库</button></div></fieldset></form>`;
  for (const f of ["location", "precision", "condition"])
    $("review-" + f).value = r[f === "location" ? "location_id" : f];
  setQuantity("review-");
  $("review-form").oninput = () => {
    readReviewForm(b, r);
    persistReview(b).catch(() => {});
  };
  $("review-precision").onchange = () => {
    setQuantity("review-");
    readReviewForm(b, r);
    persistReview(b).catch(() => {});
  };
  $("review-one").onclick = () => {
    $("review-precision").value = "exact";
    setQuantity("review-");
    $("review-quantity").value = "1";
    $("review-unit").value = "件";
    readReviewForm(b, r);
    persistReview(b).catch(() => {});
  };
  $("review-feedback-button").onclick = async () => {
    await flushReviewDrafts();
    openFeedback(b, [r.id]);
  };
  $("review-split").onclick = async () => {
    const copy = {
      ...structuredClone(r),
      id: uid(),
      name: r.name + "（拆分）",
      quantity: null,
      precision: "unknown",
      identity: "pending",
      selected: false,
      saved: false,
    };
    b.candidates.push(copy);
    await persistReview(b);
    $("review-dialog").close();
    renderReviewList();
    batchMessage("已拆出一条，数量待核对。");
  };
  $("review-delete").onclick = async () => {
    b.candidates = b.candidates.filter((x) => x.id !== r.id);
    await persistReview(b);
    $("review-dialog").close();
    renderReviewList();
    batchMessage("已删除误识别候选。");
  };
  $("review-form").onsubmit = async (e) => {
    e.preventDefault();
    if (reviewSaving) return;
    readReviewForm(b, r);
    if (r.precision !== "unknown" && r.quantity === null)
      return reviewStatus("请填写数量或选择未知");
    try {
      await persistReview(b);
      await commitReviews([{ b, r }]);
      $("review-dialog").close();
    } catch (e) {
      reviewStatus(e.message + " · 你的填写已保留，请关闭后重新打开核对。");
    }
  };
  if (!reviewEditable(b))
    reviewStatus(
      reviewConflicts.has(b.id)
        ? "批次已更新，保留的填写可在列表中查看。"
        : "重新整理中，可关闭后处理其他物品。",
    );
  if (!$("review-dialog").open) $("review-dialog").showModal();
  loadCategorySuggestions();
}
async function commitReviews(entries) {
  if (reviewSaving) return;
  clearTimeout(reviewTimer);
  await reviewSync;
  reviewSaving = true;
  renderReviewActions();
  let completed = 0;
  const controls = [
    ...$("review-dialog").querySelectorAll("button,input,select,textarea"),
  ];
  const disabled = controls.map((e) => e.disabled);
  controls.forEach((e) => (e.disabled = true));
  try {
    const grouped = new Map();
    for (const { b, r } of entries) {
      if (!grouped.has(b.id)) grouped.set(b.id, { b, ids: [] });
      grouped.get(b.id).ids.push(r.id);
    }
    for (const { b, ids } of grouped.values()) {
      if (reviewConflicts.has(b.id)) throw new Error("批次已更新，请重新打开");
      const copy = structuredClone(b);
      copy.candidates.forEach((r) => {
        r.selected = ids.includes(r.id);
        if (r.selected) r.identity = "confirmed";
      });
      const payload = { version: copy.version, candidates: copy.candidates },
        signature = JSON.stringify(payload),
        key = "review-operation:" + b.id,
        old = await store("draft", "readonly", (s) => s.get(key)),
        op = old?.signature === signature ? old : { signature, id: uid() };
      await store("draft", "readwrite", (s) => s.put(op, key));
      payload.operation_id = op.id;
      reviewStatus("正在入库…");
      let saved;
      try {
        saved = await api("/api/batches/" + b.id + "/commit", {
          method: "POST",
          body: payload,
        });
      } catch (error) {
        if (error.status) throw error;
        // A lost response is ambiguous. A durable receipt proves the commit happened.
        let receipt;
        try {
          receipt = await api("/api/agent/operations/" + op.id);
        } catch {
          throw error;
        }
        if (receipt.kind !== "batch_commit") throw error;
        saved = receipt.result;
      }
      completed += ids.length;
      Object.assign(b, saved);
      reviewDirty.delete(b.id);
      await store("draft", "readwrite", (s) => {
        s.delete("batch-review:" + b.id);
        s.delete(key);
      });
    }
    await refresh();
    batchMessage(`${completed} 条已入库，其余留在待整理。`);
  } catch (e) {
    if (e.status === 409)
      for (const { b } of entries) await preserveReviewConflict(b);
    batchMessage(`${completed} 条已完成；${e.message}`);
    throw e;
  } finally {
    reviewSaving = false;
    controls.forEach((e, i) => (e.disabled = disabled[i]));
    renderReviewActions();
    await loadBatchList();
  }
}
function openFeedback(b, ids, opinion = "") {
  reviewFocus = { b, ids };
  reviewStatus("");
  $("review-detail").innerHTML =
    `<h3>哪里需要重新整理？</h3><form id="feedback-form"><label>修改意见<textarea id="feedback-opinion" required maxlength="2000" placeholder="例如：这两张是同一块板子的正反面。">${escapeHTML(opinion)}</textarea></label><p class="privacy-note">修改意见和所选建议会发送到云端模型。</p><button class="primary full">提交意见并重新整理</button></form>`;
  $("feedback-form").onsubmit = async (e) => {
    e.preventDefault();
    if (reviewSaving) return;
    await reviewSync;
    const opinion = $("feedback-opinion").value.trim();
    if (!opinion) return;
    const key = "feedback-operation:" + b.id,
      signature = JSON.stringify([ids, opinion]),
      old = await store("draft", "readonly", (s) => s.get(key)),
      op = old?.signature === signature ? old : { signature, id: uid() };
    await store("draft", "readwrite", (s) => s.put(op, key));
    reviewSaving = true;
    e.submitter.disabled = true;
    try {
      await api("/api/batches/" + b.id + "/feedback", {
        method: "POST",
        body: {
          version: b.version,
          candidate_ids: ids,
          opinion,
          operation_id: op.id,
        },
      });
      reviewDirty.delete(b.id);
      await store("draft", "readwrite", (s) => {
        s.delete("batch-review:" + b.id);
        s.delete(key);
      });
      $("review-dialog").close();
      batchMessage("修改意见已保存，后台重新整理中。");
    } catch (err) {
      reviewStatus(err.message);
    } finally {
      reviewSaving = false;
      e.submitter.disabled = false;
      await loadBatchList();
    }
  };
  if (!$("review-dialog").open) $("review-dialog").showModal();
}
$("review-close").onclick = () => {
  if (!reviewSaving) $("review-dialog").close();
};
$("review-dialog").addEventListener("cancel", (e) => {
  if (reviewSaving) e.preventDefault();
});
$("review-dialog").addEventListener("close", () => {
  reviewFocus = null;
  flushReviewDrafts();
  renderReviewList();
});
$("review-all").onclick = () => {
  reviewFilter = "pending";
  renderReviewList();
};
$("review-existing").onclick = () => {
  reviewFilter = "existing";
  renderReviewList();
};
$("review-refresh").onclick = () =>
  loadBatchList().catch((e) => batchMessage(e.message));
$("review-commit").onclick = () =>
  commitReviews(reviewSelected()).catch(() => {});
$("review-merge").onclick = async () => {
  const selected = reviewSelected();
  if (new Set(selected.map((x) => x.b.id)).size !== 1)
    return batchMessage("请选择同一批次的候选合并");
  const photos = [...new Set(selected.flatMap((x) => x.r.photos))];
  if (photos.length > 8) return batchMessage("合并后最多 8 张来源照片");
  const b = selected[0].b,
    ids = selected.map((x) => x.r.id),
    r = {
      ...structuredClone(selected[0].r),
      id: uid(),
      photos,
      quantity: null,
      precision: "unknown",
      identity: "pending",
      selected: false,
      notes: selected
        .map((x) => x.r.notes)
        .filter(Boolean)
        .join("\n")
        .slice(0, 5000),
    };
  b.candidates = b.candidates.filter((x) => !ids.includes(x.id));
  b.candidates.push(r);
  await persistReview(b);
  renderReviewList();
  openReview(b.id, r.id);
};
$("review-collect").onclick = () => {
  switchView("collect");
  initBatchView();
};
setInterval(async () => {
  if (
    document.hidden ||
    $("shell").classList.contains("hidden") ||
    $("review-dialog").open ||
    batchBusy ||
    reviewSaving ||
    reviewPoll
  )
    return;
  reviewPoll = true;
  try {
    await flushReviewDrafts();
    await loadBatchList();
  } catch (e) {
    batchMessage(e.message);
  } finally {
    reviewPoll = false;
  }
}, 5000);
window.addEventListener("pagehide", () => flushReviewDrafts());
$("organize-existing").onclick = async () => {
  if (!editItem?.photos.length) return toast("请先添加并保存照片");
  const button = $("organize-existing");
  button.disabled = true;
  const key = "organize-existing:" + editItem.id,
    signature = JSON.stringify([editItem.photos, editItem.location_id]),
    old = await store("draft", "readonly", (s) => s.get(key)),
    op = old?.signature === signature ? old : { signature, id: uid() };
  await store("draft", "readwrite", (s) => s.put(op, key));
  try {
    await api("/api/batches", {
      method: "POST",
      body: {
        id: op.id,
        photos: editItem.photos,
        location_id: editItem.location_id,
        source_item_id: editItem.id,
      },
    });
    $("detail-dialog").close();
    switchView("batch");
    await loadBatchList();
    batchMessage("照片已开始整理，原记录保留。");
  } catch (e) {
    toast(e.message);
  } finally {
    button.disabled = false;
  }
};
