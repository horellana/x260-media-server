;; Jellyfin para el X260.  Se carga desde x260.scm.
;;
;; Usuario propio, sin login, en un contenedor.  Solo ve completed/ y media/, y no
;; puede modificarlos: portadas y subtítulos van a /var/lib/jellyfin.  Solo LAN: puerto 8096 (ver x260-nftables.ruleset).
(use-modules (gnu)
             (gnu build linux-container)
             (gnu services shepherd)
             (gnu system file-systems)
             (gnu system shadow)
             (guix gexp)
             (guix least-authority)
             (srfi srfi-1)
             ((nongnu packages video) #:select (intel-media-driver/nonfree)))
(use-package-modules admin base bash fonts linux nss video)

(define jellyfin (load "jellyfin-package.scm"))

;; GitHub lo compila y el X260 lo descarga (packages/README.md).
(define ffmpeg-pausable (load "ffmpeg-pausable-package.scm"))

(define %jellyfin-state "/var/lib/jellyfin")
(define %jellyfin-cache "/var/lib/jellyfin/cache")
;; Lo que Jellyfin prepara para los navegadores, en RAM (ver CLAUDE.md).  Es la carpeta que
;; usa si no se le indica otra.
(define %jellyfin-transcodes (string-append %jellyfin-cache "/transcodes"))
(define %jellyfin-transcodes-size "3G")

(define %vaapi-device "/dev/dri/renderD128")

;; Lo que la gráfica (Skylake) descodifica por hardware.  HEVC, solo de 8 bits.
;; Codifica H.264 y MJPEG (miniaturas).  No puede con HEVC de 10 bits, VP9, AV1 ni la
;; conversión de HDR a SDR: probado con ffmpeg el 2026-12-29.
(define %vaapi-codecs '("h264" "hevc" "mpeg2video" "vc1" "vp8"))

;; Bibliotecas: nombre, tipo de Jellyfin y carpetas dentro del pool.  Las de
;; completed/ se llaman como la etiqueta usada en Flood.  Las demás etiquetas
;; funcionan igual, pero no se ven en Jellyfin hasta añadirlas aquí o en su web.
(define %jellyfin-libraries
  '(("Series" "tvshows" "torrents/completed/tv" "media/series")
    ("Películas" "movies" "torrents/completed/movies" "media/peliculas")
    ;; mixed: con la misma etiqueta llegan películas y series.
    ("Anime" "mixed" "torrents/completed/anime")))

;; jellyfin-setup ESTADO POOL ORDEN...: deja Jellyfin configurado y ejecuta ORDEN.
;; Impone la conversión por hardware y crea las bibliotecas que falten.  De las que ya
;; existen, incluidas las creadas desde la web, solo impone que los subtítulos no se guarden
;; junto al vídeo: es lo que Jellyfin hace por defecto y los vídeos son de solo lectura para
;; él.  Lo demás no se toca, para respetar lo que se cambie desde la web.
(define jellyfin-setup
  (program-file
   "jellyfin-setup"
   (with-imported-modules '((guix build utils))
     #~(begin
         (use-modules (guix build utils) (ice-9 match) (ice-9 regex)
                      (ice-9 ftw) (ice-9 textual-ports) (sxml simple))
         (setlocale LC_ALL "C.UTF-8")
         (fluid-set! %default-port-encoding "UTF-8")
         (umask #o077)

         (define (save file writer)
           ;; Con renombrado: un corte a medias no deja un archivo roto.
           (let ((new (string-append file ".new")))
             (call-with-output-file new
               (lambda (port) (writer port) (force-output port) (fsync port)))
             (rename-file new file)))

         (define (save-xml file sxml)
           (save file (lambda (port)
                        (display "<?xml version=\"1.0\" encoding=\"utf-8\"?>\n" port)
                        (sxml->xml sxml port))))

         (define %encoding
           '((HardwareAccelerationType "vaapi")
             (VaapiDevice #$%vaapi-device)
             (EnableHardwareEncoding "true")
             (EnableDecodingColorDepth10Hevc "false")
             ;; Sin esto prepara la película entera (13 GB una de 1080p) y no cabe en la
             ;; RAM: se para al llevar 3 minutos de ventaja y borra lo visto hace más de 3.
             (EnableThrottling "true")
             (ThrottleDelaySeconds "180")
             (EnableSegmentDeletion "true")
             (SegmentKeepSeconds "180")
             (HardwareDecodingCodecs
              #$@(map (lambda (codec) #~(string #$codec)) %vaapi-codecs))))

         ;; Miniaturas de la barra de tiempo: ajuste aparte.  Con la CPU, una película
         ;; tarda hora y media; con la gráfica, 20 minutos; y mirando solo los fotogramas
         ;; clave, uno, a cambio de que la imagen se desvíe unos 3 s (5 como mucho).
         (define %trickplay
           '((EnableHwAcceleration "true")
             (EnableHwEncoding "true")
             (EnableKeyFrameOnlyExtraction "true")))

         (define %library-options
           '((SaveSubtitlesWithMedia "false")))

         ;; Impone SETTINGS en FILE, dentro del elemento SECTION.  Si FILE no existe, lo
         ;; crea con ROOT; Jellyfin completa el resto con sus valores.
         (define (configure file root section settings)
           (define (->xml sxml)
             (call-with-output-string (lambda (port) (sxml->xml sxml port))))
           (if (file-exists? file)
               (let* ((old (call-with-input-file file get-string-all))
                      (new (fold-settings settings ->xml old
                                         (string-append "</" (symbol->string section)
                                                        ">"))))
                 (unless (string=? old new)
                   (save file (lambda (port) (display new port)))))
               (save-xml file (if (eq? root section)
                                  `(,root ,@settings)
                                  `(,root (,section ,@settings))))))

         (define (fold-settings settings ->xml text closing)
           (match settings
             (() text)
             (((and setting (name . _)) . rest)
              (let* ((tag (symbol->string name))
                     (rx (string-append "<" tag "( */>|>[^\x01]*</" tag ">)"))
                     (m (string-match rx text))
                     (end (string-contains text closing)))
                (fold-settings
                 rest ->xml
                 (cond (m (string-append (match:prefix m) (->xml setting)
                                         (match:suffix m)))
                       (end (string-append (substring text 0 end) (->xml setting)
                                           (substring text end)))
                       (else text))
                 closing)))))

         (define (create-library root pool library)
           (match library
             ((name type folders ...)
              (let ((dir (string-append root "/" name))
                    (paths (map (lambda (f) (string-append pool "/" f)) folders)))
                (unless (file-exists? dir)
                  (let ((new (string-append root "/.new-" name)))
                    (when (file-exists? new) (delete-file-recursively new))
                    (mkdir-p new)
                    (save (string-append new "/" type ".collection") (const #t))
                    (for-each
                     (lambda (path n)
                       (save (string-append new "/" (basename path) "-"
                                            (number->string n) ".mblink")
                             (lambda (port) (display path port))))
                     paths (iota (length paths)))
                    (save-xml (string-append new "/options.xml")
                              `(LibraryOptions
                                (EnableRealtimeMonitor "true")
                                ,@%library-options
                                (PathInfos
                                 ,@(map (lambda (path)
                                          `(MediaPathInfo (Path ,path)))
                                        paths))))
                    (rename-file new dir)))))))

         (define (report key args)
           (format (current-error-port) "jellyfin-setup: ~s ~s~%" key args))

         ;; Una biblioteca rota no impide corregir las demás.  Sin options.xml no se
         ;; inventa uno: la carpeta puede no ser una biblioteca completa, y si Jellyfin lo
         ;; crea, se corrige en el siguiente arranque.
         (define (configure-libraries root)
           (for-each
            (lambda (name)
              (let ((file (string-append root "/" name "/options.xml")))
                (catch #t
                  (lambda ()
                    (when (file-exists? file)
                      (configure file 'LibraryOptions 'LibraryOptions
                                 %library-options)))
                  (lambda (key . args) (report key args)))))
            (scandir root (lambda (name) (not (member name '("." "..")))))))

         (match (command-line)
           ((_ state pool program arguments ...)
            (let ((root (string-append state "/data/root/default")))
              (mkdir-p (string-append state "/config"))
              (mkdir-p root)
              ;; Un fallo aquí no debe impedir que Jellyfin arranque.
              (catch #t
                (lambda ()
                  (configure (string-append state "/config/encoding.xml")
                             'EncodingOptions 'EncodingOptions %encoding)
                  (configure (string-append state "/config/system.xml")
                             'ServerConfiguration 'TrickplayOptions %trickplay)
                  (for-each (lambda (library) (create-library root pool library))
                            '#$%jellyfin-libraries))
                (lambda (key . args) (report key args)))
              (configure-libraries root)
              (umask #o077)
              (apply execl program program arguments))))))))

(define jellyfin-sandboxed
  (let ((ro (lambda (file)
              (file-system-mapping (source file) (target source)))))
    (least-authority-wrapper
     (file-append jellyfin "/bin/jellyfin")
     #:name "jellyfin-sandboxed"
     #:mappings
     (cons* (file-system-mapping (source %jellyfin-state) (target source)
                                 (writable? #t))
            (file-system-mapping (source "/dev/dri") (target source)
                                 (writable? #t)) ;conversión con la gráfica
            (map ro (list (string-append %pool "/torrents/completed")
                          (string-append %pool "/media")
                          ffmpeg-pausable intel-media-driver/nonfree nss-certs font-dejavu
                          "/sys/dev/char" "/sys/devices/pci0000:00"
                          "/etc/resolv.conf" "/etc/hosts" "/etc/nsswitch.conf"
                          "/etc/services" "/var/run/nscd")))
     #:preserved-environment-variables
     '("HOME" "SSL_CERT_DIR" "LIBVA_DRIVERS_PATH" "LIBVA_DRIVER_NAME"
       "XDG_DATA_DIRS" "DOTNET_CLI_TELEMETRY_OPTOUT")
     #:namespaces (delq 'net %namespaces))))

;; noswap: la memoria de intercambio está en el SSD interno, que es el que se quiere evitar.
;; Si no se puede montar, Jellyfin arranca igual y usa el disco.
(define jellyfin-transcodes-shepherd-service
  (shepherd-service
   (documentation "Carpeta en RAM para el vídeo que Jellyfin prepara al vuelo.")
   (provision '(jellyfin-transcodes))
   (requirement '(user-processes))
   (modules (cons '(guix build utils) %default-modules))
   (start
    (with-imported-modules '((guix build utils))
      #~(lambda _
          (let* ((dir #$%jellyfin-transcodes)
                 (user (getpwnam "jellyfin"))
                 (uid (passwd:uid user))
                 (gid (passwd:gid user)))
            (catch #t
              (lambda ()
                (unless (zero? (system* #$(file-append util-linux "/bin/mountpoint")
                                        "-q" dir))
                  ;; Estas carpetas son de Jellyfin: con un enlace podría desviar lo que
                  ;; sigue, que se hace como root.  Aquí Jellyfin ya está parado.
                  (for-each (lambda (dir)
                              (when (eq? 'symlink (and=> (false-if-exception (lstat dir))
                                                         stat:type))
                                (error "es un enlace:" dir)))
                            (list #$%jellyfin-cache dir))
                  ;; Restos de antes de usar la RAM: quedarían ocultos ocupando disco.
                  (when (file-exists? dir) (delete-file-recursively dir))
                  (for-each (lambda (dir)
                              (mkdir-p dir)
                              (chown dir uid gid)
                              (chmod dir #o700))
                            (list #$%jellyfin-cache dir))
                  (unless (zero? (system* #$(file-append util-linux "/bin/mount")
                                          "-t" "tmpfs" "-o"
                                          (format #f "size=~a,noswap,nosuid,nodev,\
noexec,mode=0700,uid=~a,gid=~a" #$%jellyfin-transcodes-size uid gid)
                                          "jellyfin-transcodes" dir))
                    (format #t "jellyfin-transcodes: sin RAM, se usará el disco~%"))))
              (lambda (key . args)
                (format #t "jellyfin-transcodes: ~s ~s~%" key args)))
            #t))))
   (stop #~(lambda _
             (system* #$(file-append util-linux "/bin/umount") "-l"
                      #$%jellyfin-transcodes)
             #f))))

;; Como jellyfin, no como root: solo borra archivos suyos.
(define jellyfin-transcodes-clean
  (program-file
   "jellyfin-transcodes-clean"
   #~(begin
       (setenv "PATH" (string-join
                       (map (lambda (dir) (string-append dir "/bin"))
                            (list #$coreutils #$findutils #$grep))
                       ":"))
       (execl #$(file-append bash-minimal "/bin/bash") "bash"
              #$(local-file "jellyfin-transcodes-clean.sh")
              #$%jellyfin-transcodes "30"))))

(define jellyfin-transcodes-clean-shepherd-service
  (shepherd-service
   (documentation "Borra el vídeo preparado que ya no usa nadie.")
   (provision '(jellyfin-transcodes-clean))
   (requirement '(user-processes jellyfin-transcodes))
   (modules '((shepherd service timer)))
   (start #~(make-timer-constructor
             (cron-string->calendar-event "*/10 * * * *")
             (command (list #$jellyfin-transcodes-clean)
                      #:user "jellyfin" #:group "jellyfin"
                      #:directory "/")
             #:wait-for-termination? #t))
   (stop #~(make-timer-destructor))
   (actions (list shepherd-trigger-action))))

(define jellyfin-shepherd-service
  (shepherd-service
   (documentation "Servidor multimedia Jellyfin.")
   (provision '(jellyfin))
   ;; Sin nscd, por lo mismo que rtorrent (ver x260-torrent.scm).
   (requirement '(user-processes networking pool udev jellyfin-transcodes))
   (start
    #~(make-forkexec-constructor
       (list #$wait-for-network
             #$jellyfin-setup #$%jellyfin-state #$%pool
             #$jellyfin-sandboxed
             "--datadir" #$(string-append %jellyfin-state "/data")
             "--configdir" #$(string-append %jellyfin-state "/config")
             "--cachedir" #$%jellyfin-cache
             "--logdir" #$(string-append %jellyfin-state "/log")
             "--ffmpeg" #$(file-append ffmpeg-pausable "/bin/ffmpeg"))
       #:user "jellyfin" #:group "jellyfin"
       ;; rtorrent: leer las descargas.  video: usar la gráfica.
       #:supplementary-groups '("rtorrent" "video")
       #:directory #$%jellyfin-state
       #:file-creation-mask #o077
       #:environment-variables
       (list (string-append "HOME=" #$%jellyfin-state)
             (string-append "SSL_CERT_DIR="
                            #$(file-append nss-certs "/etc/ssl/certs"))
             (string-append "LIBVA_DRIVERS_PATH="
                            #$(file-append intel-media-driver/nonfree "/lib/dri"))
             "LIBVA_DRIVER_NAME=iHD"
             (string-append "XDG_DATA_DIRS=" #$(file-append font-dejavu "/share"))
             "DOTNET_CLI_TELEMETRY_OPTOUT=1")))
   (stop #~(make-kill-destructor #:grace-period 20))))

;; Copias que Jellyfin ve en lugar del original: misma ruta que en completed/.  Aquí van las
;; de vídeos con Dolby Vision a las que se les ha quitado (ver CLAUDE.md).
(define %jellyfin-copies (string-append %pool "/media/sin-dolby-vision"))

(define jellyfin-copies
  (program-file
   "jellyfin-copies"
   #~(begin
       (setenv "PATH" (string-join
                       (map (lambda (dir) (string-append dir "/bin"))
                            (list #$coreutils #$findutils #$procps #$util-linux))
                       ":"))
       (execl #$(file-append bash-minimal "/bin/bash") "bash"
              #$(local-file "jellyfin-copies.sh")
              "watch" #$%jellyfin-copies
              #$(string-append %pool "/torrents/completed")))))

;; Como root: monta dentro del contenedor de Jellyfin.  Es un servicio aparte, y no parte
;; del arranque de Jellyfin, para que un fallo aquí no lo deje sin arrancar.
(define jellyfin-copies-shepherd-service
  (shepherd-service
   (documentation "Muestra en Jellyfin las copias sin Dolby Vision.")
   (provision '(jellyfin-copies))
   (requirement '(user-processes pool))
   (start #~(make-forkexec-constructor (list #$jellyfin-copies)
                                       #:log-file "/var/log/jellyfin-copies.log"))
   (stop #~(make-kill-destructor))))

(define jellyfin-services
  (list
   (simple-service 'jellyfin-account account-service-type
                   (list (user-group (name "jellyfin") (system? #t))
                         (user-account
                          (name "jellyfin")
                          (group "jellyfin")
                          (supplementary-groups '("rtorrent" "video"))
                          (system? #t)
                          (comment "Jellyfin")
                          (home-directory "/var/empty")
                          (create-home-directory? #f)
                          (shell (file-append shadow "/sbin/nologin")))))
   (simple-service 'jellyfin-directory activation-service-type
                   (with-imported-modules '((guix build utils))
                     #~(begin
                         (use-modules (guix build utils))
                         (let ((user (getpwnam "jellyfin")))
                           (mkdir-p #$%jellyfin-state)
                           (chown #$%jellyfin-state
                                  (passwd:uid user) (passwd:gid user))
                           (chmod #$%jellyfin-state #o700))
                         ;; Las carpetas de etiquetas que tienen biblioteca: Jellyfin
                         ;; solo vigila las que existen cuando arranca.
                         (let ((user (getpwnam "rtorrent")))
                           (for-each
                            (lambda (folder)
                              (let ((dir (string-append #$%data1 "/" folder)))
                                (mkdir-p dir)
                                (chown dir (passwd:uid user) (passwd:gid user))
                                (chmod dir #o2770)))
                            '#$(filter (lambda (folder)
                                         (string-prefix? "torrents/completed/" folder))
                                       (append-map cddr %jellyfin-libraries)))))))
   (simple-service 'jellyfin shepherd-root-service-type
                   (list jellyfin-transcodes-shepherd-service
                         jellyfin-transcodes-clean-shepherd-service
                         jellyfin-shepherd-service
                         jellyfin-copies-shepherd-service))))
