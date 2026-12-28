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
             (guix least-authority))
(use-package-modules admin fonts nss video)

(define jellyfin (load "jellyfin-package.scm"))

(define %jellyfin-state "/var/lib/jellyfin")
(define %jellyfin-cache "/var/lib/jellyfin/cache")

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
                          ffmpeg intel-media-driver nss-certs font-dejavu
                          "/sys/dev/char" "/sys/devices/pci0000:00"
                          "/etc/resolv.conf" "/etc/hosts" "/etc/nsswitch.conf"
                          "/etc/services" "/var/run/nscd")))
     #:preserved-environment-variables
     '("HOME" "SSL_CERT_DIR" "LIBVA_DRIVERS_PATH" "LIBVA_DRIVER_NAME"
       "XDG_DATA_DIRS" "DOTNET_CLI_TELEMETRY_OPTOUT")
     #:namespaces (delq 'net %namespaces))))

(define jellyfin-shepherd-service
  (shepherd-service
   (documentation "Servidor multimedia Jellyfin.")
   (provision '(jellyfin))
   ;; Sin nscd, por lo mismo que rtorrent (ver x260-torrent.scm).
   (requirement '(user-processes networking pool udev))
   (start
    #~(make-forkexec-constructor
       (list #$jellyfin-sandboxed
             "--datadir" #$(string-append %jellyfin-state "/data")
             "--configdir" #$(string-append %jellyfin-state "/config")
             "--cachedir" #$%jellyfin-cache
             "--logdir" #$(string-append %jellyfin-state "/log")
             "--ffmpeg" #$(file-append ffmpeg "/bin/ffmpeg"))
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
                            #$(file-append intel-media-driver "/lib/dri"))
             "LIBVA_DRIVER_NAME=iHD"
             (string-append "XDG_DATA_DIRS=" #$(file-append font-dejavu "/share"))
             "DOTNET_CLI_TELEMETRY_OPTOUT=1")))
   (stop #~(make-kill-destructor #:grace-period 20))))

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
                           (chmod #$%jellyfin-state #o700)))))
   (simple-service 'jellyfin shepherd-root-service-type
                   (list jellyfin-shepherd-service))))
