#!/usr/bin/env bash
# Todos los tests que no compilan el kernel.  Uso: kernel/tests/run.sh
# Necesita guix y su daemon; el resto de herramientas las trae `guix shell`.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../.."

tools=(bash coreutils diffutils findutils grep sed gawk tar xz curl jq gnupg git python openssl
  shellcheck actionlint binutils gzip yq)
if [[ -z "${X260_TEST_SHELL:-}" ]]; then
  X260_TEST_SHELL=1 exec guix shell "${tools[@]}" -- "$0"
fi

echo "== shellcheck"
shellcheck -x -P kernel -P SCRIPTDIR kernel/scripts/*.sh kernel/scripts/lib/*.sh \
  kernel/ci/*.sh kernel/tests/run.sh kernel/tests/test-*.sh kernel/channel/x260/aux-files/*.sh
shellcheck -s bash kernel/tests/boot-checks.sh
# Los de la raíz: pool-disks.sh es sh; a los demás los ejecuta bash y no llevan "#!".
shellcheck pool-disks.sh tests/*.sh
shellcheck -s bash torrent-sort.sh wait-for-network.sh web-certificate.sh jellyfin-copies.sh \
  jellyfin-transcodes-clean.sh
shellcheck -x -P SCRIPTDIR packages/*.sh packages/tests/*.sh
echo "== actionlint"
actionlint
echo "== python"
python3 -m unittest test_router_ipv6_sync test_web_certificate test_x260_metrics test_deploy_from_github
echo "== jellyfin"
tests/jellyfin-copies.sh
tests/jellyfin-transcodes-clean.sh
echo "== rtorrent"
tests/torrent-sort.sh
for test in packages/tests/test-*.sh kernel/tests/test-*.sh; do
  echo "== $test"
  bash "$test"
done
echo "todo bien"
