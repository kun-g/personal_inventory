"use strict";
let editPhotos = [],
  editPhotoURLs = [],
  editPhotosDirty = false,
  editPhotosBusy = false;
function resetEditPhotos() {
  editPhotos = editItem.photos.map((id) => ({ id }));
  editPhotosDirty = false;
  $("preview-processing-status").textContent = "";
  $("retry-previews").classList.add("hidden");
  renderEditPhotos();
  editFeedback("修改后请保存");
}
function renderEditPhotos() {
  editPhotoURLs.forEach(URL.revokeObjectURL);
  editPhotoURLs = [];
  $("detail-photos").innerHTML = editPhotos
    .map((p, n) => {
      const url = p.id ? "/photos/" + p.id : URL.createObjectURL(photoBlob(p));
      if (!p.id) editPhotoURLs.push(url);
      return `<div class="photo-wrap"><a href="${escapeHTML(url)}" target="_blank" rel="noopener"><img src="${escapeHTML(url)}" alt="物品照片 ${n + 1}"></a><button type="button" data-edit-remove="${n}" aria-label="删除照片 ${n + 1}">×</button></div>`;
    })
    .join("");
  $("edit-photo-status").textContent =
    `${editPhotos.length} / 8 张 · ${editPhotosDirty ? "照片变更尚未保存" : "实拍照片"}`;
  document.querySelectorAll("[data-edit-remove]").forEach(
    (b) =>
      (b.onclick = () => {
        if (editPhotosBusy) return;
        editPhotos.splice(Number(b.dataset.editRemove), 1);
        photoEditChanged();
      }),
  );
}
let feedbackTimer,
  feedbackStarted = 0,
  feedbackMessage = "",
  activePhotoUpload = null;
function editFeedback(message, state = "idle") {
  const el = $("edit-save-status");
  feedbackMessage = message;
  if (state === "busy") {
    if (!feedbackTimer) {
      feedbackStarted = Date.now();
      feedbackTimer = setInterval(renderEditFeedback, 1000);
    }
  } else {
    clearInterval(feedbackTimer);
    feedbackTimer = null;
  }
  el.dataset.state = state;
  renderEditFeedback();
  $("edit-save").textContent =
    state === "busy"
      ? "正在保存…"
      : state === "error"
        ? "重试保存"
        : "保存修改";
}
function renderEditFeedback() {
  const elapsed = Math.floor((Date.now() - feedbackStarted) / 1000);
  $("edit-save-status").textContent =
    feedbackMessage + (feedbackTimer ? ` · 已等待 ${elapsed} 秒` : "");
}
function photoEditChanged() {
  editPhotosDirty = true;
  renderEditPhotos();
  editFeedback("照片已变更，尚未保存");
  clearTimeout(recognitionTimer);
  $("recognize").disabled = true;
  $("apply-recognition").classList.add("hidden");
  $("recognition-result").textContent =
    "照片已变更，请先保存修改，再识别更新后的照片。";
  if (!$("edit-reason").value) $("edit-reason").value = "补充或删除物品照片";
}
function lockPhotoEditor(busy) {
  editPhotosBusy = busy;
  for (const element of $("edit-form").querySelectorAll(
    "button,input,select,textarea",
  )) {
    if (element.id === "stop-upload") continue;
    if (busy) {
      element.dataset.wasDisabled = element.disabled ? "1" : "0";
      element.disabled = true;
    } else element.disabled = element.dataset.wasDisabled === "1";
  }
  $("close-detail").disabled = busy;
}
async function addEditPhotos(e) {
  if (editPhotosBusy) return;
  const files = [...e.target.files];
  if (!files.length) return;
  lockPhotoEditor(true);
  editFeedback("正在读取所选照片…", "busy");
  try {
    validatePhotos(files, editPhotos.length);
    for (const file of files) {
      const photo = await snapshotPhoto(file);
      photo.draftKey = "edit-photo:" + uid();
      await store("draft", "readwrite", (s) => s.put(photo, photo.draftKey));
      editPhotos.push(photo);
    }
    e.target.value = "";
    photoEditChanged();
  } catch (err) {
    if (editPhotos.some((p) => p.draftKey)) {
      editPhotosDirty = true;
      renderEditPhotos();
    }
    editFeedback(err.message, "error");
  } finally {
    lockPhotoEditor(false);
    if (editPhotosDirty) $("recognize").disabled = true;
  }
}
async function uploadEditPhotos() {
  const ids = [];
  const pending = editPhotos.filter((p) => !p.id).length;
  let uploaded = 0;
  for (const photo of editPhotos) {
    if (!photo.id) {
      const label = `第 ${++uploaded} / ${pending} 张新照片`;
      editFeedback(`正在上传${label}，等待连接…`, "busy");
      const form = new FormData();
      form.append(
        "photo",
        new Blob([await photoBytes(photo)], {
          type: photo.type || "application/octet-stream",
        }),
        photo.name || "photo",
      );
      const bar = $("edit-upload-progress");
      bar.classList.remove("hidden");
      bar.removeAttribute("value");
      activePhotoUpload = uploadPhotoWithProgress(form, (progress) => {
        if (progress.phase === "processing") {
          bar.value = 100;
          editFeedback(`${label}已发送，等待原文件保存确认…`, "busy");
          return;
        }
        const mb = (n) => (n / 1024 / 1024).toFixed(1) + " MB";
        if (progress.total) {
          bar.value = (progress.sent / progress.total) * 100;
          editFeedback(
            `正在上传${label}：${Math.floor(bar.value)}%（${mb(progress.sent)} / ${mb(progress.total)}）`,
            "busy",
          );
        } else
          editFeedback(`正在上传${label}：已发送 ${mb(progress.sent)}`, "busy");
      });
      $("stop-upload").classList.remove("hidden");
      try {
        photo.id = (await activePhotoUpload.promise).id;
      } finally {
        activePhotoUpload = null;
        $("stop-upload").classList.add("hidden");
        bar.classList.add("hidden");
      }
    }
    ids.push(photo.id);
  }
  return ids;
}
$("stop-upload").onclick = () => activePhotoUpload?.cancel();
$("edit-camera-input").onchange = addEditPhotos;
$("edit-album-input").onchange = addEditPhotos;
$("detail-dialog").addEventListener("cancel", (e) => {
  if (editPhotosBusy) e.preventDefault();
});
$("detail-dialog").addEventListener("close", () => {
  clearInterval(feedbackTimer);
  feedbackTimer = null;
  editPhotoURLs.forEach(URL.revokeObjectURL);
  editPhotoURLs = [];
  const keys = editPhotos.map((p) => p.draftKey).filter(Boolean);
  editPhotos = [];
  if (keys.length)
    store("draft", "readwrite", (s) => keys.forEach((k) => s.delete(k))).catch(
      () => {},
    );
});
