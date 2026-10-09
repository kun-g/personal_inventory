"use strict";
const $ = (id) => document.getElementById(id);
const escapeHTML = (s) =>
  String(s ?? "").replace(
    /[&<>"']/g,
    (c) =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[
        c
      ],
  );
const uid = () => {
  const b = crypto.getRandomValues(new Uint8Array(16));
  b[6] = (b[6] & 15) | 64;
  b[8] = (b[8] & 63) | 128;
  const h = [...b].map((x) => x.toString(16).padStart(2, "0")).join("");
  return `${h.slice(0, 8)}-${h.slice(8, 12)}-${h.slice(12, 16)}-${h.slice(16, 20)}-${h.slice(20)}`;
};
const icon = (name) => `<svg aria-hidden="true"><use href="#i-${name}"/></svg>`;
let locations = [],
  items = [],
  editItem = null,
  db,
  serverReachable = true,
  toastTimer,
  currentView = "find",
  locationCreateID = uid(),
  locationReturn = "locations";
const fields = [
  "name",
  "precision",
  "quantity",
  "unit",
  "model",
  "category",
  "identity",
  "condition",
  "notes",
];
function toast(message) {
  $("toast").textContent = message;
  $("toast").classList.remove("hidden");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => $("toast").classList.add("hidden"), 6500);
}
async function api(path, options = {}) {
  const headers = { "X-Inventory-Client": "web", ...(options.headers || {}) };
  if (options.body && !(options.body instanceof FormData)) {
    headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(options.body);
  }
  let response;
  try {
    response = await fetch(path, {
      ...options,
      headers,
      signal: options.signal || AbortSignal.timeout(60000),
    });
    serverReachable = true;
    network();
  } catch (e) {
    serverReachable = false;
    network();
    throw new Error("连接中断，内容已保留，请重试");
  }
  const data = await response.json();
  if (!response.ok) {
    if (response.status === 401 && path != "/api/login") showLogin();
    throw Object.assign(new Error(data.error || data.message || "请求失败"), {
      status: response.status,
      code: data.code,
      batch_id: data.batch_id,
    });
  }
  return data;
}
function network() {
  const offline = !navigator.onLine || !serverReachable;
  $("network").textContent = offline ? "连接断开 · 内容已保留" : "已连接";
  $("network").classList.toggle("offline", offline);
  if (typeof batchUpload !== "undefined") updateDraftBadge();
}
function openDB() {
  return new Promise((resolve, reject) => {
    const req = indexedDB.open("you-wu-inventory", 1);
    req.onupgradeneeded = () => {
      req.result.createObjectStore("draft");
      req.result.createObjectStore("queue", { keyPath: "id" });
    };
    req.onsuccess = () => resolve(req.result);
    req.onerror = () => reject(req.error);
  });
}
function store(name, mode, action) {
  return new Promise((resolve, reject) => {
    const tx = db.transaction(name, mode);
    let req;
    try {
      req = action(tx.objectStore(name));
    } catch (e) {
      reject(e);
      return;
    }
    tx.oncomplete = () => resolve(req?.result);
    tx.onerror = () => reject(tx.error);
    tx.onabort = () => reject(tx.error || new Error("本机保存失败"));
  });
}
function pathName(id) {
  let a = [],
    seen = new Set();
  while (id && !seen.has(id)) {
    seen.add(id);
    const l = locations.find((x) => x.id === id);
    if (!l) break;
    a.unshift(l.name);
    id = l.parent_id;
  }
  return a.join(" / ") || "未定位";
}
function withinLocation(id, parent) {
  const seen = new Set();
  while (id && !seen.has(id)) {
    if (id === parent) return true;
    seen.add(id);
    id = locations.find((l) => l.id === id)?.parent_id;
  }
  return false;
}
function locationOptions(
  emptyLabel,
  { activeOnly = false, selected = "" } = {},
) {
  return (
    (emptyLabel ? `<option value="">${escapeHTML(emptyLabel)}</option>` : "") +
    locations
      .filter((l) => !activeOnly || !l.archived || l.id === selected)
      .map(
        (l) =>
          `<option value="${l.id}">${escapeHTML((l.system_type ? "" : l.code + " · ") + pathName(l.id) + (l.archived ? "（已归档）" : ""))}</option>`,
      )
      .join("") +
    (selected && !locations.some((l) => l.id === selected)
      ? `<option value="${escapeHTML(selected)}">原位置已删除，请改选位置</option>`
      : "")
  );
}
function fillLocationSelector(id, label, selected, activeOnly = true) {
  $(id).innerHTML = locationOptions(label, { activeOnly, selected });
  $(id).value = selected || "";
}
function locationSelectors() {
  for (const [id, label] of [
    ["filter-location", "全部位置"],
    ["parent-location", "顶层位置"],
    ["edit-location", "选择位置"],
    ["batch-location", "选择存放位置"],
  ])
    fillLocationSelector(
      id,
      label,
      $(id).value,
      ["parent-location", "batch-location"].includes(id),
    );
}
const quantityText = (i) =>
  i.precision === "unknown"
    ? "数量未知"
    : `${i.precision === "estimate" ? "约 " : ""}${i.quantity} ${i.unit || "件"}`;
const stateText = (i) =>
  i.identity === "pending"
    ? "待确认"
    : {
        untested: "待测试",
        usable: "可用",
        broken: "损坏",
        disposed: "已处理",
        incoming: "待发货",
      }[i.condition] || "待测试";
let itemShowcases = {},
  showcasePollBusy = false;
function categoryBackground(category) {
  const root = (category || "").split("/")[0];
  return [
    "电子元器件",
    "开发板与模块",
    "电子工具与耗材",
    "数码设备",
    "数码",
    "数码产品",
    "电脑与配件",
    "电脑",
    "家电",
  ].includes(root)
    ? "dark"
    : ["书籍与资料", "书籍", "衣物", "配饰"].includes(root)
      ? "warm"
      : "light";
}
const itemPhoto = (i, cls) => {
  const choice = itemShowcases[i.id],
    kind =
      choice?.kind === "cutout" ? "cutout" : choice?.resolved_kind || "cutout";
  const source =
    choice?.photo_id && i.photos.includes(choice.photo_id)
      ? choice.photo_id
      : i.photos[0];
  const url =
    kind === "cutout"
      ? source
        ? "/photos/" +
          source.replace(".preview.jpg", ".cutout.webp") +
          (choice?.url?.includes("?") ? "?" + choice.url.split("?")[1] : "")
        : null
      : choice?.url || (source ? "/photos/" + source : null);
  if (!url) return `<div class="${cls} no-photo">${icon("box")}</div>`;
  const label = ["reference", "generated"].includes(kind)
    ? `<span class="showcase-label">${escapeHTML(choice.label || kind)}</span>`
    : "";
  return `<div class="${cls} ${kind === "cutout" ? "showcase " + categoryBackground(i.category) : "showcase-preview"}"><img src="${escapeHTML(url)}" alt="${escapeHTML(i.name)}" loading="lazy">${label}</div>`;
};
async function refreshShowcases() {
  if (showcasePollBusy) return;
  showcasePollBusy = true;
  try {
    const r = await fetch("/api/items/showcases", {
      signal: AbortSignal.timeout(5000),
    });
    if (!r.ok) return;
    const next = Object.fromEntries(
      (await r.json()).map((v) => [v.item_id, v]),
    );
    if (JSON.stringify(next) !== JSON.stringify(itemShowcases)) {
      itemShowcases = next;
      renderItems();
    }
  } catch {
  } finally {
    showcasePollBusy = false;
  }
}
function renderItems() {
  $("total-count").textContent = items.length;
  $("pending-count").textContent = items.filter(
    (i) => i.identity === "pending",
  ).length;
  const q = $("search").value.trim().toLowerCase(),
    loc = $("filter-location").value,
    state = $("filter-state").value;
  const found = items
    .filter(
      (i) =>
        (!q ||
          [
            i.name,
            i.model,
            i.category,
            i.notes,
            pathName(i.location_id),
            locations.find((l) => l.id === i.location_id)?.code,
          ]
            .join(" ")
            .toLowerCase()
            .includes(q)) &&
        (!loc || withinLocation(i.location_id, loc)) &&
        (state !== "pending" || i.identity === "pending") &&
        (state !== "usable" || i.condition === "usable") &&
        (state !== "unlocated" ||
          locations.find((l) => l.id === i.location_id)?.system_type ===
            "unlocated"),
    )
    .sort((a, b) => (b.created_at || "").localeCompare(a.created_at || ""));
  $("result-count").textContent =
    (q || loc || state ? "筛选结果" : "全部物品") + " · " + found.length;
  $("location-context").classList.toggle("hidden", !loc);
  $("location-context-path").textContent = pathName(loc);
  $("inventory-grid").innerHTML =
    found
      .map(
        (i) =>
          `<button class="item-card" data-item="${i.id}">${itemPhoto(i, "item-picture")}<div class="item-content"><div class="card-category">${escapeHTML((i.category || "未分类").split("/").pop())}${i.identity === "pending" ? '<span class="pending-dot" title="身份待确认"></span>' : ""}</div><h3>${escapeHTML(i.name)}</h3><p class="item-location">${icon("pin")}<span>${escapeHTML(pathName(i.location_id))}</span></p><div class="card-foot"><strong>${escapeHTML(quantityText(i))}</strong><span class="tag ${i.identity === "pending" ? "pending" : ""}">${escapeHTML(stateText(i))}</span></div></div></button>`,
      )
      .join("") ||
    `<div class="empty">${icon("search")}<h3>还没找到这件东西</h3><p>换个关键词，或收集一张照片。</p></div>`;
  document
    .querySelectorAll("[data-item]")
    .forEach((b) => (b.onclick = () => openItem(b.dataset.item)));
}
function renderLocations() {
  $("locations-summary").textContent =
    `${locations.filter((l) => !l.system_type && !l.archived).length} 处收纳位置`;
  const visited = new Set();
  const render = (l, depth = 0) => {
    if (visited.has(l.id)) return "";
    visited.add(l.id);
    const children = locations.filter((x) => x.parent_id === l.id);
    const count = items.filter((i) =>
      withinLocation(i.location_id, l.id),
    ).length;
    return (
      `<div class="location-node" style="--depth:${Math.min(depth, 3)}"><div class="location-row ${l.archived ? "archived" : ""}"><button class="location-browse" data-browse="${l.id}"><span class="location-symbol ${l.system_type ? "system" : ""}">${icon(l.system_type === "carry" ? "pin" : "box")}</span><span><small>${escapeHTML(l.code)}${l.archived ? " · 已归档" : ""}</small><strong>${escapeHTML(l.name)}</strong><span class="small muted">${count} 条物品${children.length ? " · " + children.length + " 个子位置" : ""}</span></span>${icon("arrow")}</button><div class="location-tools"><button class="text-button" data-label="${l.id}">二维码</button><button class="text-button" data-manage-location="${l.id}">管理</button></div></div></div>` +
      children.map((c) => render(c, depth + 1)).join("")
    );
  };
  const systems = locations.filter((l) => l.system_type),
    roots = locations.filter((l) => !l.system_type && !l.parent_id);
  $("location-list").innerHTML =
    `<div class="system-locations">${systems.map((l) => render(l)).join("")}</div><h2 class="list-heading">我的收纳</h2>` +
    roots.map((l) => render(l)).join("") +
    locations
      .filter((l) => !visited.has(l.id))
      .map((l) => render(l))
      .join("");
  document.querySelectorAll("[data-browse]").forEach(
    (b) =>
      (b.onclick = () => {
        $("filter-location").value = b.dataset.browse;
        switchView("find");
        renderItems();
      }),
  );
  document
    .querySelectorAll("[data-label]")
    .forEach((b) => (b.onclick = () => showLabel([b.dataset.label])));
  document
    .querySelectorAll("[data-manage-location]")
    .forEach(
      (b) => (b.onclick = () => openLocationEditor(b.dataset.manageLocation)),
    );
}
function switchView(name, record = true) {
  if (!["find", "collect", "batch", "locations"].includes(name)) name = "find";
  currentView = name;
  document
    .querySelectorAll(".view")
    .forEach((v) => v.classList.toggle("hidden", v.id !== "view-" + name));
  document.querySelectorAll("nav button").forEach((b) => {
    b.classList.toggle("active", b.dataset.view === name);
    b.setAttribute("aria-current", b.dataset.view === name ? "page" : "false");
  });
  if (record) history.replaceState({ view: name }, "", location.href);
  window.scrollTo({ top: 0 });
}
let categorySuggestionsPromise = null;
const populatedCategoryLists = new WeakSet();
async function loadCategorySuggestions() {
  const lists = ["edit-categories", "review-categories"]
    .map($)
    .filter((list) => list && !populatedCategoryLists.has(list));
  if (!lists.length) return;
  if (!categorySuggestionsPromise) {
    categorySuggestionsPromise = fetch("/api/categories", {
      signal: AbortSignal.timeout(60000),
    })
      .then((response) => {
        if (!response.ok) throw new Error("Categories unavailable");
        return response.json();
      })
      .then((categories) =>
        categories.flatMap((c) => [
          c.name,
          ...c.children.map((child) => c.name + "/" + child),
        ]),
      )
      .catch(() => {
        categorySuggestionsPromise = null;
        return null;
      });
  }
  const values = await categorySuggestionsPromise;
  if (!values) return;
  for (const list of lists) {
    if (populatedCategoryLists.has(list)) continue;
    list.replaceChildren(
      ...values.map((value) => {
        const option = document.createElement("option");
        option.value = value;
        return option;
      }),
    );
    populatedCategoryLists.add(list);
  }
}
async function refresh() {
  [locations, items] = await Promise.all([
    api("/api/locations"),
    api("/api/items"),
  ]);
  locationSelectors();
  renderItems();
  renderLocations();
  refreshShowcases();
}
// Full-page sheets use browser history, a focus trap and an inert background.
let activeSheet = null,
  sheetFocus = null;
function dismissSheet(sheet) {
  if (!sheet?.open) return;
  sheet.open = false;
  sheet.classList.add("hidden");
  sheet.dispatchEvent(new Event("close"));
  activeSheet = null;
  $("shell").inert = false;
  document.body.classList.remove("sheet-open");
  sheetFocus?.focus?.({ preventScroll: true });
}
for (const sheet of document.querySelectorAll("[data-sheet]")) {
  sheet.open = false;
  const status = document.createElement("div");
  status.className = "sheet-global hidden";
  sheet.querySelector(".sheet-header").after(status);
  sheet.showModal = () => {
    if (sheet.open) return;
    if (activeSheet) dismissSheet(activeSheet);
    sheetFocus = document.activeElement;
    activeSheet = sheet;
    sheet.open = true;
    sheet.classList.remove("hidden");
    $("shell").inert = true;
    document.body.classList.add("sheet-open");
    sheet.scrollTop = 0;
    history.pushState(
      { view: currentView, sheet: sheet.id },
      "",
      location.href,
    );
    sheet.querySelector("button")?.focus({ preventScroll: true });
  };
  sheet.close = () => {
    dismissSheet(sheet);
    history.replaceState({ view: currentView }, "", location.href);
  };
}
window.addEventListener("popstate", (e) => {
  if (activeSheet) {
    const cancel = new Event("cancel", { cancelable: true });
    activeSheet.dispatchEvent(cancel);
    if (cancel.defaultPrevented) {
      history.pushState(
        { view: currentView, sheet: activeSheet.id },
        "",
        location.href,
      );
      return;
    }
    dismissSheet(activeSheet);
  }
  switchView(e.state?.view || "find", false);
});
document.addEventListener("keydown", (e) => {
  if (!activeSheet) return;
  if (e.key === "Escape") {
    e.preventDefault();
    const cancel = new Event("cancel", { cancelable: true });
    activeSheet.dispatchEvent(cancel);
    if (!cancel.defaultPrevented) activeSheet.close();
  }
  if (e.key === "Tab") {
    const all = [
      ...activeSheet.querySelectorAll("button,input,select,textarea,a,summary"),
    ].filter((el) => !el.disabled && el.offsetParent !== null);
    if (!all.length) return;
    const first = all[0],
      last = all.at(-1);
    if (e.shiftKey && document.activeElement === first) {
      last.focus();
      e.preventDefault();
    } else if (!e.shiftKey && document.activeElement === last) {
      first.focus();
      e.preventDefault();
    }
  }
});
function setQuantity(prefix) {
  const unknown = $(prefix + "precision").value === "unknown";
  $(prefix + "quantity").disabled = unknown;
  if (unknown) $(prefix + "quantity").value = "";
}
function validatePhotos(files, existing) {
  if (existing + files.length > 8) throw new Error("每条记录最多 8 张照片");
  for (const f of files) {
    if (f.size > 20 * 1024 * 1024) throw new Error("单张照片需小于 20 MB");
    if (
      !(
        [
          "image/jpeg",
          "image/png",
          "image/webp",
          "image/heic",
          "image/heif",
        ].includes(f.type) || /\.hei[cf]$/i.test(f.name)
      )
    )
      throw new Error("请选择 JPEG、PNG、WebP 或 HEIC 照片");
  }
}
async function openItem(id) {
  const item = items.find((i) => i.id === id);
  if (!item) return toast("记录已变化，请刷新");
  editItem = structuredClone(item);
  $("edit-id").value = id;
  for (const f of fields) $("edit-" + f).value = editItem[f] ?? "";
  $("edit-location").value = editItem.location_id;
  $("edit-reason").value = "";
  $("detail-version").textContent = "v" + editItem.version;
  $("edit-conflict").classList.add("hidden");
  setQuantity("edit-");
  resetEditPhotos();
  $("item-history").textContent = "加载中";
  $("detail-dialog").showModal();
  loadCategorySuggestions();
  loadRecognition(id);
  loadShowcase(id);
  try {
    const h = await api("/api/items/" + id + "/history");
    if (editItem.id !== id) return;
    $("item-history").innerHTML =
      h
        .map(
          (e) =>
            `<div class="history-entry"><time>${escapeHTML(new Date(e.created_at).toLocaleString("zh-CN"))}</time><p>${escapeHTML(e.reason)}</p></div>`,
        )
        .join("") || "暂无变更";
  } catch (e) {
    $("item-history").textContent = e.message;
  }
}
function showLabel(ids) {
  $("print-area").innerHTML = ids
    .map((id) => {
      const l = locations.find((x) => x.id === id);
      return `<div class="label-card"><span class="kicker">有物 · 位置标签</span><h2>${escapeHTML(l.code)}</h2><img src="/api/locations/${l.id}/qr" alt="${escapeHTML(l.name)}位置二维码"><h3>${escapeHTML(l.name)}</h3><p>${escapeHTML(pathName(l.id))}</p></div>`;
    })
    .join("");
  $("label-dialog").showModal();
}
function showLogin() {
  if (activeSheet) activeSheet.close();
  $("login").classList.remove("hidden");
  $("shell").classList.add("hidden");
}
function updateDraftBadge() {
  if (typeof batchUpload === "undefined") return;
  const n = batchUpload.photos.length;
  $("global-draft").textContent = `${n} 张照片待提交 →`;
  $("global-draft").classList.toggle("hidden", !n);
  const message = [
    !navigator.onLine || !serverReachable ? "连接断开 · 内容已保留" : "",
    n ? `${n} 张照片待提交` : "",
  ]
    .filter(Boolean)
    .join(" · ");
  for (const el of document.querySelectorAll(".sheet-global")) {
    el.textContent = message;
    el.classList.toggle("hidden", !message);
  }
}
async function start() {
  await refresh();
  $("login").classList.add("hidden");
  $("shell").classList.remove("hidden");
  await initBatchView();
  const queryLoc = new URLSearchParams(location.search).get("location");
  if (queryLoc && locations.some((l) => l.id === queryLoc)) {
    $("filter-location").value = queryLoc;
    renderItems();
  }
  switchView(queryLoc ? "find" : history.state?.view || "find");
  updateDraftBadge();
}
$("login-form").onsubmit = async (e) => {
  e.preventDefault();
  const b = e.submitter;
  b.disabled = true;
  try {
    await api("/api/login", {
      method: "POST",
      body: { password: $("password").value },
    });
    $("password").value = "";
    await start();
  } catch (err) {
    $("login-error").textContent =
      (err.status === 429 ? "请稍后再试。" : "") + err.message;
  } finally {
    b.disabled = false;
  }
};
$("logout").onclick = async () => {
  try {
    await batchLocalChain;
    await api("/api/logout", { method: "POST", body: { operation_id: uid() } });
    showLogin();
  } catch (e) {
    toast(e.message);
  }
};
document.querySelectorAll("nav button").forEach(
  (b) =>
    (b.onclick = () => {
      switchView(b.dataset.view);
      if (b.dataset.view === "collect") initBatchView();
      if (["find", "locations"].includes(b.dataset.view))
        refresh().catch((e) => toast(e.message));
      if (b.dataset.view === "batch")
        loadBatchList().catch((e) => toast(e.message));
    }),
);
$("find-collect").onclick = $("global-draft").onclick = () => {
  switchView("collect");
  initBatchView();
};
$("pending-link").onclick = () => {
  $("filter-state").value = "pending";
  renderItems();
};
$("collect-here").onclick = async () => {
  if (batchBusy) return toast("照片正在保存");
  await restoreBatchUpload();
  batchUpload.location_id = $("filter-location").value;
  clearBatchConflict();
  await persistBatchUpload();
  switchView("collect");
  await initBatchView();
};
function newLocation(from) {
  locationReturn = from;
  locationCreateID = uid();
  $("location-form").reset();
  $("location-create-status").textContent = "";
  fillLocationSelector("parent-location", "顶层位置", "");
  $("location-create-dialog").showModal();
}
$("new-location").onclick = () => newLocation("locations");
$("collect-location").onclick = () => newLocation("collect");
$("location-create-close").onclick = () => $("location-create-dialog").close();
$("location-form").onsubmit = async (e) => {
  e.preventDefault();
  e.submitter.disabled = true;
  try {
    const l = await api("/api/locations", {
      method: "POST",
      body: {
        id: locationCreateID,
        name: $("location-name").value,
        code: $("location-code").value,
        parent_id: $("parent-location").value || null,
      },
    });
    locationCreateID = uid();
    await refresh();
    $("location-create-dialog").close();
    if (locationReturn === "collect") {
      batchUpload.location_id = l.id;
      clearBatchConflict();
      await persistBatchUpload();
      await initBatchView();
    }
    toast("位置已创建");
  } catch (err) {
    $("location-create-status").textContent = err.message;
  } finally {
    e.submitter.disabled = false;
  }
};
$("edit-precision").onchange = () => setQuantity("edit-");
$("edit-one").onclick = () => {
  $("edit-precision").value = "exact";
  setQuantity("edit-");
  $("edit-quantity").value = "1";
  $("edit-unit").value = "件";
};
$("edit-form").onsubmit = async (e) => {
  e.preventDefault();
  if (editPhotosBusy) return;
  if (!$("edit-form").checkValidity()) {
    const invalid = $("edit-form").querySelector(":invalid");
    editFeedback(
      "请检查" + (invalid?.closest("label")?.firstChild?.textContent || "表单"),
      "error",
    );
    invalid?.focus();
    return;
  }
  lockPhotoEditor(true);
  editFeedback("正在保存…", "busy");
  try {
    const payload = {
      id: editItem.id,
      version: editItem.version,
      location_id: $("edit-location").value,
    };
    for (const f of fields) payload[f] = $("edit-" + f).value;
    if (payload.precision !== "unknown" && payload.quantity === "")
      throw new Error("请填写数量");
    payload.quantity =
      payload.precision === "unknown" ? null : Number(payload.quantity);
    payload.photos = await uploadEditPhotos();
    const labels = {
      name: "名称",
      precision: "数量精度",
      quantity: "数量",
      unit: "单位",
      model: "型号",
      category: "分类",
      identity: "身份",
      condition: "实物状态",
      notes: "备注",
      location_id: "位置",
      photos: "照片",
    };
    const changed = Object.keys(labels)
      .filter((f) => JSON.stringify(payload[f]) !== JSON.stringify(editItem[f]))
      .map((f) => labels[f]);
    payload.reason = (
      "修改" +
      (changed.join("、") || "物品信息") +
      ($("edit-reason").value ? "；" + $("edit-reason").value : "")
    ).slice(0, 250);
    const signature = JSON.stringify(payload);
    if (editItem.editSignature !== signature) {
      editItem.editOperation = uid();
      editItem.editSignature = signature;
    }
    payload.operation_id = editItem.editOperation;
    const saved = await api("/api/items/" + editItem.id, {
      method: "PUT",
      body: payload,
    });
    items = items.map((item) => (item.id === saved.id ? saved : item));
    renderItems();
    $("detail-dialog").close();
    toast("修改已保存");
    refresh().catch(() => toast("修改已保存，列表暂时无法刷新"));
  } catch (err) {
    if (err.status === 409) $("edit-conflict").classList.remove("hidden");
    editFeedback(err.message + " · 填写与照片已保留", "error");
  } finally {
    lockPhotoEditor(false);
  }
};
$("edit-rebase").onclick = async () => {
  try {
    const latest = (await api("/api/items")).find((i) => i.id === editItem.id);
    if (!latest) throw new Error("物品已不存在");
    editItem.version = latest.version;
    editItem.editSignature = null;
    $("detail-version").textContent = "v" + latest.version;
    $("edit-conflict").classList.add("hidden");
    editFeedback("已读取最新版本。请核对当前填写后再次保存。");
  } catch (e) {
    editFeedback(e.message, "error");
  }
};
$("close-detail").onclick = () => $("detail-dialog").close();
$("close-label").onclick = () => $("label-dialog").close();
$("print-label").onclick = () => window.print();
$("print-all-labels").onclick = () =>
  showLabel(
    locations.filter((l) => !l.system_type && !l.archived).map((l) => l.id),
  );
for (const id of ["search", "filter-location", "filter-state"])
  $(id).addEventListener("input", renderItems);
window.addEventListener("online", () => {
  serverReachable = true;
  network();
});
window.addEventListener("offline", network);
(async () => {
  try {
    db = await openDB();
    network();
    const s = await api("/api/session");
    $("logout").classList.toggle("hidden", !!s.no_auth);
    $("auth-mode").classList.toggle("hidden", !s.no_auth);
    if (s.authenticated || s.no_auth) await start();
    else showLogin();
  } catch (e) {
    showLogin();
    toast(e.message || "浏览器存储不可用，请重试");
  }
})();
