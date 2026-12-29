#!/usr/bin/env bash
# Compila el sistema completo de x260.scm, sin instalarlo.
#
# Uso: build-system.sh [DIR_NONGUIX]
#   DIR_NONGUIX  copia del canal nonguix, si el guix que se usa no lo incluye (CI)
# Descarga el kernel, el firmware y los paquetes; las claves de nonguix y del kernel
# tienen que estar autorizadas en guix-daemon o los compilaría.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

load_path=()
if (($# > 0)); then
  load_path=(-L "$1")
fi
urls="https://bordeaux.guix.gnu.org https://ci.guix.gnu.org"
urls+=" https://substitutes.nonguix.org https://horellana.github.io/x260-media-server"
system=$(guix system build "${load_path[@]}" --substitute-urls="$urls" x260.scm)
[[ -e "$system/kernel/bzImage" && -e "$system/initrd" && -e "$system/activate" ]] || {
  echo "build-system: a $system le faltan partes" >&2
  exit 1
}
echo "sistema completo: $system"
