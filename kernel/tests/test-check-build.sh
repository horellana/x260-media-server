#!/usr/bin/env bash
# check-build.sh distingue un kernel ajustado a Skylake de uno genérico por sus
# instrucciones.  Con un kernel de mentira ensamblado aquí y una clave de usar y tirar.
set -euo pipefail
export LC_ALL=C
: "${GUIX_ENVIRONMENT:?ejecutar dentro de guix shell (kernel/tests/run.sh)}"

kernel=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
work=$(mktemp -d)
trap 'GNUPGHOME=$work/gpg gpgconf --kill all 2>/dev/null || true; rm -rf "$work"' EXIT
failed=0
fail() { echo "FALLO: $*" >&2; failed=1; }

repo=$work/repo
mkdir "$repo"
cp -R "$kernel" "$repo/kernel"
sed -i 's/^(define %linux-version .*/(define %linux-version "7.3.11")/' \
  "$repo/kernel/channel/x260/linux.scm"

# El tar del código, firmado con una clave propia
export GNUPGHOME=$work/gpg
mkdir -m 700 "$GNUPGHOME"
gpg --batch --quiet --passphrase '' --quick-gen-key kernel@example.invalid ed25519 sign never 2>/dev/null
gpg --export >"$repo/kernel/keys/kernel-org.gpg"
echo hola >"$work/Makefile"
tar -cf "$work/linux.tar" -C "$work" Makefile
xz -c "$work/linux.tar" >"$work/linux.tar.xz"
sign=$repo/kernel/keys/signatures/linux-7.3.11.tar.sign
rm -f "$sign"
gpg --batch --quiet --detach-sign -o "$sign" "$work/linux.tar"
export FAKE_SOURCE=$work/linux.tar.xz

# Un guix que solo da el código, y las herramientas de `guix shell' una a una para
# poder quitar objdump sin que aparezca el del equipo.
mkdir "$work/bin" "$work/tools"
cat >"$work/bin/guix" <<'GUIX'
#!/bin/sh
[ "$1 $2" = "build -S" ] || { echo "guix de mentira: $*" >&2; exit 64; }
echo "$FAKE_SOURCE"
GUIX
chmod +x "$work/bin/guix"
ln -s "$GUIX_ENVIRONMENT"/bin/* "$work/tools/"

# image NOMBRE: un kernel con el ensamblador que llega por la entrada estándar
image() {
  local out=$work/$1
  mkdir -p "$out/lib/modules/7.3.11-x260"
  {
    printf '.intel_syntax noprefix\n.text\n.globl _start\n_start:\n'
    cat
    printf '.section .note.GNU-stack,"",@progbits\n'
  } >"$work/$1.s"
  as -o "$work/$1.o" "$work/$1.s"
  ld -e 0 -o "$work/$1.elf" "$work/$1.o"
  nm -n "$work/$1.elf" >"$out/System.map"
  { head -c 1024 /dev/zero | tr '\0' S; gzip -nc "$work/$1.elf"; } >"$out/bzImage"
}

# check SALIDA-DEL-KERNEL [PATH]: deja status, output, pass y bad (las líneas «cpu»)
check() {
  status=0
  output=$(PATH=${2:-$work/bin:$work/tools} bash "$repo/kernel/scripts/check-build.sh" "$1" 2>&1) ||
    status=$?
  pass=$(grep '^PASS cpu:' <<<"$output" || true)
  bad=$(grep '^FAIL cpu:' <<<"$output" || true)
}
rejected() { # CASO
  ((status == 1)) || fail "$1: salió con $status en vez de 1"
  [[ -n $bad ]] || fail "$1: falta la línea FAIL cpu:"
  [[ -z $pass ]] || fail "$1: dio PASS cpu:"
}
accepted() { # CASO
  ((status == 0)) || { echo "$output" >&2; fail "$1: salió con $status"; }
  [[ -n $pass && -z $bad ]] || fail "$1: falta PASS cpu:"
}

# Fuera de zstd: shlx 2, sarx 1, shrx 1, mulx 3 (BMI2 7) y movbe 2.  after_huf empieza
# justo donde acaba la de HUF, y con un movbe.
image good <<'ASM'
shlx rax, rbx, rcx
shlx rdx, rsi, rdi
sarx rax, rbx, rcx
shrx rax, rbx, rcx
mulx rax, rdx, rbx
mulx rax, rdx, rbx
movbe eax, [rdi]
ret
HUF_decompress:
shlx rax, rbx, rcx
mulx rax, rdx, rbx
movbe eax, [rdi]
ret
.globl after_huf
after_huf:
movbe [rdi], rax
mulx rax, rdx, rbx
ret
ASM
check "$work/good"
accepted T19
for count in 'BMI2 7' 'movbe 2' 'mulx 3'; do
  grep -qE "$count([^0-9]|\$)" <<<"$pass" || fail "T19: PASS cpu: no dice «$count»: $pass"
done

image zstd <<'ASM'
ret
HUF_decompress:
shlx rax, rbx, rcx
mulx rax, rdx, rbx
movbe eax, [rdi]
ret
FSE_decompress:
shlx rax, rbx, rcx
mulx rax, rdx, rbx
movbe eax, [rdi]
ret
ZSTD_decompress.llvm.123:
shlx rax, rbx, rcx
mulx rax, rdx, rbx
movbe eax, [rdi]
ret
.globl mulx_tabla
mulx_tabla:
add rax, rbx
ret
ASM
check "$work/zstd"
rejected T20

image no-movbe <<'ASM'
shlx rax, rbx, rcx
mulx rax, rdx, rbx
ret
ASM
check "$work/no-movbe"
rejected T21
grep -qw movbe <<<"$bad" || fail "T21: no nombra movbe"
! grep -qw mulx <<<"$bad" || fail "T21: nombra mulx, que sí está"

image no-mulx <<'ASM'
shlx rax, rbx, rcx
movbe eax, [rdi]
ret
ASM
check "$work/no-mulx"
rejected T21
grep -qw mulx <<<"$bad" || fail "T21: no nombra mulx"
! grep -qw movbe <<<"$bad" || fail "T21: nombra movbe, que sí está"

# T22: cada cosa que falta, con su mensaje
messages=()
for missing in bzImage System.map ELF; do
  rm -rf "$work/broken"
  cp -R "$work/good" "$work/broken"
  if [[ $missing == ELF ]]; then
    echo 'esto no es un ELF' | gzip -n >"$work/broken/bzImage"
  else
    rm "$work/broken/$missing"
  fi
  check "$work/broken"
  rejected "T22 ($missing)"
  grep -qF -- "$missing" <<<"$bad" || fail "T22: el mensaje no nombra $missing"
  messages+=("$bad")
done
[[ $(printf '%s\n' "${messages[@]}" | grep . | sort -u | wc -l) == 3 ]] ||
  fail "T22: los tres casos no dan tres mensajes distintos"

mkdir "$work/no-objdump"
ln -s "$GUIX_ENVIRONMENT"/bin/* "$work/no-objdump/"
rm "$work/no-objdump/objdump"
check "$work/good" "$work/bin:$work/no-objdump"
rejected T23
grep -qw objdump <<<"$bad" || fail "T23: el mensaje no nombra objdump"

mkdir "$work/broken-objdump"
printf '#!/bin/sh\n"%s" "$@"\nexit 1\n' "$GUIX_ENVIRONMENT/bin/objdump" >"$work/broken-objdump/objdump"
chmod +x "$work/broken-objdump/objdump"
check "$work/good" "$work/broken-objdump:$work/bin:$work/tools"
rejected T24

# T25: una comprobación que falla no impide las demás
cp "$sign" "$work/good.sign"
echo basura >"$sign"
mkdir "$work/empty"
check "$work/empty"
cp "$work/good.sign" "$sign"
((status == 1)) || fail "T25: salió con $status en vez de 1"
for name in signature modules cpu; do
  grep -q "^FAIL $name:" <<<"$output" || fail "T25: falta FAIL $name:"
done

# T26: los bytes de una cabecera gzip pueden aparecer antes del kernel comprimido
cp -R "$work/good" "$work/false-header"
{ printf 'SSSS\x1f\x8b\x08\x00basura'; gzip -nc "$work/good.elf"; } >"$work/false-header/bzImage"
check "$work/false-header"
accepted T26

exit "$failed"
