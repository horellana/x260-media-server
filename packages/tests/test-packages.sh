#!/usr/bin/env bash
# El recorrido de packages/ con paquetes de mentira, una clave de usar y tirar y sitios que
# son carpetas: compilar, confirmar, firmar y conservar lo que ya estaba publicado.
set -euo pipefail
repo=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
scripts=$repo/packages kernel=$repo/kernel
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
fail() { echo "FALLO: $*" >&2; [[ ! -s "$work/log" ]] || tail -20 "$work/log" >&2; exit 1; }
ok() { echo "bien: $*"; }
refuses() { # MENSAJE ORDEN...: tiene que fallar por eso y no por otra cosa
  local text=$1
  shift
  if "$@" >"$work/log" 2>&1; then fail "debía negarse: $text"; fi
  grep -qF "$text" "$work/log" || fail "se negó por otro motivo, no: $text"
}

mkdir "$work/key"
guix repl -- "$kernel/scripts/lib/key-pair.scm" "$work/key"
export SUBSTITUTE_PUBLIC_KEY=$work/key/key.pub PACKAGES_LIST=$scripts/tests/fake-packages.scm
key=$work/key/key.sec

# Un sitio de partida con un kernel, hecho por el script del kernel.
mkdir "$work/empty"
# shellcheck disable=SC2016 # $output es de Guix
item=$(guix build -e '(begin (use-modules (guix gexp))
  (computed-file "linux-x260-1.0.1" #~(mkdir #$output)))' 2>/dev/null)
"$kernel/scripts/export-kernel.sh" "$work/kernel" "$item"
pinned=$(sed -nE 's/.*\(commit "([0-9a-f]{40})"\).*/\1/p' "$kernel/ci/channels.lock")
jq --arg c "$pinned" '.guix_commit = $c' "$work/kernel/kernel.json" >"$work/json"
mv "$work/json" "$work/kernel/kernel.json"
make_kernel_site() { # SITIO-ACTUAL SALIDA
  SUBSTITUTE_EXPECTED_PATH=$item SUBSTITUTE_CONFIRMED_HASH=$(jq -r .nar_hash "$work/kernel/kernel.json") \
    "$kernel/scripts/make-substitute-site.sh" "$work/kernel" "$key" "$2" "file://$1" 2>"$work/log"
}
make_kernel_site "$work/empty" "$work/site0" || fail "no se pudo hacer el sitio de partida"

build() { # SALIDA SITIO: deja $count y $digest
  "$scripts/build.sh" "$1" "file://$2" guix guix >"$work/out" 2>"$work/log" || fail "build.sh"
  count=$(sed -n 's/^count=//p' "$work/out") digest=$(sed -n 's/^digest=//p' "$work/out")
}
make_site() { # ARTEFACTO SALIDA SITIO
  # Con la umask del workflow
  (umask 077 && PACKAGES_CONFIRMED_DIGEST=$digest \
    "$scripts/make-site.sh" "$1" "$key" "$2" "file://$3" "${guixes[@]}")
}
guixes=(guix)
names() { sed -n 's/^StorePath: .\{44\}//p' "$1"/*.narinfo | sort | tr '\n' ' '; }

build "$work/a1" "$work/site0"
[[ "$count" == 2 ]] || fail "debía compilar 2 paquetes, no $count"
first=$digest
build "$work/a2" "$work/site0"
[[ "$digest" == "$first" ]] || fail "dos compilaciones iguales dan resúmenes distintos"
ok "compila lo que falta, una vez por ruta, y el resumen se repite"

make_site "$work/a1" "$work/site1" "$work/site0" >"$work/log" 2>&1 || fail "make-site.sh"
[[ "$(names "$work/site1")" == "fake-one-1.0 fake-two-2.0 linux-x260-1.0.1 " ]] ||
  fail "el sitio tiene: $(names "$work/site1")"
cmp "$work/site0/kernels.json" "$work/site1/kernels.json" || fail "cambió la lista de kernels"
cmp "$work/site0/index.html" "$work/site1/index.html" || fail "se perdió la página"
for narinfo in "$work"/site1/*.narinfo; do
  guix repl -- "$kernel/scripts/lib/substitute-narinfo.scm" verify "$SUBSTITUTE_PUBLIC_KEY" \
    "$narinfo" || fail "firma no válida: $narinfo"
  [[ -s "$work/site1/$(sed -n 's/^URL: //p' "$narinfo")" ]] || fail "falta el archivo de $narinfo"
done
[[ -z "$(find "$work/site1" ! -perm -o=r -o -type d ! -perm -o=x)" ]] ||
  fail "GitHub Pages no podría leer el sitio"
ok "publica los paquetes y conserva el kernel, con permisos de lectura"

build "$work/a3" "$work/site1"
[[ "$count" == 0 ]] || fail "volvió a compilar lo publicado"
ok "no compila lo que ya está publicado"

make_kernel_site "$work/site1" "$work/site2" || fail "make-substitute-site.sh"
"$scripts/carry-site.sh" packages "file://$work/site1" "$work/site2" 2>"$work/log" ||
  fail "carry-site.sh"
[[ "$(names "$work/site2")" == "$(names "$work/site1")" ]] || fail "publicar un kernel pierde paquetes"
ok "publicar un kernel conserva los paquetes"

# --- lo que no se debe firmar ni copiar ---
digest=$(printf '0%.0s' {1..64})
refuses "no dan lo mismo" make_site "$work/a1" "$work/bad" "$work/site0"
digest=''
refuses "falta la confirmación" make_site "$work/a1" "$work/bad" "$work/site0"
digest=$first
FAKE_VERSION=9 refuses "este commit no compila" make_site "$work/a1" "$work/bad" "$work/site0"
cp -r "$work/a1" "$work/a4"
chmod -R u+w "$work/a4"
for nar in "$work"/a4/*.nar.zst; do echo x >>"$nar"; done
refuses "no cuadra" make_site "$work/a4" "$work/bad" "$work/site0"
[[ ! -e "$work/bad" ]] || fail "dejó un sitio a medias"
ok "no firma lo que no está confirmado, no es de este commit o está alterado"

refuses "publicar borraría el kernel" make_site "$work/a1" "$work/bad" "$work/empty"
cp -r "$work/site1" "$work/broken"
chmod -R u+w "$work/broken"
echo basura >"$work/broken/packages.json"
mkdir "$work/target"
refuses "no se entiende" "$scripts/carry-site.sh" packages "file://$work/broken" "$work/target"
ok "si no entiende el sitio actual, no publica"

cp "$work/site1/packages.json" "$work/broken/packages.json"
one=$(grep -l -- '-fake-one-' "$work"/broken/*.narinfo)
sed -i 's/^NarSize: .*/NarSize: 1/' "$one"
"$scripts/carry-site.sh" packages "file://$work/broken" "$work/target" 2>"$work/log" || fail "carry"
[[ "$(names "$work/target")" == "fake-two-2.0 " ]] || fail "copió algo sin firma válida"
ok "descarta lo que no lleva nuestra firma y conserva lo demás"
rm -r "$work/target"
mkdir "$work/target"
SUBSTITUTE_PUBLIC_KEY=$work/no-existe refuses "nada de" \
  "$scripts/carry-site.sh" packages "file://$work/site1" "$work/target"
ok "si no puede comprobar nada, no publica"

FAKE_DEBUG=1 refuses "varias salidas" "$scripts/build.sh" "$work/bad" "file://$work/site0" guix
ok "no admite un paquete con salidas que no se publicarían"

site=$work/site1
export PACKAGES_KEEP=3
for version in 1.1 1.2 1.3; do
  export FAKE_VERSION=$version
  build "$work/b$version" "$site"
  [[ "$count" == 1 ]] || fail "con la versión $version debía compilar solo uno"
  make_site "$work/b$version" "$work/s$version" "$site" >"$work/log" 2>&1 || fail "make-site $version"
  site=$work/s$version
done
[[ "$(names "$site")" == "fake-one-1.1 fake-one-1.2 fake-one-1.3 fake-two-2.0 linux-x260-1.0.1 " ]] ||
  fail "debían quedar 3 versiones: $(names "$site")"
[[ "$(find "$site/nar" -type f | wc -l)" == "$(find "$site" -name '*.narinfo' | wc -l)" ]] ||
  fail "quedan archivos sin dueño"
ok "retira las rutas más antiguas de cada paquete"

# Otro Guix, para el que fake-one sigue siendo la 1.1, la más antigua.
printf '#!/usr/bin/env bash\nFAKE_VERSION=1.1 exec guix "$@"\n' >"$work/other-guix"
chmod +x "$work/other-guix"
export FAKE_VERSION=1.4 PACKAGES_KEEP=2
build "$work/b1.4" "$site"
guixes=(guix "$work/other-guix")
make_site "$work/b1.4" "$work/s1.4" "$site" >"$work/log" 2>&1 || fail "make-site 1.4"
grep -q 'fake-one-1.1 ' <<<"$(names "$work/s1.4")" || fail "retiró una ruta en uso"
! grep -q 'fake-one-1.2 ' <<<"$(names "$work/s1.4")" || fail "no retiró la que sobraba"
ok "no retira lo que usa alguno de los Guix"

"$scripts/wait-published.sh" "file://$site" "$site" 1 >"$work/log" 2>&1 || fail "wait-published.sh"
refuses "aún no muestra" "$scripts/wait-published.sh" "file://$work/site1" "$site" 1
ok "espera a que el sitio muestre lo desplegado"

# --- los workflows ---
for file in "$repo"/.github/workflows/*.yml; do
  ! grep -q 'actions/deploy-pages@' "$file" ||
    { grep -qE 'packages/(carry-site.sh packages|make-site.sh) ' "$file" &&
      grep -q 'packages/wait-published.sh ' "$file"; } ||
    fail "${file##*/} publica el sitio sin conservar los paquetes"
done
ok "todo workflow que publica el sitio conserva los paquetes"
