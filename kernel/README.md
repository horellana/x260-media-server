# Kernel del X260

`linux-x260` es el kernel de kernel.org, sin parches, con los drivers de este equipo y
poco más. Si un aparato nuevo no funciona, lo más probable es que falte su driver.

Se compila con Clang 23 y LTO completo, ajustado a Skylake
(`KCFLAGS="-march=skylake -mtune=skylake"`). No arranca en procesadores sin BMI2 ni MOVBE.
No tiene la ABI x32 (`CONFIG_X86_X32_ABI`), que necesita el `objcopy` de GNU; los programas
de 32 bits (IA32) no cambian. Si rinde mejor o gasta menos que con GCC está por medir.
La versión mayor de LLVM se cambia a la vez en `channel/x260/linux.scm` y
`manifest-kernel.scm`.

GitHub Actions lo compila, lo prueba, lo firma y lo publica en
<https://horellana.github.io/x260-media-server>, para que el X260 lo descargue en vez de
compilarlo: tiene dos núcleos. Los scripts vienen de
[thinkpad-p14s-gen1-amd](https://github.com/horellana/thinkpad-p14s-gen1-amd), que tiene
sus tests detallados; aquí se prueba lo que cambia y el recorrido completo.

## Archivos

| Archivo | Qué es |
|---|---|
| `channel/x260/linux.scm` | El paquete, con la versión y el hash |
| `channel/x260/aux-files/x260.defconfig` | La configuración. No se edita: la genera `configure.sh` |
| `channel/x260/aux-files/required-options.txt` | Lo que no puede faltar; si falta, no compila |
| `modules.list` | Módulos que se compilan |
| `builtin-options.list` | Lo que va dentro del kernel: arranque, consola y poco más |
| `trim.config` | Lo que se quita o se fija a mano |
| `scripts/`, `ci/`, `keys/` | Herramientas del CI, versión de Guix que usa y claves públicas |
| `tests/` | `run.sh` (todo lo que no compila) y la prueba de arranque |

## Qué hace el CI

| Workflow | Cuándo | Qué hace |
|---|---|---|
| `ci` | en cada push o PR | `kernel/tests/run.sh`, las reglas del firewall y el sistema completo |
| `kernel-build` | cuando cambia el kernel o el firewall, o a mano | compila, arranca en una VM y, en `master`, publica |
| `kernel-update` | cada día | busca una versión nueva, la compila, la arranca en una VM, la publica y la sube a `master` |
| `kernel-newest-guix` | cada 6 horas | lo mismo que `kernel-build` para el Guix más reciente, si cambia el resultado |

Solo se firma un kernel si dos compilaciones separadas dan el mismo resultado. Un cambio
de serie (7.3 a 7.4) espera a la primera revisión (7.4.1). Si la serie nueva pierde alguna
opción que usamos, se detiene y abre un aviso en GitHub; las que dé igual perder se
apuntan en `ci/accepted-lost-options.txt`.

- **Pausar las actualizaciones**: variable `KERNEL_UPDATE_PAUSED` = `true` en el repositorio.
- **Saltarse una versión**: añadirla a `ci/skipped-kernel-versions.txt`.

El CI no instala nada en el X260: eso se hace a mano, y después hay que reiniciar.

## Antes de instalar

    guix build -n -L "$PWD/kernel/channel" linux-x260

Si dice que lo compilaría, el sitio no tiene el kernel para esa versión de Guix. Esperar
unas horas y repetir `guix pull`. Si el kernel nuevo no arranca, en el menú de GRUB se
elige la generación anterior; hay que estar junto al equipo.

## Añadir un driver

1. Apuntarlo en `modules.list`.
2. Regenerar la configuración, siempre desde la de Guix: el defconfig actual ya no tiene
   los drivers quitados y no puede devolverlos.

       tar xf "$(guix build -S -L "$PWD/kernel/channel" linux-x260)" -C /tmp
       base=$(find -L ~/.config/guix/current/share/guile/site -name '7.3-x86_64.conf')
       guix shell -m kernel/manifest-kernel.scm -- \
         bash kernel/scripts/configure.sh /tmp/linux-7.3.11 "$base"

3. Compilar, comprobar y arrancar en una VM:

       out=$(guix build -L "$PWD/kernel/channel" linux-x260)
       guix shell binutils -- kernel/scripts/check-build.sh "$out"
       kernel/scripts/boot-test.sh

`configure.sh` usa `LLVM=1` en todos los `make` y falla si falta `clang`, `ld.lld`,
`llvm-ar` o `llvm-nm`. Un `make` de configuración a mano también lo necesita: sin él, el LTO
desaparece sin avisar.

`check-build.sh` falla, entre otras cosas, si el kernel no lleva instrucciones del ajuste
(BMI2, `movbe`, `mulx`) fuera de las funciones de zstd, que las eligen al ejecutarse.
Necesita `objdump`, que en los workflows también viene de Guix.

`boot-test.sh` usa `-cpu host` con KVM y `-cpu max` al emular, porque el procesador que QEMU
pone por defecto no tiene BMI2 ni MOVBE. Usa KVM si Guix lo activa; si no, emula.
`BOOT_TEST_ACCEL=kvm` exige KVM y `BOOT_TEST_ACCEL=tcg` fuerza la emulación:

    BOOT_TEST_ACCEL=tcg kernel/scripts/boot-test.sh

## Actualizar a mano

    kernel/scripts/update-linux.sh

Comprueba la firma de kernel.org antes de cambiar nada, y compila.

## La clave de firma

Quien tenga la clave privada puede dar al X260 cualquier programa, y se ejecutaría como
`root`. Está solo en el secreto `SUBSTITUTE_SIGNING_KEY` del entorno `substitutes` de
GitHub, que únicamente admite la rama `master`. Quien controle la cuenta de GitHub
controla la clave. No es la misma que la del P14s.

Para crearla o cambiarla: `kernel/scripts/create-substitute-key.sh`, subir
`keys/substitutes.pub`, lanzar `kernel-build` a mano y reconfigurar el X260. Si se filtra,
quitarla antes del X260 y no volver a generaciones del sistema que la autoricen.
