"use strict";
let previewPollBusy = false;
async function updatePhotoPreviews() {
  if (
    previewPollBusy ||
    document.hidden ||
    $("shell").classList.contains("hidden")
  )
    return;
  previewPollBusy = true;
  try {
    const response = await fetch("/api/photos/status");
    if (!response.ok) return;
    const jobs = await response.json();
    refreshShowcases();
    for (const img of document.querySelectorAll('img[src^="/photos/"]')) {
      const id = img.getAttribute("src").split("/").pop().split("?")[0],
        job = jobs.find((j) => j.id === id);
      if (!job) continue;
      if (job.status === "ready" && img.dataset.previewState !== "ready")
        img.src = "/photos/" + id + "?ready=1";
      if (job.status === "failed" && img.dataset.previewState !== "failed")
        img.src = "/photos/" + id + "?failed=1";
      img.dataset.previewState = job.status;
    }
    if ($("detail-dialog").open) {
      const relevant = jobs.filter((j) =>
        editPhotos.some((p) => p.id === j.id),
      );
      const failed = relevant.filter((j) => j.status === "failed"),
        pending = relevant.filter((j) =>
          ["queued", "running"].includes(j.status),
        );
      $("preview-processing-status").textContent = failed.length
        ? "照片原文件已保存，部分预览生成失败。可以重试，或补选照片。"
        : pending.length
          ? "照片原文件已保存，预览正在后台生成，不影响继续编辑。"
          : "";
      $("retry-previews").classList.toggle("hidden", !failed.length);
      $("retry-previews").onclick = async () => {
        try {
          for (const j of failed)
            await api("/api/photos/" + j.id + "/retry", {
              method: "POST",
              body: { operation_id: uid() },
            });
          $("preview-processing-status").textContent = "已重新安排后台处理";
          $("retry-previews").classList.add("hidden");
        } catch (e) {
          toast(e.message);
        }
      };
    }
  } catch {
    /* Background preview polling must not block editing. */
  } finally {
    previewPollBusy = false;
  }
}
setInterval(updatePhotoPreviews, 2500);
