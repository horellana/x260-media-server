;; Los paquetes propios que hay que compilar.  GitHub los compila, firma y publica, y el X260
;; los descarga (ver packages/README.md).  Añadir uno aquí autoriza a firmarlo con la clave
;; del kernel: lo que esa clave firma se ejecuta como root en el X260.
(list (load "ffmpeg-pausable-package.scm")
      (load "mergerfs-package.scm")
      (load "jellyfin-subtitles-package.scm"))
