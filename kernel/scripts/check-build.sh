#!/usr/bin/env bash
# Usage: check-build.sh KERNEL_OUT
# Checks a built kernel: the source tarball's detached signature against the
# pinned kernel.org keyring (offline), the kernel's modules directory, and that
# the image is tuned for Skylake: BMI2 instructions, at least one movbe and at
# least one mulx outside zstd's HUF_/FSE_/ZSTD_ functions.  Needs objdump in
# PATH.  All checks always run; exit 1 if any fails.
set -uo pipefail
(($# == 1)) || { echo "usage: ${0##*/} KERNEL_OUT" >&2; exit 2; }
kernel_out=$1
repo=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
cd "$repo" || exit 1
# shellcheck source=scripts/lib/kernel-release.sh
. "$repo/scripts/lib/kernel-release.sh"

linux_scm=$repo/channel/x260/linux.scm
failed=0
fail() { printf 'FAIL %s\n' "$1"; failed=1; }

version=$(command sed -n -E 's/^.*\(define[[:space:]]+%linux-version[[:space:]]+"([^"]*)".*$/\1/p' "$linux_scm" 2>/dev/null | head -n 1)
release=$(kernel_release "$linux_scm") || release=''

check_signature() {
  local src sig tmp
  [[ -n "$version" ]] || { fail "signature: cannot read the kernel version from $linux_scm"; return; }
  sig=$repo/keys/signatures/linux-$version.tar.sign
  [[ -f "$sig" ]] || { fail "signature: missing $sig"; return; }
  src=$(guix build -S -L "$repo/channel" linux-x260 | tail -n 1)
  [[ -f "$src" ]] || { fail "signature: no source tarball from guix build -S (got '$src')"; return; }
  tmp=$(mktemp -d)
  if ! xz -dc "$src" >"$tmp/linux.tar" 2>/dev/null; then
    fail "signature: cannot decompress $src"
  elif GNUPGHOME=$tmp gpgv --keyring "$repo/keys/kernel-org.gpg" "$sig" "$tmp/linux.tar" >"$tmp/gpgv.log" 2>&1; then
    printf 'PASS signature: linux-%s.tar verified against keys/kernel-org.gpg\n' "$version"
  else
    fail "signature: linux-$version.tar does not verify against keys/kernel-org.gpg"
    command sed 's/^/  /' "$tmp/gpgv.log"
  fi
  rm -rf "$tmp"
}

check_modules() {
  local dir
  if [[ -z "$release" ]]; then
    fail "modules: cannot derive the kernel release from $linux_scm (expected lib/modules/<release>)"
    return
  fi
  dir=$kernel_out/lib/modules/$release
  if [[ -d "$dir" ]]; then
    printf 'PASS modules: %s\n' "$dir"
  else
    fail "modules: missing directory $dir (expected lib/modules/$release)"
  fi
}

# The bzImage embeds the kernel ELF as a gzip stream behind the setup code: try
# each gzip header offset until one gives an ELF.  Each BMI2 or movbe mnemonic is
# mapped to the nearest preceding text symbol of System.map.  Hits inside HUF_*,
# FSE_* and ZSTD_* do not count: zstd picks that code at run time, so a generic
# build has it too.
check_cpu() {
  local img map tmp off counts found=0 bmi2 movbe mulx
  img=$kernel_out/bzImage
  map=$kernel_out/System.map
  [[ -f "$img" ]] || { fail "cpu: missing kernel image $img"; return; }
  [[ -f "$map" ]] || { fail "cpu: missing symbol table $map"; return; }
  command -v objdump >/dev/null || { fail "cpu: objdump not found (guix shell binutils)"; return; }
  tmp=$(mktemp -d)
  while IFS=: read -r off _; do
    tail -c +"$((off + 1))" "$img" | gzip -dc >"$tmp/vmlinux" 2>/dev/null
    if [[ "$(head -c 4 "$tmp/vmlinux" 2>/dev/null)" == $'\x7f'ELF ]]; then
      found=1
      break
    fi
  done < <(LC_ALL=C grep -obUaP '\x1f\x8b\x08' "$img")
  if ((!found)); then
    fail "cpu: cannot extract a gzip-compressed ELF from $img"
  elif ! counts=$(objdump -d --no-show-raw-insn "$tmp/vmlinux" 2>"$tmp/objdump.log" |
    awk -F'\t' -v map="$map" '
      function pad(h) { return substr("0000000000000000", length(h) + 1) tolower(h) }
      BEGIN {
        while ((getline line < map) > 0) {
          split(line, f, " ")
          if (f[2] == "t" || f[2] == "T") { addr[++ns] = pad(f[1]); name[ns] = f[3] }
        }
      }
      $2 ~ /^(shlx|sarx|shrx|mulx|movbe)[[:space:]]/ {
        ins = $2; sub(/[[:space:]].*$/, "", ins)
        a = $1; sub(/^[[:space:]]+/, "", a); sub(/:.*$/, "", a); a = pad(a)
        lo = 1; hi = ns; s = 0
        while (lo <= hi) {
          mid = int((lo + hi) / 2)
          if (addr[mid] <= a) { s = mid; lo = mid + 1 } else hi = mid - 1
        }
        if (s > 0 && name[s] ~ /^(HUF_|FSE_|ZSTD_)/) next
        if (ins == "movbe") mb++
        else { n++; if (ins == "mulx") mx++ }
      }
      END { print n + 0, mb + 0, mx + 0 }'); then
    fail "cpu: objdump failed on the kernel in $img"
  else
    read -r bmi2 movbe mulx <<<"$counts"
    if ((bmi2 > 0 && movbe > 0 && mulx > 0)); then
      printf 'PASS cpu: outside zstd, BMI2 %s, movbe %s, mulx %s\n' "$bmi2" "$movbe" "$mulx"
    else
      ((bmi2 > 0)) || fail "cpu: no BMI2 instruction outside zstd in $img"
      ((movbe > 0)) || fail "cpu: no movbe outside zstd in $img"
      ((mulx > 0)) || fail "cpu: no mulx outside zstd in $img"
    fi
  fi
  rm -rf "$tmp"
}

check_signature
check_modules
check_cpu
exit "$failed"
