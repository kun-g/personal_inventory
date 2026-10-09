// Login view: password form with backend error messages, 429 wait hint.

import { api, ApiError } from './api.js';

export function renderLogin(onSuccess) {
  const view = document.getElementById('login-view');
  const app = document.getElementById('app');
  app.classList.add('hidden');
  view.classList.remove('hidden');
  const form = document.getElementById('login-form');
  const input = document.getElementById('login-password');
  const error = document.getElementById('login-error');
  error.textContent = '';
  form.onsubmit = async event => {
    event.preventDefault();
    error.textContent = '';
    const button = form.querySelector('button[type="submit"]');
    button.disabled = true;
    try {
      await api.post('/api/login', { password: input.value });
      input.value = '';
      onSuccess();
    } catch (err) {
      if (err instanceof ApiError && err.status === 429) error.textContent = '尝试次数较多，请五分钟后重试';
      else error.textContent = err.message || '登录失败';
      input.select();
    } finally {
      button.disabled = false;
    }
  };
  setTimeout(() => input.focus(), 60);
}
