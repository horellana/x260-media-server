# x260-media-server

Configuración de Guix System de un ThinkPad X260 usado como servidor headless
de torrents y multimedia, administrado por SSH.

- `x260.scm`: el sistema operativo (red, SSH, ahorro de energía, batería).
- `kernel/`: kernel propio, solo con lo que usa este equipo, y su CI (`kernel/README.md`).
- `x260-storage.scm` y `mergerfs-package.scm`: discos, swap, zram y mergerfs.
- `x260-jellyfin.scm` y `jellyfin-package.scm`: Jellyfin.
- `jellyfin-copies.sh`: hace que Jellyfin vea las copias sin Dolby Vision.
- `jellyfin-transcodes-clean.sh`: borra de la RAM el vídeo preparado que ya no usa nadie.
- `x260-torrent.scm`: rtorrent y Flood, cada uno con su usuario y su sandbox.
- `torrent-sort.sh`: ordena por etiqueta los torrents terminados.
- `x260-router.scm` y `router-ipv6-sync.py`: corrigen en el router la regla IPv6
  del puerto de rtorrent cuando cambia la dirección del equipo.
- `x260-network.scm` y `wait-for-network.sh`: hacen que los servicios esperen a la red.
- `x260-accounts.scm`: crea las primeras cuentas de Flood y Jellyfin.
- `x260-monitoring.scm` y `x260-monitoring-packages.scm`: métricas, logs, alertas y
  Grafana. `grafana-x260.json` es el panel y `x260-metrics.py`, las métricas propias.
- `x260-web.scm`: nginx y HTTPS. `web-certificate.sh` publica la dirección y
  renueva el certificado; `web-index.html` es la portada.
- `x260-nftables.ruleset`: firewall.
- `published-packages.scm` y `packages/`: paquetes propios que GitHub compila y publica
  (`packages/README.md`).
- `ffmpeg-pausable-package.scm` y `ffmpeg-pause.patch`: ffmpeg que se puede pausar.
- `x260-github-deploy.scm`, `deploy-from-github.py` y `x260-github-runner.scm`:
  deploys desde GitHub Actions.
- `hector-ssh.pub`: clave autorizada para entrar por SSH.
- `nonguix-signing-key.pub`: clave pública de los sustitutos de nonguix.

Necesita el canal [nonguix](https://gitlab.com/nonguix/nonguix), que la propia
configuración declara en `/etc/guix/channels.scm`.

## Aplicar cambios

Comprobar que compila, sin instalar nada:

    guix system build x260.scm

Copiar los archivos al X260 y aplicarlos:

    ssh x260 mkdir -p guix-new
    scp -r kernel *.scm *.ruleset *.pub *.py *.sh *.json *.html x260:guix-new/
    ssh -t x260 'sudo cp -rT guix-new /etc/guix-system &&
      sudo ~/.config/guix/current/bin/guix system reconfigure /etc/guix-system/x260.scm'

Antes, comprobar que el kernel se descargará y no se compilará (`kernel/README.md`).
Un kernel nuevo necesita reiniciar.

Los servicios que ya estaban en marcha siguen con la versión anterior hasta
reiniciarlos (`sudo herd restart SERVICIO`) o reiniciar el equipo. Para volver
atrás: `sudo guix system roll-back`, o elegir una generación anterior en GRUB.

## Deploys desde GitHub Actions

Se lanzan a mano, nunca con un push: en el repositorio privado `x260-deploy`,
pestaña *Actions*, botón *Run workflow*. La entrada `commit` es `master` (por
defecto) o los 40 caracteres de un commit.

El runner se registra una sola vez. Antes, instalar a mano como arriba y ejecutar
`sudo herd restart nftables`: sin la regla nueva, el runner podría entrar a la red de
casa. El código de registro está en *Settings > Actions > Runners* del repositorio
privado, al añadir un runner, y caduca en una hora:

    ssh -t x260 'sudo github-runner-register && sudo herd start github-runner'

Se rechaza, sin cambiar el sistema:

- otro deploy en marcha;
- un commit que no esté en `master` o sea anterior al último desplegado;
- un commit sin los checks `test` y `system` en verde, o con cualquier otro
  pendiente o fallido (también los workflows programados). Si faltan, lanzar `ci` a mano en
  *Actions* de este repositorio;
- un kernel o un paquete propio que habría que compilar, o una configuración que no compila;
- que el SSH no responda ya antes de empezar, o que falle la red al consultar GitHub.

Vuelve solo a la configuración anterior si falla el `reconfigure` o el reinicio de un
servicio, si algo que estaba en marcha deja de estarlo, o si dejan de responder SSH,
Jellyfin o Grafana. Todo tiene que aguantar 30 segundos seguidos. Si Jellyfin o Grafana ya
no respondían, no se exigen: solo avisa.
La respuesta termina en `RESULT ok` o `RESULT failed: motivo`, y todo queda en
`/var/log/github-deploy.log`.

Solo reinicia, si cambiaron y estaban en marcha, `grafana`, `loki`, `vector`,
`victoria-metrics`, `x260-metrics`, `prometheus-node-exporter`, `nginx` y `mcron`.
El resto (Jellyfin, rtorrent, SSH, red, firewall…) queda listado en la respuesta
para reiniciarlo a mano, igual que el equipo si hay un kernel nuevo.

**No reiniciar el X260 durante un deploy.** Si se corta la luz, el siguiente deploy parte de
la última configuración buena; conviene lanzarlo en cuanto se pueda.

**Si la respuesta dice que hay que entrar a mano**, la vuelta atrás también falló.
Entrar por SSH y mirar el log. La última configuración buena es
`/etc/guix-system.previous` y, si no existe, `/etc/guix-system`. Cuando
`/etc/guix-system` vuelva a ser buena y esté aplicada (arreglándola o instalando a
mano), borrar la marca del deploy a medias:
`sudo rm /var/lib/github-deploy/in-progress.json`.

Instalar a mano con `scp` no actualiza el commit anotado
(`/var/lib/github-deploy/deployed-commit`): un deploy posterior podría pisar lo
instalado con un commit más antiguo que eso.

**Actualizar el runner**: GitHub deja de enviarle trabajos 30 días después de que
salga una versión nueva, y no se actualiza solo. Cambiar versión y SHA-256 en
`x260-github-runner.scm`, instalar y `sudo herd restart github-runner`.

## Discos

SSD interno (GPT), por etiqueta:

| Etiqueta | Tamaño | Uso |
|---|---|---|
| `X260-BOOT` | 1 GB | EFI |
| `x260-swap` | 8 GB | Swap de reserva; antes se usan 4 GB de zram |
| `x260-system` | 80 GB | `/` |
| `x260-state` | 60 GB | `/var/lib`, datos de los servicios |
| `x260-data1` | resto | `/mnt/data1`, parte del mergerfs |

SSD de 960 GB por USB: una partición ext4 con la etiqueta `x260-data2`, en
`/mnt/data2`. Es opcional: el sistema arranca sin él.

Disco duro de 500 GB por USB (Samsung HM500JI): igual, con `x260-data3` en
`/mnt/data3`. Es viejo y su SMART lo da por malo desde antes de usarlo (2026-12-30),
así que solo debe guardar contenido que se pueda volver a descargar.

Los discos de datos se ven juntos en `/srv/pool`, y lo nuevo se guarda en el que
tenga más espacio libre. No hay redundancia: si muere uno, se pierde lo que
tuviera. Si se desconecta el disco USB, sus archivos desaparecen del pool y
vuelven al conectarlo (`/var/log/pool-disks.log`). Lo que se estuviera
escribiendo en ese momento puede perderse.

Para añadir otro: formatearlo con `mkfs.ext4 -L x260-data4 PARTICIÓN` y sumar
`/mnt/data4=x260-data4` a `%external-disks` en `x260-storage.scm`.

## Carpetas

    /srv/pool/torrents/downloading/            descargas en curso
    /srv/pool/torrents/completed/CATEGORÍA/    terminadas; se siguen compartiendo
    /srv/pool/media/{peliculas,series,musica}/ contenido propio, no de torrents
    /srv/pool/steam/                           juegos
    /var/lib/jellyfin/                         portadas, subtítulos, usuarios, caché
    /var/lib/{rtorrent,flood}/                 sesión y configuración

Las categorías se crean desde Flood: la primera etiqueta de un torrent es el nombre
de su carpeta en `completed`, que se crea sola si no existe. Sin etiqueta va a
`otros`. Mayúsculas y tildes cuentan: `TV` y `tv` son dos carpetas. La carpeta de destino
se deja como viene (`downloading`). Menos de un minuto después de terminar, rtorrent
lo mueve a `completed/CATEGORÍA` y sigue compartiendo desde ahí. Si después se le
cambia la etiqueta, lo mueve a la carpeta nueva; si se le quita, se queda donde está. Si en
el destino ya hay algo con ese nombre, no lo sobrescribe ni lo mueve; para reintentarlo hay
que cambiar la etiqueta. Un torrent en cualquier otra carpeta no se toca.

Las bibliotecas de Jellyfin y sus carpetas se declaran en `%jellyfin-libraries`
(`x260-jellyfin.scm`) y se crean solas si no existen; las que ya existen se cambian
desde la web de Jellyfin. Una etiqueta sin biblioteca se descarga y ordena igual,
pero no se ve en Jellyfin. La conversión de vídeo con la gráfica se activa sola.

| Servicio | `downloading` | `completed` | `media` | `steam` |
|---|---|---|---|---|
| rtorrent, Flood | escribe | escribe | no lo ve | no lo ve |
| Jellyfin | no lo ve | solo lee | solo lee | no lo ve |

`media` y `steam` son de `hector`.

## Puertos

| Puerto | Servicio | Acceso |
|---|---|---|
| 22/tcp | SSH, solo con clave | LAN |
| 443/tcp | nginx: portada, Jellyfin, Flood y Grafana (HTTPS) | LAN |
| 80/tcp | nginx: portada, certificado y salto a HTTPS | LAN |
| 8096/tcp | Jellyfin directo (HTTP), para teles y aplicaciones | LAN |
| 52165/tcp | rtorrent | Internet; hay que abrirlo en el router (IPv4 e IPv6) |

No exponer nginx a Internet: quien entra a Flood puede ejecutar órdenes como
el usuario `rtorrent`.

## Direcciones y certificado

| Dirección | Servicio |
|---|---|
| `https://horellanaf.duckdns.org` | Portada con los enlaces |
| `https://horellanaf.duckdns.org/jellyfin/` | Jellyfin |
| `https://horellanaf.duckdns.org/flood/` | Flood |
| `https://horellanaf.duckdns.org/grafana/` | Grafana |

El nombre es de [DuckDNS](https://www.duckdns.org) y apunta a la IP de la LAN: se
resuelve desde cualquier sitio, pero solo se entra desde casa. El certificado es de
Let's Encrypt, así que no hay que instalar nada en los dispositivos.
`web-certificate` publica la IP cuando cambia y renueva el certificado; lo que hace
queda en `/var/log/web-certificate.log`.

Necesita el token de DuckDNS, que no está en este repositorio. Para guardarlo o
cambiarlo:

    ssh -t x260 'read -rsp "Token de DuckDNS: " t; echo; sudo install -d -m700 /var/lib/acme; printf "%s\n" "$t" | sudo install -m600 /dev/stdin /var/lib/acme/duckdns-token'

Hasta que esté, nginx usa un certificado provisional y el navegador avisa.

Si DuckDNS no responde, Jellyfin sigue en `http://x260.local:8096`.

## Métricas, logs y alertas

Grafana, en `https://horellanaf.duckdns.org/grafana/`, se abre en el panel «X260»: procesador, memoria,
temperaturas, consumo, discos, red y logs con buscador. Usuario `hector`; la
contraseña inicial se genera en el equipo y conviene cambiarla al entrar:

    ssh x260 'sudo cat /var/lib/grafana/admin-password'

| Datos | Dónde | Se guardan |
|---|---|---|
| Métricas, cada 15 s | VictoriaMetrics, `/var/lib/victoria-metrics` | 1 año |
| Logs de `/var/log` y Jellyfin | Loki, `/var/lib/loki` | 30 días |
| Peticiones web (nginx) y bloqueos del firewall en la LAN | Loki | 30 días |

La sección «Red» sirve para investigar problemas de conexión: tráfico por servicio,
conexiones abiertas por dispositivo, qué bloquea el firewall, y peticiones con su
código y espera. Si un dispositivo no conecta, mirar primero «Bloqueos desde la LAN».
Lo que entra por el 8096 no pasa por nginx: se ve su tráfico, no cada petición.

Las alertas (`alerts.yaml` en `x260-monitoring.scm`) solo se ven en Grafana; no se
envían a ningún sitio. Si el X260 se apaga, nadie avisa. El panel y las alertas
se cambian en este repositorio, no desde la web.

El consumo es el que mide el procesador para todo el equipo; no incluye las
pérdidas del cargador.

## Regla IPv6 del router

El router (Huawei HG8145B7N) abre puertos IPv6 solo hacia una dirección fija,
que deja de valer si el proveedor cambia el prefijo. El servicio `router-sync`
compara la dirección cada 5 minutos y, solo si cambió, entra al router y corrige
la regla `x260v6`. La regla se crea una vez a mano (*Forward Rules → IPv6 Port
Mapping*); el servicio no crea ni borra reglas.

Guardar la contraseña del router, o cambiarla si dejó de valer:

    ssh -t x260 'read -rsp "Contraseña del router: " p; echo; printf "%s\n" "$p" |
      sudo tee /var/lib/router-sync/password >/dev/null'

Ejecutarlo ya y ver el resultado:

    ssh -t x260 'sudo herd trigger router-sync; sleep 75;
      sudo herd status router-sync'

Si el router rechaza la contraseña, el servicio no reintenta hasta que se vuelva
a escribir, porque el router bloquea el acceso tras 3 fallos. Ante otros errores
espera una hora. La contraseña viaja por HTTP dentro de la LAN: el router no
ofrece HTTPS.

## Qué no está en este repositorio

- Las contraseñas: las de Linux viven en `/etc/shadow` y las de Flood y Jellyfin en
  `/var/lib/flood`, `/var/lib/jellyfin` y `/var/lib/grafana`, y la del router en `/var/lib/router-sync/password`.
- Las credenciales del runner de GitHub, en `/var/lib/github-runner`.
- Los datos: descargas en `/srv/pool/torrents` y sesión en `/var/lib/rtorrent`.

En una instalación nueva, `first-accounts` crea la cuenta `hector` en Flood y en
Jellyfin con contraseñas aleatorias. Para verlas (y cambiarlas luego en cada web):

    ssh x260 'sudo grep . /var/lib/first-accounts/*'
