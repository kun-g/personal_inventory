#!/bin/zsh
set -eu
cd "${0:A:h}"
if [[ ! -x .venv/bin/python ]]; then
  echo '请先按 README.md 安装依赖。'
  read '?按回车退出'
  exit 1
fi
if [[ -f .inventory.secrets.env ]] && ! command -v op >/dev/null 2>&1; then
  echo '检测到 .inventory.secrets.env，但未找到 1Password CLI（op）。请安装并登录后重试。' >&2
  read '?按回车退出'
  exit 1
fi
if [[ -f .inventory.env ]]; then
  # Export ordinary configuration as well as the worktree port to Python/op run.
  set -a
  source .inventory.env
  set +a
fi
inventory_port=${INVENTORY_PORT:-8765}
inventory_host=${INVENTORY_HOST:-0.0.0.0}
# Cloudflare Tunnel runs on this Mac. Default to loopback in proxy mode.
if [[ ${INVENTORY_TRUSTED_PROXY:-0} == 1 ]]; then
  inventory_host=${INVENTORY_HOST:-127.0.0.1}
fi
inventory_ip=$(ipconfig getifaddr en0 2>/dev/null || ipconfig getifaddr en1 2>/dev/null || true)
if [[ -z "$inventory_ip" ]]; then
  inventory_ip=127.0.0.1
fi
export INVENTORY_PUBLIC_URL=${INVENTORY_PUBLIC_URL:-"http://${inventory_ip}:${inventory_port}"}
echo "手机访问：${INVENTORY_PUBLIC_URL}"
echo "访问口令文件：${INVENTORY_DATA:-${PWD}/data}/access-code.txt"
if [[ ${INVENTORY_HTTPS:-0} == 1 ]]; then
  echo '已启用 Secure cookie：请使用 HTTPS 地址登录（局域网 HTTP 无法保持登录）。'
fi
echo '保持此窗口打开。按 Ctrl+C 停止服务。'
if [[ -f .inventory.secrets.env ]]; then
  exec op run --env-file .inventory.secrets.env -- .venv/bin/python app.py --host "$inventory_host" --port "$inventory_port" "$@"
fi
exec .venv/bin/python app.py --host "$inventory_host" --port "$inventory_port" "$@"
