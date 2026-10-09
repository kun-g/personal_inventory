#!/bin/zsh
# Orca setup hook: give a new worktree its own data snapshot and a fixed port.
# Usage: worktree_setup.sh <main checkout> <new worktree>
set -eu
root=${1:?main checkout}
tree=${2:?worktree}
[[ "$root" == "$tree" ]] && exit 0

# Copy-on-write snapshot on APFS; never overwrite an existing worktree copy.
if [[ -d "$root/data" && ! -e "$tree/data" ]]; then
  cp -c -R "$root/data" "$tree/data"
fi
if [[ -d "$root/.venv" && ! -e "$tree/.venv" ]]; then
  ln -s "$root/.venv" "$tree/.venv"
fi
if [[ -f "$root/.inventory.secrets.env" && ! -e "$tree/.inventory.secrets.env" ]]; then
  if git -C "$tree" check-ignore -q .inventory.secrets.env; then
    cp -p "$root/.inventory.secrets.env" "$tree/.inventory.secrets.env"
    chmod 600 "$tree/.inventory.secrets.env"
  else
    print -u2 '目标 worktree 未忽略 .inventory.secrets.env，已跳过复制密钥引用文件。'
  fi
fi

if [[ ! -f "$tree/.inventory.env" ]]; then
  # 8765 belongs to main; skip ports claimed by other worktrees or already listening.
  claimed=(8765)
  for wt in $(git -C "$root" worktree list --porcelain | sed -n 's/^worktree //p'); do
    [[ -f "$wt/.inventory.env" ]] && claimed+=($(sed -n 's/^INVENTORY_PORT=//p' "$wt/.inventory.env"))
  done
  port=8766
  while (( ${claimed[(Ie)$port]} )) || lsof -nP -iTCP:$port -sTCP:LISTEN >/dev/null 2>&1; do
    (( port++ ))
  done
  print "INVENTORY_PORT=$port" > "$tree/.inventory.env"
fi
cat "$tree/.inventory.env"
