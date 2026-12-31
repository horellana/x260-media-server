#!/usr/bin/env bash
# El paso de los workflows que compila y comprueba el kernel, ejecutado de verdad con
# guix de mentira: objdump tiene que venir de Guix, no del servidor de GitHub.
set -euo pipefail
export LC_ALL=C
: "${GUIX_ENVIRONMENT:?ejecutar dentro de guix shell (kernel/tests/run.sh)}"

kernel=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
failed=0
fail() { echo "FALLO: $*" >&2; failed=1; }

# El Guix fijado está en el PATH; el más nuevo, donde lo deja newest-guix.sh.
fake_guix() { # ARCHIVO NOMBRE
  mkdir -p "$(dirname "$1")"
  { printf '#!/usr/bin/env bash\nname=%s\n' "$2"; cat <<'GUIX'; } >"$1"
echo "$name $*" >>"$GUIX_LOG"
case $1 in
  whoami) echo "$name" ;;
  build) echo "$WORK/linux-$name" ;;
  shell)
    binutils=0
    while (($# > 0)) && [[ $1 != -- ]]; do
      [[ $1 != binutils* ]] || binutils=1
      shift
    done
    shift
    ((!binutils)) || export PATH=$WORK/guix-binutils:$PATH
    exec "$@"
    ;;
  *) echo "guix de mentira: $*" >&2; exit 64 ;;
esac
GUIX
  chmod +x "$1"
}
fake_guix "$work/pinned/guix" fijado
fake_guix "$work/runner-temp/guix/bin/guix" nuevo
mkdir "$work/guix-binutils" "$work/runner-bin"
printf '#!/bin/sh\necho de-guix\n' >"$work/guix-binutils/objdump"
printf '#!/bin/sh\necho del-runner\n' >"$work/runner-bin/objdump"
mkdir -p "$work/repo/kernel/scripts" "$work/repo/kernel/channel"
cat >"$work/repo/kernel/scripts/check-build.sh" <<'CHECK'
#!/usr/bin/env bash
printf 'objdump=%s\nguix=%s\narg=%s\n' "$(objdump)" "$(guix whoami)" "${1-}" >>"$CHECK_LOG"
exit "${CHECK_STATUS:-0}"
CHECK
chmod +x "$work/repo/kernel/scripts/check-build.sh" "$work/guix-binutils/objdump" \
  "$work/runner-bin/objdump"
export WORK=$work GUIX_LOG=$work/guix.log CHECK_LOG=$work/check.log

# step CHECK_STATUS: ejecuta el paso como GitHub, con bash -e
step() {
  : >"$GUIX_LOG"
  : >"$CHECK_LOG"
  status=0
  (cd "$work/repo" && CHECK_STATUS=$1 RUNNER_TEMP=$work/runner-temp \
    PATH=$work/runner-bin:$work/pinned:$GUIX_ENVIRONMENT/bin \
    bash -e "$work/step.sh") >"$work/output" 2>&1 || status=$?
}

for workflow in kernel-build kernel-update kernel-newest-guix; do
  yq -r '.jobs[].steps[] | select(.run != null) | select(.run | contains("check-build.sh")) | .run' \
    "$kernel/../.github/workflows/$workflow.yml" >"$work/step.sh"
  [[ -s $work/step.sh ]] || { fail "$workflow: ningún paso llama a check-build.sh"; continue; }
  builder=fijado
  [[ $workflow != kernel-newest-guix ]] || builder=nuevo

  step 0
  ((status == 0)) || { cat "$work/output" >&2; fail "T27 $workflow: el paso falló"; }
  grep -qx 'objdump=de-guix' "$CHECK_LOG" ||
    fail "T27 $workflow: check-build.sh no usa el objdump de Guix ($(grep '^objdump=' "$CHECK_LOG"))"
  grep -qx "arg=$work/linux-$builder" "$CHECK_LOG" ||
    fail "T27 $workflow: check-build.sh no recibe la ruta del kernel"

  if [[ $workflow == kernel-newest-guix ]]; then
    grep -q '^fijado shell .*binutils' "$GUIX_LOG" ||
      fail "T28: las herramientas no salen del Guix fijado"
    ! grep -q '^nuevo shell ' "$GUIX_LOG" || fail "T28: guix shell lo hace el Guix nuevo"
    grep -q '^nuevo build ' "$GUIX_LOG" || fail "T28: el kernel no lo compila el Guix nuevo"
    ! grep -q '^fijado build ' "$GUIX_LOG" || fail "T28: el Guix fijado también compila"
    grep -qx 'guix=nuevo' "$CHECK_LOG" || fail "T28: check-build.sh no ve el Guix nuevo"
  fi

  step 1
  grep -q '^arg=' "$CHECK_LOG" || fail "T29 $workflow: no se ejecutó check-build.sh"
  ((status != 0)) || fail "T29 $workflow: el paso ignora el fallo de check-build.sh"
done

exit "$failed"
