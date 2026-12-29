#!/usr/bin/env bash
# Todos los tests que no compilan el kernel.  Uso: kernel/tests/run.sh
# Necesita guix y su daemon; el resto de herramientas las trae `guix shell`.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../.."

tools=(bash coreutils findutils grep sed gawk tar xz curl jq gnupg git python openssl
  shellcheck actionlint)
if [[ -z "${X260_TEST_SHELL:-}" ]]; then
  X260_TEST_SHELL=1 exec guix shell "${tools[@]}" -- "$0"
fi

echo "== shellcheck"
shellcheck -x -P kernel -P SCRIPTDIR kernel/scripts/*.sh kernel/scripts/lib/*.sh \
  kernel/ci/*.sh kernel/tests/run.sh kernel/tests/test-*.sh kernel/channel/x260/aux-files/*.sh
shellcheck -s bash kernel/tests/boot-checks.sh
echo "== actionlint"
actionlint
echo "== python"
python3 -m unittest test_router_ipv6_sync test_web_certificate test_x260_metrics
for test in kernel/tests/test-*.sh; do
  echo "== $test"
  bash "$test"
done
echo "todo bien"
