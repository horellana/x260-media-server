# CLAUDE.md

Guía para Claude Code en este repositorio. Cómo aplicar cambios, puertos y
lista de archivos: ver `README.md`.

## Qué es

Configuración de **Guix System** de un ThinkPad X260 que funciona como servidor
headless de torrents (rtorrent + Flood). Está siempre enchufado, con la tapa
cerrada y conectado por cable. Se edita en el portátil principal y se aplica en
el X260 por SSH (`ssh x260`, definido en el repositorio `guix-home`).

- Rama única: `master`.
- El X260 lee su copia en `/etc/guix-system/`. Después de aplicar un cambio, esa
  copia y este repositorio deben quedar idénticos.

## Reglas

- **El SSH por cable es la única vía de acceso.** Wi-Fi y Bluetooth están
  bloqueados. Todo cambio en red, firewall, `sshd`, kernel o arranque se prueba
  antes en una VM; si sale mal, alguien tiene que ir físicamente al equipo.
- Pedir confirmación antes de reiniciar el X260: corta las sesiones SSH y las
  transferencias.
- No escribir contraseñas ni hashes aquí: acabarían legibles en `/gnu/store`.
  Guix conserva `/etc/shadow` entre reconfiguraciones.
- Mínimo privilegio: un usuario por servicio, sin login, dentro de
  `least-authority-wrapper` y viendo solo los directorios que necesita.
- El puerto 3000 (Flood) nunca se abre a Internet: quien entra a Flood puede
  ejecutar órdenes como `rtorrent`.

## Comprobar cambios

No hay tests automáticos. En orden:

1. `guix system build x260.scm`.
2. VM con `guix system vm`. `x260.scm` usa un GRUB EFI que ese comando rechaza,
   así que hace falta un archivo temporal que lo herede (fuera del repositorio):

   ```scheme
   (use-modules (gnu))
   (define base (load "/home/hector/Projects/x260-media-server/x260.scm"))
   (operating-system (inherit base)
     (bootloader (bootloader-configuration
                  (bootloader grub-bootloader) (targets '("/dev/vda"))))
     (sudoers-file (plain-file "sudoers"
       "root ALL=(ALL) ALL\nhector ALL=(ALL) NOPASSWD: ALL\n")))
   ```

   Añadir al script de la VM `-netdev user,id=n,hostfwd=tcp:127.0.0.1:2222-:22
   -device e1000e,netdev=n` y al menos `-m 2048`.
3. Aplicar en el X260 y comprobar `sudo herd status`. `reconfigure` no reinicia
   los servicios en marcha: por ejemplo, un cambio de firewall no surte efecto
   hasta `sudo herd restart nftables`.

## Decisiones que parecen raras pero tienen motivo

- **`sshd-daemon-service-type`**: `sshd` corre como demonio, no lanzado por
  Shepherd en cada conexión (lo normal en Guix). Con lo normal, una conexión
  durante el apagado relanza NetworkManager y el equipo se queda colgado:
  6 de 6 reinicios en VM, 0 de 6 con el demonio. No volver a
  `openssh-service-type`.
- **No bloquear `rtsx_pci`** (lector SD): sin su driver el procesador no entra en
  reposo profundo y el equipo gasta unos 0,8 W más.
- **`sata-linkpwr-blacklist "host0"`**: ese puerto está vacío y rechaza el
  ajuste; si no se excluye, TLP tampoco lo aplica al SSD. No usar `min_power`,
  que puede corromper datos en algunos SSD.
- **Ajustes `-on-ac` de TLP**: hay que fijarlos siempre, porque por defecto
  favorecen el rendimiento y el equipo está siempre enchufado.
- **Sin `elogind`**: por eso cerrar la tapa no suspende. Si se añade, configurar
  `handle-lid-switch` en `'ignore`.
- **rtorrent se detiene con `SIGINT`**: así cierra de forma ordenada y anuncia su
  parada. Con `SIGTERM` no lo hace.
- **`session.use_lock = no`**: tras un corte de luz, un bloqueo antiguo podría
  impedir el arranque. Shepherd ya garantiza una sola instancia.
- **umask 007 y setgid en `/srv/torrents`**: rtorrent y Flood escriben ahí con
  usuarios distintos y comparten el grupo `rtorrent`.
- **DHT y PEX desactivados, puerto fijo**: decisión del usuario; no cambiarlo
  sin preguntar.
- **rtorrent con nice 19**: es un proceso de fondo.

## rtorrent 0.16

Varias opciones de guías antiguas ya no existen (`network.port_range.set` es
ahora `network.listen.port.range.set`; tampoco está `schedule2`). Un comando
desconocido impide arrancar. Para validar el `.rc` rápido: ejecutar
`rtorrent -n -o import=ARCHIVO` en local, con otras rutas y otro puerto.

Al probar transferencias, rtorrent descarta pares en `127.0.0.1` y en la propia
IP del equipo.

## Actualizar

- **Sistema, kernel y rtorrent**: `guix pull` en el X260 y reconfigurar.
  Consultar con el usuario antes de cambiar la versión de rtorrent.
- **Flood**: cambiar versión y hash en `x260-torrent.scm` (`guix download URL`).
  El paquete de npm viene compilado y sin dependencias; confirmar que siga así.

## Consumo de referencia

Medido el 2026-12-27 en reposo, tapa cerrada y pantalla apagada, descargando la
batería (`charge_behaviour` = `force-discharge` en BAT1, 40 muestras de
`power_now`): 3,9 W sin ajustes y 2,2-2,3 W con ellos. Si un cambio lo sube de
forma clara, mirar primero `intel-rapl` (`package-0`): unos 0,4 W es normal y
1,1 W o más indica que algo impide el reposo profundo.

## Convenciones

Commits en español con Conventional Commits (`feat(torrent): …`, `fix(ssh): …`),
uno por tarea. Comentarios del código en español, explicando el porqué.
