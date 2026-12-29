#!/usr/bin/env bash
# Crea la clave con la que el CI firma los kernels: guarda la privada solo como secreto
# de GitHub y la pública en kernel/keys/substitutes.pub.  La ejecuta una persona, una
# vez (o para cambiar la clave).  No muestra la clave privada ni deja copia de ella.
#
# Uso: create-substitute-key.sh
# Necesita guix y gh con la sesión iniciada.
set -euo pipefail

die() {
  echo "create-substitute-key: $*" >&2
  exit 1
}

repository=horellana/x260-media-server
kernel=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)

# Sin esta restricción, cualquier rama podría leer la clave.
branches=$(gh api "repos/$repository/environments/substitutes/deployment-branch-policies" \
  --jq '[.branch_policies[].name] | join(" ")') || die "no existe el entorno substitutes"
[[ "$branches" == master ]] || die "el entorno substitutes admite otras ramas: '$branches'"

# En memoria, no en el disco.
dir=$(mktemp -d "${XDG_RUNTIME_DIR:?}/substitute-key.XXXXXX")
trap 'rm -rf "$dir"' EXIT
guix repl -- "$kernel/scripts/lib/key-pair.scm" "$dir"
[[ -s "$dir/key.sec" && -s "$dir/key.pub" ]] || die "no se pudo crear la clave"
gh secret set SUBSTITUTE_SIGNING_KEY -R "$repository" --env substitutes <"$dir/key.sec"
install -m644 "$dir/key.pub" "$kernel/keys/substitutes.pub"
echo "listo: falta subir kernel/keys/substitutes.pub al repositorio"
