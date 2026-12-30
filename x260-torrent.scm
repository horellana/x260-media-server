;; rtorrent + Flood para el X260.  Se carga desde x260.scm.
;;
;; - rtorrent y flood son usuarios de sistema distintos y sin login.  Cada uno
;;   corre en un contenedor que solo ve los directorios listados en #:mappings.
;; - Flood habla con rtorrent por un socket Unix.  Quien accede a ese socket
;;   puede ejecutar órdenes como rtorrent, por eso no se expone en la red.
;; - Sin DHT ni PEX, y con puerto fijo.
(use-modules (gnu)
             (gnu build linux-container)
             (gnu services shepherd)
             (gnu system file-systems)
             (gnu system shadow)
             (guix build-system copy)
             (guix download)
             (guix gexp)
             (guix least-authority)
             ((guix licenses) #:prefix license:)
             (guix packages))
(use-package-modules admin base bash bittorrent node nss)

;; Público: hay que redirigirlo en el router (TCP) hacia el X260.
(define %torrent-port 52165)
;; Solo a través de nginx (ver x260-web.scm).
(define %flood-port 3000)

;; Dentro del mergerfs de x260-storage.scm.
(define %downloads "/srv/pool/torrents")
;; La misma carpeta en el disco: al activar, el mergerfs aún no está montado.
(define %downloads-on-disk "/mnt/data1/torrents")
(define %rtorrent-state "/var/lib/rtorrent")
(define %rtorrent-run "/var/run/rtorrent")
(define %rtorrent-socket (string-append %rtorrent-run "/rpc.sock"))
(define %flood-state "/var/lib/flood")

;; El paquete de npm ya viene compilado y no tiene dependencias.  Para
;; actualizarlo: cambiar la versión y el hash (`guix download URL`).
(define flood
  (package
    (name "flood")
    (version "4.20.1")
    (source (origin
              (method url-fetch)
              (uri (string-append "https://registry.npmjs.org/flood/-/flood-"
                                  version ".tgz"))
              (sha256
               (base32
                "1isps37dnyx4x48x7b07qb1vrq39rb63p7h5v00n7ayw11wrg796"))))
    (build-system copy-build-system)
    (arguments (list #:install-plan #~'(("." "lib/flood"))))
    (home-page "https://flood.js.org")
    (synopsis "Interfaz web para clientes de torrents")
    (description "Flood es una interfaz web para rTorrent y otros clientes.")
    (license license:gpl3)))

(define sort-script
  (mixed-text-file "torrent-sort" "PATH=" coreutils "/bin\n. "
                   (local-file "torrent-sort.sh") "\n"))

(define rtorrent.rc
  (mixed-text-file "rtorrent.rc" "
system.daemon.set = true
system.umask.set = 0007

directory.default.set = " %downloads "/downloading
session.path.set = " %rtorrent-state "
# Shepherd ya garantiza una sola instancia; tras un corte de luz el bloqueo
# antiguo impediría arrancar.
session.use_lock.set = no

network.scgi.open_local = " %rtorrent-socket "

network.listen.port.range.set = " (number->string %torrent-port) "-"
(number->string %torrent-port) "
network.listen.port.random.set = no

# Sin descubrimiento de pares por DHT ni PEX.
dht.mode.set = disable
protocol.pex.set = no
trackers.use_udp.set = yes
protocol.encryption.set = allow_incoming,try_outgoing,enable_retry

network.http.capath.set = " nss-certs "/etc/ssl/certs
pieces.memory.max.set = 1024M
pieces.hash.on_completion.set = yes

# Cada torrent terminado va a completed/CATEGORÍA (etiqueta de Flood).  Se mira cada
# 30 s, pero solo se actúa si la etiqueta no es la de la última vez (`sorted'): al
# terminar (y verificarse) y al cambiarla.  Moverlo exige pararlo; uno ya parado sigue parado.
method.insert = sort.tag, simple, \"cat=tag:,(d.custom1)\"
method.insert = sort.files, simple, \"\
d.directory.set=(execute.capture," bash-minimal "/bin/bash," sort-script ",move,(d.base_path),(d.custom,move_to))\"
method.insert = sort.restart, simple, \"d.stop=;d.close=;sort.files=;d.start=\"
method.insert = sort.closed, simple, \"d.close=;sort.files=\"
method.insert = sort.move, simple, \"\
branch=d.state=,sort.restart=,sort.closed=;d.custom.set=move_to,\"
method.insert = sort.update, simple, \"\
d.custom.set=sorted,(sort.tag);\
d.custom.set=move_to,(execute.capture," bash-minimal "/bin/bash," sort-script ",target," %downloads ",(d.base_path),(d.custom1));\
branch=d.custom=move_to,sort.move=;d.save_full_session=\"
method.insert = sort.changed, simple, \"not=(equal,sort.tag=,d.custom=sorted)\"
method.insert = sort.check, simple, \"\
branch=\\\"and={d.complete=,not=(d.hashing),sort.changed=}\\\",sort.update=\"
schedule = sort_completed, 30, 30, \"d.multicall=main,sort.check=\"
"))

(define (map-rw directory)
  (file-system-mapping (source directory) (target source) (writable? #t)))
(define (map-ro file)
  (file-system-mapping (source file) (target source)))

;; Resolución de nombres.
(define %dns-mappings
  (map map-ro '("/etc/resolv.conf" "/etc/hosts" "/etc/nsswitch.conf"
                "/etc/services" "/var/run/nscd")))

(define %torrent-namespaces (delq 'net %namespaces))

(define rtorrent-sandboxed
  (least-authority-wrapper
   (file-append rtorrent "/bin/rtorrent")
   #:name "rtorrent-sandboxed"
   #:mappings (append (list (map-rw %downloads)
                            (map-rw %rtorrent-state)
                            (map-rw %rtorrent-run)
                            (map-ro rtorrent.rc)
                            (map-ro nss-certs))
                      %dns-mappings)
   #:namespaces %torrent-namespaces))

(define node-sandboxed
  (least-authority-wrapper
   (file-append node-lts "/bin/node")
   #:name "flood-sandboxed"
   #:mappings (append (list (map-rw %flood-state)
                            (map-rw %downloads) ;crear carpetas y borrar datos
                            (map-ro %rtorrent-run)
                            (map-ro flood)
                            (map-ro coreutils) ;usa `df`
                            (map-ro nss-certs))
                      %dns-mappings)
   #:preserved-environment-variables '("HOME" "PATH" "NODE_ENV" "SSL_CERT_DIR")
   #:namespaces %torrent-namespaces))

(define torrent-shepherd-services
  (list
   (shepherd-service
    (documentation "Cliente BitTorrent rTorrent.")
    (provision '(rtorrent))
    ;; Sin nscd: NetworkManager lo reinicia cuando cambia la red, y Shepherd
    ;; reiniciaría también estos servicios.  Si coincide con un apagado, el
    ;; equipo se cuelga (visto en una VM el 2026-12-28).
    (requirement '(user-processes networking syslogd pool))
    (start
     #~(lambda _
         ;; Un socket de una ejecución anterior impediría abrir el nuevo.
         (when (file-exists? #$%rtorrent-socket)
           (delete-file #$%rtorrent-socket))
         ((make-forkexec-constructor
           ;; Proceso de fondo: prioridad mínima de CPU.
           (list #$(file-append coreutils "/bin/nice") "-n" "19"
                 #$wait-for-network #$rtorrent-sandboxed "-n" "-o"
                 (string-append "import=" #$rtorrent.rc))
           #:user "rtorrent" #:group "rtorrent"
           #:directory "/"
           #:file-creation-mask #o007
           #:environment-variables '()
           #:resource-limits '((nofile 8192 8192))))))
    ;; Con SIGINT anuncia su parada antes de cerrarse; con SIGTERM no.
    (stop #~(make-kill-destructor SIGINT #:grace-period 20)))
   (shepherd-service
    (documentation "Interfaz web Flood para rTorrent.")
    (provision '(flood))
    (requirement '(user-processes networking pool rtorrent))
    (start
     #~(make-forkexec-constructor
        (list #$wait-for-network #$node-sandboxed
              #$(file-append flood "/lib/flood/dist/index.js")
              "--host" "127.0.0.1"
              "--port" #$(number->string %flood-port)
              "--baseuri" "/flood"
              "--rundir" #$%flood-state
              "--allowedpath" #$%downloads)
        #:user "flood" #:group "flood"
        #:supplementary-groups '("rtorrent")
        #:directory "/"
        #:file-creation-mask #o007
        #:environment-variables
        (list (string-append "HOME=" #$%flood-state)
              (string-append "PATH=" #$(file-append coreutils "/bin"))
              "NODE_ENV=production"
              (string-append "SSL_CERT_DIR="
                             #$(file-append nss-certs "/etc/ssl/certs")))))
    (stop #~(make-kill-destructor)))))

(define %torrent-groups
  (list (user-group (name "rtorrent") (system? #t))
        (user-group (name "flood") (system? #t))))

(define %torrent-users
  (list (user-account
         (name "rtorrent")
         (group "rtorrent")
         (system? #t)
         (comment "rTorrent")
         (home-directory "/var/empty")
         (create-home-directory? #f)
         (shell (file-append shadow "/sbin/nologin")))
        (user-account
         (name "flood")
         (group "flood")
         (supplementary-groups '("rtorrent"))
         (system? #t)
         (comment "Flood")
         (home-directory "/var/empty")
         (create-home-directory? #f)
         (shell (file-append shadow "/sbin/nologin")))))

(define %torrent-activation
  (with-imported-modules '((guix build utils))
    #~(begin
        (use-modules (guix build utils))
        (define (dir path user group mode)
          (mkdir-p path)
          (chown path (passwd:uid (getpwnam user)) (group:gid (getgrnam group)))
          (chmod path mode))
        ;; setgid: lo que cree Flood queda en el grupo rtorrent.
        (for-each (lambda (name)
                    (dir (string-append #$%downloads-on-disk name)
                         "rtorrent" "rtorrent" #o2770))
                  '("" "/downloading" "/completed"))
        (dir #$%rtorrent-state "rtorrent" "rtorrent" #o700)
        (dir #$%rtorrent-run "rtorrent" "rtorrent" #o750)
        (dir #$%flood-state "flood" "flood" #o700))))

(define torrent-services
  (list (simple-service 'torrent-accounts account-service-type
                        (append %torrent-groups %torrent-users))
        (simple-service 'torrent-directories activation-service-type
                        %torrent-activation)
        (simple-service 'torrent-daemons shepherd-root-service-type
                        torrent-shepherd-services)))
