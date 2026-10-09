'use strict';
/* 有物 · 启动与外壳逻辑
 * 依赖 core.js 提供的 api / on / toast / switchView / initRuntime 等。
 */

const BADGE_INTERVAL_MS = 15000;

let badgeTimer = null;

function showLogin() {
  $('login').classList.remove('hidden');
  $('shell').classList.add('hidden');
  $('password')?.focus({ preventScroll: true });
}

function showShell() {
  $('login').classList.add('hidden');
  $('shell').classList.remove('hidden');
}

/* 顶栏网络状态 */
function setNetwork({ offline }) {
  const pill = $('network');
  if (!pill) return;
  pill.classList.toggle('pill--offline', offline);
  pill.classList.toggle('pill--online', !offline);
  pill.textContent = offline ? '已断开' : '已连接';
}

/* 待整理角标：未入库且照片未全部关联已有库存的候选 */
function pendingCount(batches) {
  let count = 0;
  for (const batch of batches || []) {
    const links = batch.existing_links || {};
    for (const candidate of batch.candidates || []) {
      if (candidate.saved) continue;
      const photos = candidate.photos || [];
      const allLinked = photos.length > 0 && photos.every((p) => (links[p] || []).length > 0);
      if (!allLinked) count += 1;
    }
  }
  return count;
}

async function refreshBadge() {
  if (document.hidden) return;
  try {
    const batches = await api('/api/batches');
    const badge = $('review-badge');
    if (!badge) return;
    const count = pendingCount(batches);
    badge.textContent = count > 99 ? '99+' : String(count);
    badge.classList.toggle('hidden', count === 0);
  } catch (error) {
    // 离线或未认证时保持现有角标，不打扰用户
  }
}

function startBadgePolling() {
  if (badgeTimer) return;
  refreshBadge();
  badgeTimer = setInterval(refreshBadge, BADGE_INTERVAL_MS);
}

function stopBadgePolling() {
  if (badgeTimer) { clearInterval(badgeTimer); badgeTimer = null; }
}

/* 登录成功后的外壳入口 */
async function enterShell() {
  showShell();
  stopBadgePolling();

  const params = new URLSearchParams(location.search);
  const locationId = params.get('location');
  if (locationId) {
    await switchView('inventory', { location: locationId });
  } else {
    await switchView('review');
  }

  // 进入外壳后拉取位置/物品/批次，并启动待整理角标轮询
  refresh().catch(() => {});
  startBadgePolling();
}

async function boot() {
  await initRuntime();

  // 网络状态
  on('network', setNetwork);

  // 会话失效时回到登录页
  on('unauthorized', () => {
    stopBadgePolling();
    showLogin();
  });

  // 退出登录
  $('logout')?.addEventListener('click', async () => {
    try { await api('/api/logout', { method: 'POST' }); } catch (error) { /* 忽略 */ }
    stopBadgePolling();
    showLogin();
  });

  // 底部导航
  for (const button of $$('nav [data-view]')) {
    button.addEventListener('click', () => switchView(button.dataset.view));
  }

  // 登录表单（只绑定一次）
  initLogin(enterShell);

  // 会话检查
  try {
    const session = await api('/api/session');
    $('auth-mode').classList.toggle('hidden', !session.no_auth);
    if (session.authenticated) {
      await enterShell();
    } else {
      showLogin();
    }
  } catch (error) {
    // 服务器不可达：仍展示登录页，网络状态由 core 广播
    showLogin();
  }
}

boot();
