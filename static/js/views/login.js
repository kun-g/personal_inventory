'use strict';
/* 有物 · 登录视图
 * 由 app.js 调用 initLogin()，成功登录后回调进入外壳。
 * 只绑定一次，重复调用不会叠加提交监听。
 */

let bound = false;

function initLogin(onAuthenticated) {
  const form = $('login-form');
  const input = $('password');
  const errorBox = $('login-error');
  if (!form || !input || bound) return;
  bound = true;

  const submit = form.querySelector('button[type="submit"]');

  form.addEventListener('submit', async (event) => {
    event.preventDefault();
    if (submit) submit.disabled = true;
    errorBox.classList.add('hidden');
    try {
      await api('/api/login', { method: 'POST', body: { password: input.value } });
      input.value = '';
      onAuthenticated();
    } catch (error) {
      if (error.status === 429) {
        errorBox.textContent = '尝试过于频繁，请稍等片刻再试。';
      } else {
        errorBox.textContent = error.message || '登录失败，请重试';
      }
      errorBox.classList.remove('hidden');
      input.focus();
    } finally {
      if (submit) submit.disabled = false;
    }
  });
}
