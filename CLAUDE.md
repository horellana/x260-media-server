# CLAUDE.md

Guía para Claude Code en este repositorio. Cómo aplicar cambios, puertos y
lista de archivos: ver `README.md`.

## Qué es

Configuración de **Guix System** de un ThinkPad X260 que funciona como servidor
headless de torrents y multimedia (rtorrent, Flood y Jellyfin), con métricas y logs en Grafana. Está siempre enchufado, con la tapa
cerrada y conectado por cable. Se edita en el portátil principal y se aplica en
el X260 por SSH (`ssh x260`, definido en el repositorio `guix-home`).

- Rama única: `master`.
- El X260 lee su copia en `/etc/guix-system/`. Después de aplicar un cambio, esa
  copia y este repositorio deben quedar idénticos.

## Reglas

- **El SSH por cable es la única vía de acceso.** No hay Wi-Fi ni
  Bluetooth. Todo cambio en red, firewall, `sshd`, kernel o arranque se prueba
  antes en una VM; si sale mal, alguien tiene que ir físicamente al equipo.
- Pedir confirmación antes de reiniciar el X260: corta las sesiones SSH y las
  transferencias.
- **SSH solo con clave, y `hector` usa `sudo` sin contraseña**: decisión del usuario.
  La clave SSH equivale a ser `root`; no autorizar otras sin preguntar.
- No escribir contraseñas ni hashes aquí: acabarían legibles en `/gnu/store`.
  Guix conserva `/etc/shadow` entre reconfiguraciones.
- Mínimo privilegio: un usuario por servicio, sin login, dentro de
  `least-authority-wrapper` y viendo solo los directorios que necesita.
- Todas las webs van por nginx (80 y 443), solo LAN; Jellyfin también en el 8096. Flood nunca se abre a Internet: quien entra a Flood puede
  ejecutar órdenes como `rtorrent`.

## Comprobar cambios

En cada push, GitHub ejecuta `kernel/tests/run.sh` (scripts, workflows y Python),
`tests/firewall.sh` (reglas válidas; solo funciona allí) y `tests/build-system.sh` (compila
`x260.scm` entero) y prueba `jellyfin-subtitles` con ffmpeg y un Jellyfin reales
(`tests/subtitle-audio.sh` y `tests/jellyfin-api.sh`). Si cambian el kernel o el firewall, también
`kernel/scripts/boot-test.sh`: arranca el kernel en una VM antes de publicarlo. **El CI no
arranca los servicios del sistema**: fuera de las pruebas de rtorrent (su configuración) y de
subtítulos (un Jellyfin real en `tests/jellyfin-api.sh`), se prueba a mano.

Las pruebas de los subtítulos (`test_jellyfin_subtitles.py`, `test_subtitle_align.py`,
`test_subtitle_observability.py` y `tests/jellyfin-setup.sh`) van en `kernel/tests/run.sh` y
necesitan espacios de nombres sin privilegios. `tests/subtitle-audio.sh` y
`tests/jellyfin-api.sh` piden en `SUBTITLES_BIN` el ejecutable de
`jellyfin-subtitles/test-hooks` (ver cómo se compila en `.github/workflows/ci.yml`).

El CI usa el Guix de `kernel/ci/channels.lock` y el nonguix de `ci/nonguix.commit`, no los
del X260. Si `x260.scm` necesita algo más nuevo de nonguix, cambiar ese commit.

En orden:

1. `tests/build-system.sh`.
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
   -device e1000e,netdev=n` `-m 6000`, y `-vga cirrus`.
   Con menos memoria o sin gráfica, Jellyfin se reinicia sin parar aunque `herd status` lo
   dé por arrancado: comprobar que responde en `/System/Info/Public`.
3. Desplegar en el X260 (ver `README.md`) y comprobar `sudo herd status`. El deploy no
   reinicia lo protegido: por ejemplo, un cambio de firewall no surte efecto hasta
   reiniciar el equipo o `sudo herd restart nftables`.

## Kernel propio (`linux-x260`)

Cómo se compila, publica y actualiza: `kernel/README.md`.

- **Solo trae lo que el servidor usa**, por decisión del usuario. No tiene Wi-Fi, Bluetooth,
  cámara, KVM, NAT, túneles, servidor NFS, `loop` ni tarjetas SD. Si algo nuevo falla sin
  motivo claro, comprobar primero si le falta un driver u opción.
- **No quitar por parecer sobrantes**: `af_packet` (sin él no hay DHCP), NTFS y exFAT (para
  leer discos ajenos), `r8152` (red USB si falla el puerto), virtio y el soporte de AMD
  (para las pruebas en VM). Al añadir algo imprescindible, apuntarlo también en
  `required-options.txt`: si falta, no compila.
- **Al cambiar la clave o la dirección de los sustitutos, reconfigurar dos veces**: primero
  con el kernel que ya está en marcha y `sudo herd restart guix-daemon`; después con el
  nuevo. El demonio no acepta la clave hasta entonces, y el X260 compilaría el kernel.
- **`modprobe` a mano no encuentra módulos**: en Guix no están en `/lib/modules`. Usar
  `LINUX_MODULE_DIRECTORY=/run/booted-system/kernel/lib/modules`.
- **Las VM no prueban** la gráfica, el consumo, los sensores ni la numeración de los puertos
  SATA (`host0` en TLP): comprobarlos en el X260 después de reiniciar.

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
- **umask 007 y setgid en `/srv/pool/torrents`**: rtorrent y Flood escriben ahí con
  usuarios distintos y comparten el grupo `rtorrent`.
- **Ningún servicio depende de `nscd`** aunque lo use: NetworkManager lo reinicia
  al cambiar la red y Shepherd reinicia a todos los que dependen de él. Si
  coincide con un apagado, el equipo se cuelga (2 de 2 en VM).
- **Los servicios en contenedor arrancan con `wait-for-network`**: montan
  `/etc/resolv.conf`, que en el primer arranque no existe hasta que responde el
  DHCP; sin él fallan y Shepherd los desactiva. No convertirlo en un servicio de
  Shepherd: no se puede cancelar a medio arrancar y cuelga el apagado sin red. En
  una VM el DHCP responde al instante: probar con el cable desconectado.
- **`/var/lib` y `/mnt/data1` con `needed-for-boot?`**: la activación crea ahí
  directorios antes de que Shepherd monte discos.
- **Los discos USB no van en `file-systems`**: si faltara uno, el arranque se
  quedaría esperándolo. Los monta y los une al pool `pool-disks.sh`. Su punto de
  montaje es inmutable (`chattr +i`): sin el disco no se puede escribir ahí, y
  nada acaba por error en el SSD interno.
- **mergerfs con `cache.files=auto-full`**: rtorrent usa `mmap`, que no funciona
  sin caché.
- **mergerfs con `passthrough.io=ro`, no `rw`**: con `ro` el kernel lee directamente del
  disco (compartir y ver vídeo casi no gastan CPU en mergerfs) y las descargas siguen
  pasando por mergerfs. `rw` ahorra más, pero anula `moveonenospc`: al llenarse un disco, un
  programa que escribe con `mmap` muere. Reservar el espacio en rtorrent
  (`system.file.allocate`) no lo arregla: la descarga se queda parada (VM, 2026-12-29).
- **Jellyfin solo ve `torrents/completed` y `media`, en solo lectura**: no puede
  borrar contenido ni indexa descargas a medias.
- **Los torrents terminados se mueven en una pasada cada 30 s, no en
  `event.download.finished`**: dentro del evento, rtorrent detiene el torrent
  porque cambia la carpeta mientras aún lo está cerrando. El evento solo apunta
  el destino; la pasada hace parar, cerrar, mover, cambiar carpeta y arrancar.
- **`intel-media-driver/nonfree`**: en esta gráfica (Skylake) la versión libre solo
  codifica H.264 con calidad fija y Jellyfin pide un caudal concreto, así que la
  conversión por hardware fallaría.
- **Todo lo que la gráfica pueda hacer, lo hace ella** (decisión del usuario): vídeo y
  miniaturas. `jellyfin-setup` lo impone en cada arranque, porque las miniaturas llevan un
  ajuste aparte en `system.xml` que viene desactivado. Skylake no puede con HEVC de 10 bits
  (casi todo el 4K), VP9, AV1 ni pasar HDR a SDR: eso va por CPU.
  Las miniaturas usan solo fotogramas clave: se desvían unos 3 s y el usuario lo aceptó.
- **El vídeo que Jellyfin prepara para los navegadores va en RAM** (`jellyfin-transcodes`,
  2027-01-01): en el SSD interno, cada parón suyo de 10-20 s congelaba la película. Chrome no
  reproduce MKV ni E-AC3, así que casi todo pasa por ahí aunque no se convierta la imagen. En el
  pool no: mergerfs elige el disco con más espacio libre, que es el viejo. Lleva `noswap` porque
  la memoria de intercambio está en ese SSD, y solo cabe con `EnableThrottling` y
  `EnableSegmentDeletion`, que impone `jellyfin-setup`.
- **`jellyfin-transcodes-clean` cada 10 minutos**: si el navegador se cierra sin avisar, Jellyfin no
  siempre borra lo preparado (VM, 2027-01-01). Con la RAM llena, ffmpeg entrega trozos vacíos sin error.
- **Jellyfin usa un ffmpeg propio (`ffmpeg-pausable`)**: el de Guix no se puede pausar, y sin eso
  `EnableThrottling` no hace nada ni avisa, y la RAM se llena en 2 minutos. `ffmpeg-pause.patch`
  explica qué cambia. Al actualizar ffmpeg, comprobar en una VM que la pausa sigue funcionando.
- **Copias sin Dolby Vision en `media/sin-dolby-vision`** (2026-12-30): al usuario no le gusta
  cómo se ve y lo desactiva en la app de la tele. Con el perfil 8 desactivado, la app rechaza
  también los que llevan HDR10 debajo, y el X260 los convierte por CPU y sin HDR. La copia se hace
  sin recomprimir (`ffmpeg -map 0 -c copy -bsf:v dovi_rpu=strip=1 -default_mode passthrough`; sin lo último
  marca el primer subtítulo como predeterminado) y Jellyfin la ve en la ruta del
  original (`jellyfin-copies`); el torrent no se toca. Solo vale para `dv_profile=8` con
  `dv_bl_signal_compatibility_id=1`: el perfil 5 no tiene HDR10 debajo y sin Dolby Vision se
  ven mal los colores. Se probó un `.ignore` para ocultar el original y Jellyfin no lo aplicó.
  Si `media/series` se queda vacía, Jellyfin no quita de su lista las series borradas: por eso
  tiene un `leeme.txt`.
- **DHT y PEX desactivados, puerto fijo**: decisión del usuario; no cambiarlo
  sin preguntar.
- **`router-sync` hace un solo intento de contraseña**: la cuenta del router es
  compartida con el soporte del proveedor y se bloquea tras 3 fallos. No añadir
  reintentos de inicio de sesión ni cambiar esa contraseña.
- **`x260-metrics.py` mira los discos cada segundo**: el Kingston A400 interno se
  congelaba 13-17 s sin dar error, y las medias de node-exporter lo ocultan.
- **Vector y `x260-metrics` corren como `root`**: los logs son de varios usuarios y
  los contadores de consumo solo los lee root. Vector solo ve los logs.
- **Nombre público con IP privada**: nadie emite certificados para `.local`, y una
  autoridad propia hay que instalarla en cada dispositivo. DuckDNS, porque deSEC no
  admitía dominios nuevos (diciembre de 2026). `web-certificate.sh` se niega a
  publicar una dirección que no sea de LAN.
- **nginx quita `/jellyfin` antes de pasar la petición**, en vez de usar la «URL base»
  de Jellyfin: esa opción cambiaría también la dirección del 8096.
- **La red se mide en nftables, no pasando todo por nginx**: un proxy TCP ocultaría a
  rtorrent la dirección de los pares, y si nginx fallara se perdería el SSH.
- **Los bloqueos de la LAN se anotan una vez cada 5 minutos por equipo y puerto; los de
  Internet solo se cuentan**: son ruido constante y llenarían el disco.
- **Alerta de entrada por SSH desde otro equipo**: solo da por conocido el portátil, por su
  IP (`%ssh-known-clients`). Si el router le cambia la dirección, avisará sin motivo.
- **El log de nginx no guarda los parámetros de la dirección**: Jellyfin pone ahí la
  clave de sesión. Lleva un `id` porque Loki descarta las líneas idénticas.
- **Sin HSTS**: si fallara el certificado, los navegadores no dejarían entrar.
- **Kernel propio con el arranque dentro (SATA, USB, ext4)**: no depende del initrd y el
  mismo sistema arranca desde un disco USB si muere el interno. El resto son módulos.
  Partir siempre de la configuración de Guix al regenerarla: `x260.defconfig` ya no
  tiene los drivers quitados y no puede devolverlos.
- **`drivetemp` dentro del kernel**: como módulo nada lo carga y Grafana se quedaría sin
  la temperatura de los discos, sin ningún error.
- **El bot del kernel no firma sus commits**: el X260 no usa este repositorio como canal
  de Guix, así que nadie comprobaría la firma. Lo que protege es la firma del kernel.
- **Clang con LTO completo y ajustado a Skylake**: `KCFLAGS` lleva `-march=skylake
  -mtune=skylake`. Hacen falta los dos: el Makefile del kernel pasa `-mtune=generic` y
  `-march` solo no lo sustituye. No usar `native`: el kernel lo compila otro equipo (GitHub o
  el portátil, AMD). Todo `make` de configuración lleva `LLVM=1`; sin él, el LTO desaparece
  sin avisar. Si rinde mejor o gasta menos está por medir.
- **rtorrent con nice 19**: es un proceso de fondo.
- **Subtítulos con dos procesos y usuarios**: Jellyfin solo deja borrar a un administrador.
  `clean` tiene esa clave y no recibe nada de Internet; `run`, que sí sale a Internet y analiza
  archivos de fuera, no es administrador. Ambos comparten la red del equipo: que solo hablen
  con el Jellyfin local lo impone el programa.
- **Subtítulos: sondeo cada 10 minutos, sin ganchos de rtorrent**: no acopla los servicios y
  cubre lo añadido a mano. Es un bucle y no un temporizador de Shepherd, que anota dos líneas
  en cada lanzamiento.
- **Subtítulos: las fuentes van detrás del trait `Source`** (`subtitles/src/fetch/sources/`),
  porque el usuario quiere poder añadir más. Cada una solo busca y descarga; lo común no
  nombra ninguna. Cómo añadir otra: `README.md`. Sin plugins ni configuración genérica.
- **La primera fuente es el addon de Stremio, sin cuenta**, y OpenSubtitles.com es opcional.
  Ese addon no es una API para otros programas y puede cambiar: por eso el tope propio de 150
  descargas al día. Es un número a ojo: con 60 no hubo quejas (2027-01-01).
- **Lo antiguo deja parte de las descargas del día para lo nuevo** (5 en OpenSubtitles.com, 10
  en Stremio), y «nuevo» es también lo visto
  por primera vez: Jellyfin fecha por la creación del archivo, y una descarga lenta parecería vieja.
- **Alineador propio y no `alass`**: su binario no se mantiene y no dice cuánto fiarse del
  resultado. Sin confianza se conservan los tiempos originales.
- **Los subtítulos van a los metadatos de Jellyfin**, no junto al vídeo, que es de solo lectura
  para él. Uno borrado a mano no se repone; el perdido porque el vídeo faltó de Jellyfin, sí.
- **Los límites de tiempo los pone el programa**, no `timeout` ni Shepherd: desde fuera solo
  mueren el envoltorio, no el contenedor, que seguiría con el cerrojo cogido.
- **Ganchos de prueba de los subtítulos solo con la feature de cargo `test-hooks`**: cambian
  servidores y alineador; el binario instalado no los tiene.
- **Registros y métricas de los subtítulos** (lista en `README.md`): `run` y `clean` escriben
  JSON con `journal.rs`, sin marco de logging; las métricas van en `metrics.rs` y las apunta
  `run.rs` por el nombre de la fuente, así que las fuentes no saben de ellas. Nombres de
  métricas y sucesos son un contrato con el panel y las alertas. En Loki las únicas etiquetas
  siguen siendo `file` y `app`, y las de las métricas son de un conjunto fijo (nunca títulos).
  Usa `libc` solo para `getrusage`.
- **node-exporter no lee las carpetas de `subtitles` ni de `subtitles-clean`**: analizan datos
  de fuera, y quien los comprometiera podría publicar series `x260_*` falsas (silenciar
  alertas) o romper la recogida. `x260-metrics.py`, como root, copia
  solo las series válidas con su prefijo, sin seguir enlaces ni bloquearse, y con topes (64 KiB
  y 500 series por lectura: no impide que los nombres cambien con el tiempo). No volver a añadir `--collector.textfile.directory` para ellas.
- **Las pruebas usan fuentes simuladas**. Con Stremio real se comprobaron a mano la búsqueda,
  la descarga y el alineado con el código de producción, con cinco títulos (2027-01-01).
  OpenSubtitles.com no se ha probado: faltan por confirmar, entre otras cosas, los códigos de
  idioma `ea` y `sp`.

## Deploys desde GitHub Actions

Uso: `README.md`.

- **Todos los deploys van por aquí** (decisión del usuario, 2027-01-01), no con `reconfigure` a mano.
- **Lo que haya que compilar lo compila GitHub** (decisión del usuario): `packages/README.md`. Se firma
  con la clave del kernel. El X260 solo descarga, y el deploy se niega si tendría que compilar.
- **El runner atiende a un repositorio privado**: en este, público, cualquiera podría abrir
  un PR que se ejecutara en el X260.
- **El runner, sin privilegios, solo puede pedir un commit**: `deploy-from-github.py`, como
  root, comprueba por su cuenta que está en `master` y pasó el CI. No darle más acceso.
- **Se reinicia todo salvo una lista de protegidos y lo que arrastre a uno**: `herd restart`
  reinicia también a los dependientes, y dice que fue bien aunque no arranquen, así que se
  mira `herd status`, y que conserven el mismo proceso: uno que muere y se relanza sin parar
  figura como en marcha (VM, 2027-01-02). `guix-daemon` está protegido porque la vuelta atrás lo necesita, y el
  runner no depende de `github-deploy` para que reiniciar uno no corte el trabajo del otro.
- **El deploy pregunta a Jellyfin con una clave de API**: `/Sessions` solo muestra las
  sesiones de todos a un administrador.
- **Socket de Shepherd, no sondeos**: el programa solo corre durante un deploy.
- **El firewall descarta todo el IPv6 del runner, salvo DNS**: GitHub no lo usa, y las direcciones de la
  casa son públicas y cambian, así que no se distinguen de Internet. En IPv4 no llega a la
  LAN ni a los servicios locales, salvo DNS.
- **`kernel.sched_autogroup_enabled=0`**: con el reparto de CPU por sesiones, `chrt` y `nice`
  solo cuentan dentro de cada una, y las compilaciones competirían con Jellyfin. El deploy
  baja también la prioridad de `guix-daemon`, que es quien compila, hasta que se reinicie.
- **No reiniciar el equipo durante un deploy**: `guix system reconfigure` moriría a medias,
  quizá mientras escribe el arranque.
- **La vuelta atrás reinstala la carpeta anterior**: `guix system roll-back` no sirve, porque
  solo tiene efecto al reiniciar.
- **El runner va sin Node** (337 MB, no se empaqueta): el workflow no puede usar acciones de
  JavaScript, como `actions/checkout`. Solo ejecuta `request-deploy`.
- **Si cambia algo de esto, probar en VM**: `reconfigure`, reinicios y vuelta atrás con un
  servicio roto a propósito; permisos del socket y una sola conexión; que Shepherd no mate el
  deploy al cambiar su propio servicio; y qué alcanza el runner con el firewall.

## rtorrent 0.16

Varias opciones de guías antiguas ya no existen (`network.port_range.set` es
ahora `network.listen.port.range.set`; tampoco está `schedule2`). `schedule` con
`d.multicall2` no falla, pero no hace nada; con `d.multicall=main,...` funciona. Un comando
desconocido impide arrancar. Para validar el `.rc` rápido: ejecutar
`rtorrent -n -o import=ARCHIVO` en local, con otras rutas y otro puerto.

Al probar transferencias, rtorrent descarta pares en `127.0.0.1` y en la propia
IP del equipo.

## Actualizar

- **Kernel**: el CI sube a `master` cada versión nueva ya compilada; falta instalarla y
  reiniciar (`kernel/README.md`). `guix pull` no lo actualiza.
- **Sistema y rtorrent**: `guix pull` en el X260 y reconfigurar. Mirar antes con
  `guix build -n` que el kernel se descargue: el X260 tardaría horas en compilarlo.
  Consultar con el usuario antes de cambiar la versión de rtorrent.
- **Crates de `jellyfin-subtitles`**: `cd subtitles && guix shell rust rust:cargo -- cargo update`
  (o `cargo add NOMBRE`). El paquete toma crates y hashes de `Cargo.lock`, no hay otra lista;
  solo valen los de crates.io.
- **mergerfs**: cambiar versión y hash en `mergerfs-package.scm`; `guix pull` no lo
  actualiza. Probar antes en una VM: descarga con un disco lleno, y quitar y poner el USB.
- **Jellyfin**: cambiar versión y hash en `jellyfin-package.scm`. `guix pull` no lo
  actualiza y publica arreglos de seguridad a menudo.
- **Flood**: cambiar versión y hash en `x260-torrent.scm` (`guix download URL`).
  El paquete de npm viene compilado y sin dependencias; confirmar que siga así.

- **Grafana, VictoriaMetrics, Loki y Vector**: cambiar versión y SHA-256 en
  `x260-monitoring-packages.scm`. `guix pull` no los actualiza.

## Consumo de referencia

Medido el 2026-12-27 en reposo, tapa cerrada y pantalla apagada, descargando la
batería (`charge_behaviour` = `force-discharge` en BAT1, 40 muestras de
`power_now`): 3,9 W sin ajustes y 2,2-2,3 W con ellos. Si un cambio lo sube de
forma clara, mirar primero `intel-rapl` (`package-0`): unos 0,4 W es normal y
1,1 W o más indica que algo impide el reposo profundo.

Ese valor es sin discos USB, servicios ni reproducción. El 2026-12-29, con todo en marcha y
medido con `intel-rapl` (`psys`): 6,9 W con la pantalla encendida y 5,9 W apagada. Jellyfin la
reenciende cada vez que suelta la gráfica; la apaga `screen-off-lid-closed`. El procesador no
pasa de C2 si el enlace SATA no ahorra, y no debe ahorrar: con `med_power_with_dipm` bajaba a
4,6 W, pero el SSD dejó de responder.

## Convenciones

Commits en español con Conventional Commits (`feat(torrent): …`, `fix(ssh): …`),
uno por tarea. Comentarios del código en español, explicando el porqué.
