# x260-media-server

Configuración de Guix System de un ThinkPad X260 usado como servidor headless
de torrents y multimedia, administrado por SSH.

- `x260.scm`: el sistema operativo (red, SSH, ahorro de energía, batería).
- `kernel/`: kernel propio, solo con lo que usa este equipo, y su CI (`kernel/README.md`).
- `x260-storage.scm` y `mergerfs-package.scm`: discos, swap, zram y mergerfs.
- `x260-jellyfin.scm` y `jellyfin-package.scm`: Jellyfin.
- `jellyfin-copies.sh`: hace que Jellyfin vea las copias sin Dolby Vision.
- `jellyfin-transcodes-clean.sh`: borra de la RAM el vídeo preparado que ya no usa nadie.
- `subtitles/`, `jellyfin-subtitles-package.scm` y `x260-subtitles.scm`: subtítulos en
  español para Jellyfin.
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
    scp -r kernel subtitles *.scm *.ruleset *.pub *.py *.sh *.json *.html x260:guix-new/
    ssh -t x260 'sudo cp -rT guix-new /etc/guix-system &&
      sudo ~/.config/guix/current/bin/guix system reconfigure /etc/guix-system/x260.scm'

Antes, comprobar que el kernel se descargará y no se compilará (`kernel/README.md`).
Un kernel nuevo necesita reiniciar. `jellyfin-subtitles` (Rust) se descarga ya compilado
(`packages/README.md`).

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

También una sola vez: en el *Panel de control* de Jellyfin, *Claves de API*, crear una
llamada `deploy` y guardarla, solo para root, con la orden de abajo (pegarla y pulsar
Intro; no se ve nada ni queda en el historial):

    ssh -t x260 'sudo sh -c "umask 077; stty -echo; head -n 1 > /var/lib/github-deploy/jellyfin-key; stty echo"'

Sin la clave solo se rechazan los deploys que reiniciarían Jellyfin. Da control total sobre
Jellyfin: para revocarla, borrarla en ese panel, crear otra y repetir la orden.

Se rechaza, sin cambiar el sistema:

- otro deploy en marcha;
- un commit que no esté en `master` o sea anterior al último desplegado;
- un commit sin los checks `test` y `system` en verde, o con cualquier otro
  pendiente o fallido (también los workflows programados). Si faltan, lanzar `ci` a mano en
  *Actions* de este repositorio;
- un kernel o un paquete propio que habría que compilar, o una configuración que no compila;
- que el SSH no responda ya antes de empezar, o que falle la red al consultar GitHub;
- que haya que reiniciar Jellyfin y alguien esté viendo algo, aunque esté en pausa, o no se
  pueda comprobar. Si es Jellyfin lo que falla y hay que arreglarlo con el deploy, pararlo
  antes: `ssh -t x260 'sudo herd stop jellyfin'`.

Vuelve solo a la configuración anterior si falla el `reconfigure` o el reinicio de un
servicio, si algo que estaba en marcha deja de estarlo, o si dejan de responder SSH,
Jellyfin o Grafana. Todo tiene que aguantar 30 segundos seguidos. Si Jellyfin o Grafana ya
no respondían, no se exigen: solo avisa.
La respuesta termina en `RESULT ok` o `RESULT failed: motivo`, y todo queda en
`/var/log/github-deploy.log`.

Reinicia todos los servicios en marcha que hayan cambiado, y los que dependen de ellos; si
entran rtorrent y Flood, se cortan unos segundos. Nunca reinicia SSH, la red, el firewall,
los discos, `guix-daemon`, el runner ni otras piezas básicas del sistema, ni nada que
arrastre a una de ellas: la respuesta pide reiniciar el equipo, y suele repetirlo en los
deploys siguientes hasta que se haga. También avisa si hay un kernel nuevo. El propio
`github-deploy` se reinicia al final; si eso falla, no hay vuelta atrás y la respuesta dice
qué ejecutar.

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
desde la web de Jellyfin, salvo guardar los subtítulos junto al vídeo, que se desactiva
en todas al arrancar Jellyfin. Una etiqueta sin biblioteca se descarga y ordena igual,
pero no se ve en Jellyfin. La conversión de vídeo con la gráfica se activa sola.

| Servicio | `downloading` | `completed` | `media` | `steam` |
|---|---|---|---|---|
| rtorrent, Flood | escribe | escribe | no lo ve | no lo ve |
| Jellyfin | no lo ve | solo lee | solo lee | no lo ve |
| Subtítulos | no lo ve | solo lee | solo lee | no lo ve |

`media` y `steam` son de `hector`.

## Subtítulos en español

El servicio `jellyfin-subtitles` busca los subtítulos en español que faltan, los sincroniza
con el audio del vídeo y los sube a Jellyfin, que los guarda en `/var/lib/jellyfin`, no junto
al vídeo.

Busca en dos fuentes, en este orden, y para en la primera que da uno que se pueda
sincronizar con seguridad:

1. El addon «OpenSubtitles v3» de Stremio, sin cuenta ni clave. Es el servidor público de
   ese addon, no una API oficial para otros programas: puede cambiar o dejar de responder sin
   aviso. Solo encuentra lo que tenga identificador de IMDb (en un episodio, el de la serie).
2. [OpenSubtitles.com](https://www.opensubtitles.com), opcional: solo si se guarda una
   cuenta (paso 4).

Como mucho se prueban tres subtítulos de cada fuente en cada búsqueda.

Solo mira las películas y episodios de las bibliotecas de Jellyfin que estén en
`completed` o `media`: lo etiquetado `otros`, o sin biblioteca, se queda fuera. Un vídeo
no necesita nada si ya tiene español completo de texto, incrustado o externo; el forzado no
cuenta, y los que solo lo tienen en imagen (PGS) se buscan al final.

Hace una pasada cada 10 minutos. Lo añadido, o visto por primera vez, en las últimas 72 h
va antes. Cada fuente tiene su cupo de descargas al día, y lo antiguo deja una parte sin usar
para lo nuevo: en OpenSubtitles.com, la cuota de la cuenta, reservando 5 (la mitad, si permite
5 o menos); en Stremio, un tope propio de 150, reservando 10, con al menos un segundo entre
peticiones. Si no encuentra nada, vuelve a buscar ese vídeo al cabo de 1, 2, 4… días, hasta un
máximo de 30.

**«posible desfase»**: ningún candidato de ninguna fuente se pudo sincronizar con seguridad,
y se subió el mejor de todos con ese título y sus tiempos originales. Se sigue buscando.
Cuando el vídeo tiene otro subtítulo externo en español, completo y sin esa marca, el marcado
se borra (se comprueba cada 6 horas).

Si una fuente no dio ninguno fiable y la otra está caída, en pausa o con la contraseña
rechazada, no se la espera: se sube ya el mejor marcado, y la pendiente se consulta en cuanto
vuelve a estar disponible. Si lo que le falta es cuota, sí se espera a tenerla.

Un subtítulo subido por el servicio que se borre a mano no se repone, y ese vídeo no se
vuelve a buscar mientras el archivo no cambie. Si el vídeo desaparece de Jellyfin (un disco
desconectado) y vuelve sin él, se sube de nuevo la copia guardada sin gastar descargas; tras
un mes sin aparecer se olvida, y se busca como nuevo.

### Puesta en marcha

1. Tras instalar el servicio por primera vez, reiniciar Jellyfin una vez (corta lo que se
   esté reproduciendo). Hasta entonces, las bibliotecas que ya existían siguen guardando los
   subtítulos junto al vídeo, que es de solo lectura:

       ssh -t x260 'sudo herd restart jellyfin'

2. Con Jellyfin en marcha, crear las cuentas internas. `hector` es el administrador de
   Jellyfin; pide su contraseña y no la guarda:

       ssh -t x260 'sudo jellyfin-subtitles-register hector'

   Crea la cuenta `x260-subtitulos`, sin privilegios de administrador, y una clave de API
   para borrar los marcados. Se puede repetir. Si dice que la cuenta ya existe y falta su
   contraseña, borrarla en Jellyfin y repetir.

Con esto ya funciona; la primera pasada empieza como mucho 10 minutos después. Para añadir
OpenSubtitles.com:

3. Crear una cuenta gratuita en OpenSubtitles.com y pedir en ella una clave de API.

4. Guardar las credenciales, o cambiarlas. Las contraseñas no quedan en el
   historial ni en los argumentos de ningún proceso:

       ssh -t x260 'IFS= read -rp "Usuario de OpenSubtitles.com: " u
         IFS= read -rsp "Contraseña: " p; echo
         IFS= read -rsp "Clave de API: " k; echo
         j() { local s=${1//\\/\\\\}; printf %s "${s//\"/\\\"}"; }
         printf "{\"username\":\"%s\",\"password\":\"%s\",\"api_key\":\"%s\"}\n" \
           "$(j "$u")" "$(j "$p")" "$(j "$k")" |
           sudo tee /var/lib/jellyfin-subtitles/opensubtitles.json >/dev/null'

   El archivo ya existe, vacío, con dueño `root:subtitles` y modo 440, y tiene que seguir
   así. Por eso se escribe con `tee`, que conserva ambos; no sustituirlo por otro (`mv`, o
   un editor que guarde en un archivo nuevo). Para dejar de usar la cuenta, vaciarlo:

       ssh -t x260 'sudo truncate -s 0 /var/lib/jellyfin-subtitles/opensubtitles.json'

### Uso y diagnóstico

Adelantar la siguiente pasada a dentro de 2 minutos (no salta las esperas de los vídeos ya
buscados), o borrar ya los marcados que sobran:

    ssh -t x260 'sudo herd restart jellyfin-subtitles'
    ssh -t x260 'sudo herd trigger jellyfin-subtitles-clean'

Los registros, que también están en Grafana (ver abajo); una pasada sin trabajo escribe dos
líneas:

    ssh -t x260 'sudo tail /var/log/jellyfin-subtitles.log /var/log/jellyfin-subtitles-clean.log'

Si OpenSubtitles.com rechaza la contraseña, no se reintenta hasta volver a escribir el
archivo. Si el archivo está mal escrito, se avisa en cada pasada, sin mostrar su contenido, y
se sigue solo con Stremio. Una fuente que falla se deja de consultar una hora (o lo que pida,
hasta un día) y no impide usar la otra. Un vídeo cuya búsqueda o descarga
falla pasa detrás de los demás.

Una descarga que falla sin decir nada del archivo (sin respuesta, sesión o permisos, límite de
peticiones, redirección o servidor caído) se repite otro día o tras la pausa, y ese subtítulo
solo se descarta si falla en tres pasadas o más a lo largo de al menos tres días; un 404, 410
u otro error 4xx lo descarta a la primera. En OpenSubtitles.com, donde cada petición gasta
cuota, no se repite hasta un día después. Una pasada se interrumpe sola a las 8 horas.

| Archivo | Qué es |
|---|---|
| `/var/lib/jellyfin-subtitles/opensubtitles.json` | Usuario, contraseña y clave de API de OpenSubtitles.com; vacío, no se usa |
| `/var/lib/jellyfin-subtitles/account.json` | Cuenta `x260-subtitulos` de Jellyfin |
| `/var/lib/jellyfin-subtitles/state/` | `state.json` (cuota, intentos, esperas) y subtítulos descargados |
| `/var/lib/subtitles-clean/admin-key` | Clave de API de Jellyfin, con permisos de administrador |

### Registros y métricas

`run` y `clean` escriben un objeto JSON por línea. Campos fijos: `time` (UTC), `level`
(`info`, `warn`, `error`), `event`, `message`, `command` (`run` o `clean`), `pass` (la
invocación) y `seq`; según el caso, `video` (un episodio, como «Serie T01E12»), `source`,
`candidate`, `error` (recortado a 500 caracteres, ahí va lo que escriben ffmpeg y el
alineador) y otros. No llevan contraseñas, claves ni enlaces de descarga. `register` es interactivo y escribe texto.

| `event` | Cuándo |
|---|---|
| `pass_started`, `pass_finished` | Cada pasada; el final lleva el resumen |
| `search_finished`, `video_without_candidates` | Una búsqueda en una fuente, y si ninguna dio nada |
| `subtitle_downloaded`, `subtitle_aligned`, `subtitle_uploaded` | Cada paso de un subtítulo |
| `subtitle_removed` | `clean` borra un marcado |
| `source_paused`, `source_quota_exhausted`, `source_credentials_rejected` | Problemas de una fuente |

Los demás son fallos (`level` `warn` o `error`) y su `message` los explica.
`video_without_candidates` y `source_credentials_rejected` se escriben cuando cambia la
situación, no en cada pasada; las métricas la reflejan siempre.

Las métricas empiezan por `subtitles_`. `run` y `clean` las escriben (opción `--metrics-file`)
en `/var/lib/prometheus/subtitles/subtitles.prom` y
`/var/lib/prometheus/subtitles-clean/subtitles-clean.prom`; `x260-metrics` las copia cada 15 s,
filtradas, a `/var/lib/prometheus/node-exporter/subtitles.prom`, que es lo que lee
node-exporter. Si un archivo no se puede importar, lo dice `/var/log/x260-metrics.log`.

| Métrica | Qué cuenta |
|---|---|
| `videos{state}` | Sin español: `missing` (por buscar) y `waiting`; subidos por el servicio: `synchronized` y `marked` |
| `library_videos`, `library_videos_with_spanish` | Los vídeos que mira, y cuántos tienen español completo |
| `searches_total`, `downloads_total`, `candidates_total`, `uploads_total` | Por `source` y `result` |
| `errors_total{kind}` | `source`, `jellyfin`, `aligner`, `file`, `state` u `other` (pánico o límite de tiempo) |
| `source_paused`, `source_quota_remaining` | Por fuente |
| `cpu_seconds_total`, `memory_peak_bytes` | Del programa (`self`) y de ffmpeg y el alineador (`children`) |
| `align_seconds_total`, `pass_duration_seconds`, `pass_running`, `passes_total{result}` | Duración y resultado de las pasadas |
| `last_pass_timestamp_seconds`, `last_success_timestamp_seconds` | Última pasada, y última que terminó bien |
| `clean_last_pass_timestamp_seconds`, `clean_last_success_timestamp_seconds`, `clean_last_removed`, `clean_last_errors` | La limpieza de marcados |

Los contadores se guardan en `state.json`: siguen tras reiniciar, y vuelven a cero si hay que
apartarlo. Una pasada termina «bien» solo si no falla ninguna fuente ni tiene la contraseña
rechazada.

En Grafana, la fila «Subtítulos» del panel «X260» muestra estas métricas y los registros; para
filtrarlos, en *Explore* con Loki: `{app="jellyfin-subtitles"} | json | level="error"`.
Avisan tres alertas: 12 h sin una pasada buena, una fuente en pausa 24 h seguidas y 24 h sin
que la limpieza termine bien.

### Añadir otra fuente

1. Un archivo en `subtitles/src/fetch/sources/` que implemente el trait `Source` (nombre,
   límites, buscar y descargar), con una función `open` que devuelva `None` si no está
   configurada. Cada fuente separa sus propias peticiones. Si el servicio da zip o gzip,
   desempaquetar ahí, con límite de tamaño.
2. En `sources/mod.rs`, declarar su línea `mod` y añadirla a la lista de `configured`, en el
   puesto en que deba consultarse.
3. Si necesita credenciales: su opción en `OPTIONS`, y en `x260-subtitles.scm` el archivo, sus
   permisos y la opción de `run`. Si las pruebas necesitan cambiarle la dirección, el gancho en
   `hooks.rs`.
4. Sus pruebas en `test_jellyfin_subtitles.py`: un servidor simulado como `FakeStremio` en
   `Base.sources`, para que pase las pruebas comunes, y las propias.

El orden, los topes, las pausas, los duplicados, el alineado, el marcado, la subida y el
estado son comunes y no hay que tocarlos.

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
temperaturas, consumo, discos, red, subtítulos y logs con buscador. Usuario `hector`; la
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
- Las de los subtítulos: OpenSubtitles.com (si se usa) y la cuenta y clave de Jellyfin, en
  `/var/lib/jellyfin-subtitles` y `/var/lib/subtitles-clean`.
- Los datos: descargas en `/srv/pool/torrents` y sesión en `/var/lib/rtorrent`.

En una instalación nueva, `first-accounts` crea la cuenta `hector` en Flood y en
Jellyfin con contraseñas aleatorias. Para verlas (y cambiarlas luego en cada web):

    ssh x260 'sudo grep . /var/lib/first-accounts/*'
