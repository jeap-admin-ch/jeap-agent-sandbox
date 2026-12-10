#!/usr/bin/env bash
# Static checks for Python and shell sources; CI runs the same script.
set -euo pipefail
cd "$(dirname "$0")/.."

python3 -m pyflakes sandbox scripts research tests

# Feature entrypoint fragments are sourced by a POSIX sh without a shebang.
mapfile -t fragments < <(git ls-files 'sandbox/*/feature-entrypoint.d/*.sh')
shellcheck --shell=sh "${fragments[@]}"

# Every other script declares its shell in the shebang.
scripts=()
while IFS= read -r file; do
    if [[ "$file" != */feature-entrypoint.d/* ]] && grep -Eq '^#!.*\b(ba)?sh\b' < <(head -n 1 "$file"); then
        scripts+=("$file")
    fi
done < <(git ls-files)
shellcheck "${scripts[@]}"
echo "Static checks passed (${#fragments[@]} fragments, ${#scripts[@]} scripts)."
