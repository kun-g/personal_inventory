"use strict";
let showcaseDetail = null;
const showcaseOperations = new Map();
async function loadShowcase(id) {
  $("showcase-options").textContent = "加载中";
  $("showcase-status").textContent = "";
  try {
    const data = await api("/api/items/" + id + "/showcase");
    if (editItem?.id !== id) return;
    showcaseDetail = data;
    $("showcase-options").innerHTML =
      '<div class="showcase-options">' +
      data.candidates
        .map((c, n) => {
          const kind = c.kind,
            label = {
              cutout: "自动抠图",
              original: "实拍原图",
              reference: "官方参考图",
              generated: "AI 生成",
            }[kind];
          const photo = c.photo_id;
          const url =
            c.url || "/photos/" + photo + (kind === "cutout" ? "" : "");
          const selected =
            data.current.kind === kind &&
            (c.id
              ? data.current.candidate_id === c.id
              : data.current.photo_id === photo);
          const safeSource =
            c.source_url && /^https?:\/\//i.test(c.source_url)
              ? c.source_url
              : null;
          return `<div class="showcase-option"><div class="${kind === "cutout" ? "showcase " + categoryBackground(editItem.category) : ""}"><img src="${escapeHTML(url)}" alt="${label}"></div><p><strong>${label}</strong>${selected ? " · 当前" : ""}</p>${safeSource ? `<a href="${escapeHTML(safeSource)}" target="_blank" rel="noopener noreferrer">${escapeHTML(c.source || "查看官方来源")} ↗</a>` : ""}<button class="secondary" data-showcase-choice="${n}" ${(c.preview_status || c.status) !== "ready" ? "disabled" : ""}>${selected ? "已采用" : "采用这张"}</button>${kind === "cutout" ? `<button class="text-button" data-cutout-retry="${escapeHTML(photo)}">重新抠图</button>` : ""}</div>`;
        })
        .join("") +
      "</div>";
    for (const button of $("showcase-options").querySelectorAll(
      "[data-showcase-choice]",
    ))
      button.onclick = async () => {
        const c = data.candidates[Number(button.dataset.showcaseChoice)],
          payload = {
            kind: c.kind,
            version: data.current.version,
            confirmed_by_user: true,
            reason: "用户选择展示图",
            ...(c.kind === "reference" || c.kind === "generated"
              ? { candidate_id: c.id }
              : { photo_id: c.photo_id }),
          };
        const signature = JSON.stringify([id, payload]);
        if (!showcaseOperations.has(signature))
          showcaseOperations.set(signature, uid());
        payload.operation_id = showcaseOperations.get(signature);
        button.disabled = true;
        try {
          await api("/api/items/" + id + "/showcase", {
            method: "PUT",
            body: payload,
          });
          await loadShowcase(id);
          await refreshShowcases();
          toast("展示图已更新");
        } catch (e) {
          $("showcase-status").textContent = e.message;
          button.disabled = false;
        }
      };
    for (const button of $("showcase-options").querySelectorAll(
      "[data-cutout-retry]",
    ))
      button.onclick = async () => {
        button.disabled = true;
        try {
          await api("/api/items/" + id + "/showcase/retry", {
            method: "POST",
            body: {
              photo_id: button.dataset.cutoutRetry,
              operation_id: uid(),
              reason: "用户要求重新抠图",
            },
          });
          $("showcase-status").textContent = "已安排重新抠图";
        } catch (e) {
          $("showcase-status").textContent = e.message;
        } finally {
          button.disabled = false;
        }
      };
  } catch (e) {
    $("showcase-options").textContent = e.message;
  }
}
