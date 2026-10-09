"use strict";
let recognitionTimer, recognitionJob;
async function loadRecognition(id) {
  clearTimeout(recognitionTimer);
  recognitionJob = null;
  $("recognition-result").textContent = "正在读取识别状态…";
  $("apply-recognition").classList.add("hidden");
  $("recognize").disabled = true;
  try {
    const job = await api("/api/items/" + id + "/recognition");
    if (editItem?.id !== id || !$("detail-dialog").open || editPhotosDirty)
      return;
    recognitionJob = job;
    const pending = job && ["queued", "running"].includes(job.status);
    $("recognize").disabled = pending || !editItem.photos.length;
    $("recognize").textContent = job ? "重新识别 / 重试" : "识别照片";
    if (!job) {
      $("recognition-result").textContent = "尚未识别，点击下方按钮开始。";
      return;
    }
    if (pending) {
      $("recognition-result").textContent =
        job.status === "queued" ? "等待云端识别…" : "云端模型正在识别照片预览…";
      recognitionTimer = setTimeout(() => loadRecognition(id), 3000);
      return;
    }
    if (job.status === "failed") {
      $("recognition-result").textContent = job.error;
      return;
    }
    const c = job.candidate,
      stale = job.version !== editItem.version;
    $("recognition-result").innerHTML =
      `<p><strong>${escapeHTML(c.name)}</strong> · ${escapeHTML(c.category)}</p><p>型号：${escapeHTML(c.model || "无法确认")}</p><p>把握：${{ low: "低", medium: "中", high: "高" }[c.confidence]}（模型自评）</p><p>依据：${escapeHTML(c.evidence)}</p><p>可能用途：${escapeHTML(c.uses)}</p><p>需核对：${escapeHTML(c.uncertainty)}</p><p class="small muted">${stale ? "物品已修改，请重新识别以获取当前版本建议。" : "填入只修改下方表单，检查后点击「保存修改」才会写入库存。数量、位置和实物状态保持原值。"}</p>`;
    $("apply-recognition").classList.toggle("hidden", stale);
  } catch (e) {
    if (editItem?.id === id) {
      $("recognition-result").textContent = e.message;
      $("recognize").disabled = false;
    }
  }
}
$("recognize").onclick = async () => {
  const id = editItem.id;
  $("recognize").disabled = true;
  try {
    await api("/api/items/" + id + "/recognition", {
      method: "POST",
      body: { operation_id: uid() },
    });
    await loadRecognition(id);
  } catch (e) {
    $("recognition-result").textContent = e.message;
    $("recognize").disabled = false;
  }
};
$("apply-recognition").onclick = () => {
  if (
    editPhotosDirty ||
    !recognitionJob ||
    recognitionJob.version !== editItem.version
  )
    return;
  const c = recognitionJob.candidate;
  for (const f of ["name", "model", "category"])
    if (c[f]) $("edit-" + f).value = c[f];
  const note = `AI 识别待核对\n依据：${c.evidence}\n可能用途：${c.uses}\n需核对：${c.uncertainty}`;
  const previous = $("edit-notes").value;
  if (!previous.includes(note))
    $("edit-notes").value = (previous + "\n" + note).trim().slice(0, 5000);
  $("edit-reason").value = "核对 AI 照片识别建议";
  toast("已填入表单，请核对后保存；身份确认需手动选择。");
};
$("detail-dialog").addEventListener("close", () =>
  clearTimeout(recognitionTimer),
);
