"use strict";
let locationEdit = null,
  locationEditBusy = false;
const locationOperations = new Map();

async function openLocationEditor(id) {
  try {
    await refresh();
    const location = locations.find((l) => l.id === id);
    if (!location) throw new Error("位置已被删除，请刷新列表");
    locationEdit = { ...location };
    $("location-edit-name").value = location.name;
    $("location-edit-code").value = location.code;
    $("location-edit-code").disabled = !!location.system_type;
    // The server checks descendants too, including when another client moves them.
    $("location-edit-parent").innerHTML = locationOptions("顶层位置");
    $("location-edit-parent").querySelector(`option[value="${id}"]`)?.remove();
    $("location-edit-parent").value = location.parent_id || "";
    $("location-archive").textContent = location.archived
      ? "取消归档"
      : "归档位置";
    $("location-delete").classList.toggle("hidden", !!location.system_type);
    $("location-archive").classList.toggle("hidden", !!location.system_type);
    $("location-edit-status").textContent = location.archived
      ? "已归档，已有物品仍可查看。"
      : "";
    $("location-edit-dialog").showModal();
  } catch (e) {
    toast(e.message);
  }
}

async function saveLocation(method, suffix, fields, reason) {
  if (locationEditBusy) return;
  const location = locationEdit;
  const payload = { ...fields, version: location.version, reason };
  const signature = JSON.stringify([location.id, method, suffix, payload]);
  if (!locationOperations.has(signature))
    locationOperations.set(signature, uid());
  payload.operation_id = locationOperations.get(signature);
  locationEditBusy = true;
  $("location-edit-fields").disabled = true;
  $("location-edit-status").textContent = "正在保存…";
  try {
    await api("/api/locations/" + location.id + suffix, {
      method,
      body: payload,
    });
    $("location-edit-dialog").close();
    await refresh();
    toast("位置已更新");
  } catch (e) {
    $("location-edit-status").textContent = e.message;
  } finally {
    locationEditBusy = false;
    $("location-edit-fields").disabled = false;
  }
}

$("location-edit-form").onsubmit = (e) => {
  e.preventDefault();
  saveLocation(
    "PUT",
    "",
    {
      name: $("location-edit-name").value,
      code: $("location-edit-code").value,
      parent_id: $("location-edit-parent").value || null,
    },
    "编辑位置",
  );
};
$("location-archive").onclick = () =>
  saveLocation(
    "POST",
    "/archive",
    { archived: !locationEdit.archived },
    locationEdit.archived ? "取消归档位置" : "归档位置",
  );
$("location-delete").onclick = () => {
  if (confirm("删除位置「" + locationEdit.name + "」？只有空位置可以删除。"))
    saveLocation("DELETE", "", {}, "删除空位置");
};
$("location-edit-close").onclick = () => {
  if (!locationEditBusy) $("location-edit-dialog").close();
};
$("location-edit-dialog").addEventListener("cancel", (e) => {
  if (locationEditBusy) e.preventDefault();
});
