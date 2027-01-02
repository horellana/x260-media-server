#!/usr/bin/env bash
# Todos los tests que no compilan el kernel.  Uso: kernel/tests/run.sh
# Necesita guix y su daemon; el resto de herramientas las trae `guix shell`.  Las pruebas de
# jellyfin-subtitles usan además espacios de nombres sin privilegios (en Ubuntu,
# kernel.apparmor_restrict_unprivileged_userns=0).
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../.."

tools=(bash coreutils diffutils findutils grep sed gawk tar xz curl jq gnupg git python python-numpy
  openssl util-linux shellcheck actionlint binutils gzip yq)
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
# El de producción y el de pruebas (con ganchos), compilados como en el X260.
echo "== jellyfin-subtitles"
package='(load (string-append (getcwd) "/jellyfin-subtitles-package.scm"))'
release=$(guix build -e "(begin $package jellyfin-subtitles)")
hooks=$(guix build -e "(begin $package jellyfin-subtitles/test-hooks)")
export SUBTITLES_RELEASE_BIN=$release/bin/jellyfin-subtitles
export SUBTITLES_BIN=$hooks/bin/jellyfin-subtitles

# Suites independientes, a la vez; la salida de cada una se muestra entera al terminar.
logs=$(mktemp -d)
trap 'rm -rf "$logs"' EXIT
names=() pids=()
start() {
  names+=("$1")
  shift
  "$@" >"$logs/${#pids[@]}" 2>&1 &
  pids+=($!)
}
start python python3 -B -m unittest test_router_ipv6_sync test_web_certificate \
  test_x260_metrics test_deploy_from_github
start "jellyfin-subtitles: descarga" python3 -B -m unittest test_jellyfin_subtitles
start "jellyfin-subtitles: alineador" python3 -B -m unittest test_subtitle_align
start "jellyfin-subtitles: observabilidad" python3 -B -m unittest test_subtitle_observability
start jellyfin-setup tests/jellyfin-setup.sh
start jellyfin-copies tests/jellyfin-copies.sh
start jellyfin-transcodes-clean tests/jellyfin-transcodes-clean.sh
start rtorrent tests/torrent-sort.sh
failed=()
for i in "${!pids[@]}"; do
  status=0
  wait "${pids[i]}" || status=$?
  echo "== ${names[i]}"
  cat "$logs/$i"
  ((status == 0)) || failed+=("${names[i]}")
done
if ((${#failed[@]} > 0)); then
  printf 'falla: %s\n' "${failed[@]}" >&2
  exit 1
fi
for test in packages/tests/test-*.sh kernel/tests/test-*.sh; do
  echo "== $test"
  bash "$test"
done
echo "todo bien"
