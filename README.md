# x260-media-server

Configuración de Guix System de un ThinkPad X260 usado como servidor headless
de torrents, administrado por SSH.

- `x260.scm`: el sistema operativo (red, SSH, ahorro de energía, batería).
- `x260-torrent.scm`: rtorrent y Flood, cada uno con su usuario y su sandbox.
- `x260-nftables.ruleset`: firewall.
- `hector-ssh.pub`: clave autorizada para entrar por SSH.
- `nonguix-signing-key.pub`: clave pública de los sustitutos de nonguix.

Necesita el canal [nonguix](https://gitlab.com/nonguix/nonguix), que la propia
configuración declara en `/etc/guix/channels.scm`.

## Aplicar cambios

Comprobar que compila, sin instalar nada:

    guix system build x260.scm

Copiar los archivos al X260 y aplicarlos (pide la contraseña de `sudo`):

    ssh x260 mkdir -p guix-new
    scp *.scm *.ruleset *.pub x260:guix-new/
    ssh -t x260 'sudo install -m644 guix-new/* /etc/guix-system/ &&
      sudo ~/.config/guix/current/bin/guix system reconfigure /etc/guix-system/x260.scm'

Los servicios que ya estaban en marcha siguen con la versión anterior hasta
reiniciarlos (`sudo herd restart SERVICIO`) o reiniciar el equipo. Para volver
atrás: `sudo guix system roll-back`, o elegir una generación anterior en GRUB.

## Puertos

| Puerto | Servicio | Acceso |
|---|---|---|
| 22/tcp | SSH, solo con clave | LAN |
| 3000/tcp | Flood (HTTP) | LAN |
| 52165/tcp | rtorrent | Internet; hay que redirigirlo en el router |

No exponer el 3000 a Internet: quien entra a Flood puede ejecutar órdenes como
el usuario `rtorrent`.

## Qué no está en este repositorio

- Las contraseñas: las de Linux viven en `/etc/shadow` y la de Flood en
  `/var/lib/flood`.
- Los datos: descargas en `/srv/torrents` y sesión en `/var/lib/rtorrent`.

En una instalación nueva, el primero que entra a Flood se convierte en
administrador: crear la cuenta antes de abrir el puerto 3000.
