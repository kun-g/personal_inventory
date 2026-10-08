#!/bin/zsh
set -eu
cd "${0:A:h}"
exec ./start.command --reload
