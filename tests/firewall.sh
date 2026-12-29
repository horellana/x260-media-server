#!/usr/bin/env bash
# Comprueba con nft que las reglas del firewall son válidas, sin aplicarlas: trabaja en
# un espacio de red aparte.  Es para el CI: necesita guix, sudo y un kernel con los
# módulos nft_limit y nf_log_syslog, que el del portátil no tiene.  En el portátil, las
# mismas reglas se cargan de verdad en la VM de kernel/scripts/boot-test.sh.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

nft=$(guix build nftables | head -n 1)/sbin/nft
rules=$(mktemp)
trap 'rm -f "$rules"' EXIT
# Los usuarios rtorrent y github-runner solo existen en el X260.
sed -E 's/skuid "(rtorrent|github-runner)"/skuid 0/' x260-nftables.ruleset >"$rules"

sudo modprobe -a nft_limit nf_log_syslog
check() { sudo unshare -n "$nft" -c -f "$rules"; }
check
# Que la comprobación sirve: una regla mal escrita tiene que fallar.
echo 'table inet filter { chain input { tcp dport nada accept; }; }' >>"$rules"
if check 2>/dev/null; then
  echo "firewall: nft aceptó una regla inválida" >&2
  exit 1
fi
echo "firewall: reglas válidas"
