#!/usr/bin/env bash
# El sitio de sustitutos con un kernel de mentira y una clave de usar y tirar: exportar,
# firmar, comprobar y conservar el kernel anterior.
set -euo pipefail

kernel=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
fail() { echo "FALLO: $*" >&2; exit 1; }

fake() { # VERSIÓN: un paquete con el nombre del kernel y nada más
  guix build -e "(begin (use-modules (guix gexp))
    (computed-file \"linux-x260-$1\" #~(mkdir #\$output)))" 2>/dev/null
}
pinned=$(sed -nE 's/.*\(commit "([0-9a-f]{40})"\).*/\1/p' "$kernel/ci/channels.lock")

mkdir "$work/key" "$work/empty"
guix repl -- "$kernel/scripts/lib/key-pair.scm" "$work/key"
export SUBSTITUTE_PUBLIC_KEY=$work/key/key.pub

publish() { # VERSIÓN SITIO-ACTUAL SALIDA
  local item artifact=$work/artifact-$1
  item=$(fake "$1")
  "$kernel/scripts/export-kernel.sh" "$artifact" "$item"
  # En local, Guix no es el fijado; en CI sí.
  jq --arg c "$pinned" '.guix_commit = $c' "$artifact/kernel.json" >"$work/json"
  mv "$work/json" "$artifact/kernel.json"
  SUBSTITUTE_EXPECTED_PATH=$item SUBSTITUTE_CONFIRMED_HASH=$(jq -r .nar_hash "$artifact/kernel.json") \
    "$kernel/scripts/make-substitute-site.sh" "$artifact" "$work/key/key.sec" "$3" "file://$2"
}

publish 1.0.1 "$work/empty" "$work/site1" 2>/dev/null
publish 1.0.2 "$work/site1" "$work/site2"
[[ "$(jq '.kernels | length' "$work/site2/kernels.json")" == 2 ]] || fail "se perdió el kernel anterior"
for narinfo in "$work"/site2/*.narinfo; do
  guix repl -- "$kernel/scripts/lib/substitute-narinfo.scm" verify "$SUBSTITUTE_PUBLIC_KEY" "$narinfo" ||
    fail "firma no válida: $narinfo"
done
grep -q 'linux-x260-1.0.2' "$work/site2/index.html" || fail "la página no nombra el kernel"

# Un hash distinto del confirmado no se firma
if SUBSTITUTE_EXPECTED_PATH=$(fake 1.0.2) SUBSTITUTE_CONFIRMED_HASH=sha256:$(printf '0%.0s' {1..52}) \
  "$kernel/scripts/make-substitute-site.sh" "$work/artifact-1.0.2" "$work/key/key.sec" \
  "$work/site3" "file://$work/empty" 2>/dev/null; then
  fail "firmó un hash sin confirmar"
fi
[[ ! -e "$work/site3" ]] || fail "dejó un sitio a medias"
