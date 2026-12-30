#!/usr/bin/env bash
# La receta usa Clang y lld, ajustados a Skylake: se evalúa de verdad, sin compilar.
set -euo pipefail
export LC_ALL=C

kernel=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
failed=0
fail() { echo "FALLO: $*" >&2; failed=1; }
llvm=23 # la versión mayor que deben compartir la receta y el manifiesto

# T1: las herramientas son entradas de la compilación
drv=$(guix build --no-grafts -d -L "$kernel/channel" linux-x260)
grep -oE '/gnu/store/[a-z0-9]{32}-[^"/ ]+\.drv' "$drv" >"$work/inputs" || true
for name in clang lld-wrapper llvm; do
  grep -qE "^/gnu/store/[a-z0-9]{32}-$name-$llvm\.[0-9.]+\.drv\$" "$work/inputs" ||
    fail "T1: la compilación no tiene $name $llvm entre sus entradas"
done

# T2: qué entorno encuentra «configure».  Se ejecutan de verdad las fases anteriores (las
# estándar, sustituidas por otras que no hacen nada) en vez de buscar texto en la receta:
# así no importa cómo se llame la fase ni cómo esté escrita.
builder=$(grep -oE '/gnu/store/[a-z0-9]{32}-linux-x260-[0-9.]+-builder' "$drv" | head -n 1)
cat >"$work/phases.scm" <<'SCM'
(use-modules (guix build utils) (guix build gnu-build-system) (srfi srfi-1) (ice-9 match))

(define form (call-with-input-file (cadr (command-line)) read))

(define (find-form head tree)
  (match tree
    (((? (lambda (x) (eq? x head))) . _) tree)
    ((a . b) (or (find-form head a) (find-form head b)))
    (_ #f)))

(define phases-expression (cadr (memq #:phases (find-form 'gnu-build form))))
(define inputs
  (match (let search ((tree form))
           (match tree
             (('define '%build-inputs ('quote value)) value)
             ((a . b) (or (search a) (search b)))
             (_ #f)))
    (value value)))

(define env (make-fresh-user-module))
(for-each (lambda (name) (module-use! env (resolve-interface name)))
          '((guix build utils) (srfi srfi-1) (srfi srfi-26) (ice-9 ftw) (ice-9 match)))
(module-define! env '%standard-phases
                (map (lambda (phase) (cons (car phase) (const #t))) %standard-phases))
(module-define! env '%build-inputs inputs)
(module-define! env '%outputs '(("out" . "/no-existe")))
(module-define! env '%output "/no-existe")

(define phases (eval phases-expression env))

(chdir (caddr (command-line)))
(for-each unsetenv '("LLVM" "KCFLAGS" "HOSTLDLIBS"))
(setenv "SOURCE_DATE_EPOCH" "1")
(for-each (match-lambda
            ((_ . procedure)
             (procedure #:inputs inputs #:native-inputs inputs
                        #:outputs '(("out" . "/no-existe")) #:target #f)))
          (take-while (lambda (phase) (not (eq? (car phase) 'configure))) phases))
(for-each (lambda (name)
            (format #t "T2 ~a=~a~%" name (or (getenv name) "")))
          '("LLVM" "KCFLAGS" "HOSTLDLIBS"))
SCM
mkdir "$work/tree"
echo 'EXTRAVERSION =' >"$work/tree/Makefile"
if guix repl -- "$work/phases.scm" "$builder" "$work/tree" >"$work/env" 2>"$work/log"; then
  for line in 'LLVM=1' 'KCFLAGS=-march=skylake -mtune=skylake' \
    'HOSTLDLIBS=-Wl,--no-as-needed -lgcc_s -Wl,--as-needed'; do
    grep -qxF -- "T2 $line" "$work/env" ||
      fail "T2: antes de configure se esperaba $line, hay: $(grep "^T2 ${line%%=*}=" "$work/env")"
  done
else
  cat "$work/log" >&2
  fail "T2: no se pudieron ejecutar las fases anteriores a configure"
fi
! grep -qF -- '=native' "$builder" || fail "T2: la receta usa =native"

# T3: el manifiesto, con el que se configura fuera de la receta
cat >"$work/manifest.scm" <<'SCM'
(use-modules (guix profiles) (gnu packages))
(for-each (lambda (entry)
            (format #t "~a ~a~%" (manifest-entry-name entry) (manifest-entry-version entry)))
          (manifest-entries (load (cadr (command-line)))))
SCM
if guix repl -- "$work/manifest.scm" "$kernel/manifest-kernel.scm" >"$work/manifest" 2>"$work/log"; then
  for name in clang lld llvm; do
    grep -qE "^$name $llvm\." "$work/manifest" || fail "T3: el manifiesto no trae $name $llvm"
  done
  for name in make gcc-toolchain flex bison bc perl elfutils openssl pkg-config; do
    grep -q "^$name " "$work/manifest" || fail "T3: el manifiesto ha perdido $name"
  done
else
  cat "$work/log" >&2
  fail "T3: no se pudo evaluar el manifiesto"
fi

# T4: la compilación se detiene si la configuración no es la de Clang con LTO completo
aux=$kernel/channel/x260/aux-files
check() { bash "$aux/check-required-options.sh" "$aux/required-options.txt" "$work/config"; }
wanted=(CC_IS_CLANG=y LD_IS_LLD=y LTO_CLANG_FULL=y LTO_CLANG_THIN=n X86_NATIVE_CPU=n)
# Una configuración correcta: la lista (sin las ausentes) y las cinco en su valor.
{
  grep -E '^CONFIG_[A-Z0-9_]+=' "$aux/required-options.txt" | grep -v '=n$'
  for option in "${wanted[@]}"; do
    [[ $option == *=n ]] || echo "CONFIG_$option"
  done
} | sort -u >"$work/good"
cp "$work/good" "$work/config"
check >"$work/log" 2>&1 || { cat "$work/log" >&2; fail "T4: rechaza una configuración correcta"; }
for option in "${wanted[@]}"; do
  name=CONFIG_${option%=*}
  grep -v "^$name=" "$work/good" >"$work/config" || true
  [[ $option != *=n ]] || echo "$name=y" >>"$work/config"
  if check >"$work/log" 2>&1; then
    fail "T4: se aceptó una configuración sin $option"
  else
    grep -qw -- "$name" "$work/log" || fail "T4: el error no nombra $name"
  fi
done

# T5: la configuración guardada pide LTO completo.  Seguirá en rojo hasta regenerar
# x260.defconfig con configure.sh: no se edita a mano.
grep -qx 'CONFIG_LTO_CLANG_FULL=y' "$aux/x260.defconfig" ||
  fail "T5: x260.defconfig no tiene CONFIG_LTO_CLANG_FULL=y"

exit "$failed"
