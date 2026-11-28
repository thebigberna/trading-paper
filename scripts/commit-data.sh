#!/usr/bin/env bash
# Salva i file in data/ nel repository. Più bot possono scrivere insieme:
# in caso di conflitto riprendo le modifiche degli altri e riprovo.
set -euo pipefail
msg="$1"
git config user.name "trading-bot"
git config user.email "trading-bot@users.noreply.github.com"
git add data/
git diff --cached --quiet && { echo "Niente da salvare."; echo "changed=false" >> "${GITHUB_OUTPUT:-/dev/null}"; exit 0; }
git commit -m "$msg"
for i in 1 2 3 4 5; do
  git pull --rebase -q && git push -q && { echo "changed=true" >> "${GITHUB_OUTPUT:-/dev/null}"; exit 0; }
  sleep $((i * 5))
done
echo "Impossibile salvare i dati dopo 5 tentativi" >&2
exit 1
