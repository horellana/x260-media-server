#!/usr/bin/env bash
# Genera x260.defconfig a partir de una configuración base y de las listas de esta
# kernel/: builtin-options.list, modules.list y trim.config.
#
# Uso: configure.sh FUENTES BASE [SALIDA]
#   FUENTES  carpeta con el código del kernel, descomprimido; se modifica su .config
#   BASE     configuración de partida (la de Guix, o el propio x260.defconfig)
#   SALIDA   dónde escribir el resultado (por defecto, el x260.defconfig del paquete)
#
# Necesita make, clang, lld, llvm, gcc, flex, bison, bc, perl, elfutils y openssl
# (manifest-kernel.scm).  El defconfig solo se reemplaza si todo salió bien.
set -euo pipefail

here=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)

die() {
  echo "configure: $*" >&2
  exit 1
}

(($# == 2 || $# == 3)) || { echo "uso: ${0##*/} FUENTES BASE [SALIDA]" >&2; exit 2; }
source_dir=$(cd "$1" && pwd)
base=$2
out=${3:-$here/channel/x260/aux-files/x260.defconfig}
config=$source_dir/.config
[[ -f $source_dir/Kconfig ]] || die "no hay código del kernel en $source_dir"
[[ -f $base ]] || die "no existe la configuración base: $base"
# Sin ellas Kconfig cree que compila otro compilador y quita el LTO sin avisar.
for tool in clang ld.lld llvm-ar llvm-nm; do
  command -v "$tool" >/dev/null || die "falta $tool: usar guix shell -m kernel/manifest-kernel.scm"
done

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

# Sin entrada estándar, las opciones nuevas toman su valor por defecto.
kmake() {
  make -C "$source_dir" LLVM=1 "$@" >&2 </dev/null || die "falló make $*"
}

# merge FRAGMENTO: lo que fija el fragmento sustituye a lo que hubiera.
merge() {
  awk '
    function sym(line) {
      if (match(line, /^CONFIG_[A-Za-z0-9_]+=/)) return substr(line, 1, RLENGTH - 1)
      if (match(line, /^# CONFIG_[A-Za-z0-9_]+ is not set$/)) return substr(line, 3, RLENGTH - 13)
      return ""
    }
    FILENAME == ARGV[1] { s = sym($0); if (s != "") { merged[s] = 1; order[++n] = $0 } ; next }
    { s = sym($0); if (s == "" || !(s in merged)) print }
    END { for (i = 1; i <= n; i++) print order[i] }
  ' "$1" "$config" >"$work/merged"
  cp "$work/merged" "$config"
}

# Primera palabra de cada línea, sin comentarios.
names() {
  sed -e 's/#.*//' "$1" | awk 'NF { print $1 }'
}

names "$here/builtin-options.list" >"$work/builtin.names"
sed 's/.*/CONFIG_&=y/' "$work/builtin.names" >"$work/builtin.config"
{
  echo "Module                  Size  Used by"
  names "$here/modules.list" | tr - _ | sort -u | sed 's/$/ 1 0/'
} >"$work/lsmod"

# Todo lo que puede ser módulo pasa a serlo, salvo la lista.  yes2modconfig quita
# subopciones de lo que convierte, así que los módulos se ponen encima de la
# configuración anterior.
to_modules() {
  kmake olddefconfig
  cp "$config" "$work/previous"
  kmake yes2modconfig
  sed -n '/^CONFIG_[A-Za-z0-9_]*=m$/p' "$config" >"$work/modules.config"
  cp "$work/previous" "$config"
  merge "$work/modules.config"
  merge "$work/builtin.config"
  kmake olddefconfig
}

trim() {
  merge "$here/trim.config"
  kmake olddefconfig
}

cp "$base" "$config"
chmod u+w "$config"
trim
to_modules
# Quita los módulos que no están en la lista.
kmake "LSMOD=$work/lsmod" localmodconfig
trim
# Un recorte puede liberar opciones que otra obligaba a tener dentro.
to_modules
trim

failed=0
while read -r name; do
  grep -qx "CONFIG_$name=y" "$config" || { echo "no quedó dentro del kernel: $name" >&2; failed=1; }
done <"$work/builtin.names"
while IFS= read -r line; do
  case $line in
    CONFIG_*=*) grep -qxF -- "$line" "$config" || { echo "trim.config no se cumple: $line" >&2; failed=1; } ;;
    "# CONFIG_"*" is not set")
      name=${line#\# }; name=${name%% *}
      ! grep -q "^$name=" "$config" || { echo "trim.config no se cumple: $line" >&2; failed=1; } ;;
  esac
done <"$here/trim.config"
((failed == 0)) || die "la configuración no quedó como se pide"

kmake savedefconfig
[[ -s $source_dir/defconfig ]] || die "savedefconfig no escribió nada"
cat "$source_dir/defconfig" >"$out"
echo "configure: $(grep -c '=y$' "$config") opciones dentro y $(grep -c '=m$' "$config") módulos"
