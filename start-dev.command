#!/bin/zsh
set -eu
cd "${0:A:h}"
# Shares .inventory.env, proxy trust, HTTPS cookies and public URL with start.command.
exec ./start.command --reload
