;; Subtítulos en español sincronizados para Jellyfin (subtitles/).  Se carga desde x260.scm,
;; después de x260-torrent.scm (map-ro, map-rw y %dns-mappings).
;;
;; Dos procesos, cada uno con su usuario y en un contenedor:
;; - `run' habla con las fuentes de subtítulos (Internet) y con una cuenta de Jellyfin
;;   sin privilegios.  Lee los vídeos y analiza audio y archivos de fuera.
;; - `clean' borra los subtítulos marcados que sobran.  Jellyfin solo deja borrar a un
;;   administrador: es el único con esa clave y no recibe nada de Internet.
;;
;; Las credenciales no están aquí ni pasan por los argumentos.  Sus archivos son de root y
;; cada servicio solo puede leerlos, por su grupo: ni `run' ni `clean' pueden cambiarlos, y
;; root no sigue enlaces puestos por ellos al arreglar los permisos.
(use-modules (gnu)
             (gnu build linux-container)
             (gnu services shepherd)
             (gnu system file-systems)
             (gnu system shadow)
             (guix build-system trivial)
             (guix gexp)
             (guix least-authority)
             ((guix licenses) #:prefix license:)
             (guix packages)
             (srfi srfi-1))
(use-package-modules admin base bash linux nss video)

(load "jellyfin-subtitles-package.scm") ;jellyfin-subtitles

(define %subtitles-user "subtitles")
(define %clean-user "subtitles-clean")
(define %subtitles-directory "/var/lib/jellyfin-subtitles")
(define %subtitles-state (string-append %subtitles-directory "/state"))
(define %opensubtitles-file
  (string-append %subtitles-directory "/opensubtitles.json"))
(define %account-file (string-append %subtitles-directory "/account.json"))
(define %clean-directory "/var/lib/subtitles-clean")
(define %admin-key-file (string-append %clean-directory "/admin-key"))
(define %jellyfin-url "http://127.0.0.1:8096")
;; Métricas: una carpeta por proceso, la única de las dos que ve y en la que escribe.  Las
;; lee x260-metrics (x260-monitoring.scm), no node-exporter.
(define %subtitles-metrics-directory "/var/lib/prometheus/subtitles")
(define %clean-metrics-directory "/var/lib/prometheus/subtitles-clean")
(define %subtitles-metrics-file
  (string-append %subtitles-metrics-directory "/subtitles.prom"))
(define %clean-metrics-file
  (string-append %clean-metrics-directory "/subtitles-clean.prom"))
;; Las carpetas que ve Jellyfin (ver x260-jellyfin.scm).
(define %subtitles-media
  (list (string-append %pool "/torrents/completed")
        (string-append %pool "/media")))

(define jellyfin-subtitles-program
  (file-append jellyfin-subtitles "/bin/jellyfin-subtitles"))

;; Sin 'net en la lista: hablan con Jellyfin por 127.0.0.1.  Con su espacio de PID, si el
;; proceso muere también mueren el alineador y ffmpeg.
(define (subtitles-sandbox name program mappings)
  (least-authority-wrapper
   program
   #:name name
   #:mappings mappings
   #:preserved-environment-variables '("SSL_CERT_DIR")
   #:namespaces (delq 'net %namespaces)))

(define jellyfin-subtitles-sandboxed
  (subtitles-sandbox
   "jellyfin-subtitles-sandboxed" jellyfin-subtitles-program
   ;; El estado va dentro de la carpeta de solo lectura: tiene que montarse después.
   (append (list (map-ro %subtitles-directory)
                 (map-rw %subtitles-state)
                 (map-rw %subtitles-metrics-directory))
           (map map-ro (append %subtitles-media (list ffmpeg nss-certs)))
           %dns-mappings)))

(define jellyfin-subtitles-clean-sandboxed
  (subtitles-sandbox
   "jellyfin-subtitles-clean-sandboxed" jellyfin-subtitles-program
   (list (map-ro %clean-directory)
         (map-rw %clean-metrics-directory))))

;; Sin credenciales (como recién instalado) no hace nada ni escribe nada.
(define (when-configured name files command)
  (program-file
   name
   #~(begin
       (use-modules (srfi srfi-1))
       (when (every (lambda (file)
                      (and (file-exists? file) (> (stat:size (stat file)) 0)))
                    '#$files)
         (let ((command (list #$@command)))
           (apply execl (car command) command))))))

(define jellyfin-subtitles-run
  (append
   (list jellyfin-subtitles-sandboxed "run"
         "--jellyfin-url" %jellyfin-url
         "--state-dir" %subtitles-state
         "--opensubtitles-file" %opensubtitles-file
         "--account-file" %account-file
         "--metrics-file" %subtitles-metrics-file
         "--ffmpeg" (file-append ffmpeg "/bin/ffmpeg"))
   (append-map (lambda (root) (list "--media-root" root))
               %subtitles-media)))

;; Una pasada cada 10 minutos, para buscar pronto lo recién descargado o añadido a mano
;; (la primera, a los 2 minutos, con Jellyfin ya en marcha).  Es un bucle y no un
;; temporizador de Shepherd, que anota dos líneas en su registro en cada lanzamiento: 288 al
;; día aunque no haya nada que hacer.  Sin la cuenta de Jellyfin (como recién instalado) no
;; lanza ni escribe nada; la de OpenSubtitles.com es opcional y la mira el programa.  El
;; límite de cada pasada (8 h) lo aplica el programa: desde fuera solo se llega al envoltorio
;; y el contenedor seguiría, con el cerrojo.  Al detener el servicio, Shepherd manda la señal
;; a todo el grupo, envoltorio y contenedor incluidos.
;;
;; El registro es solo el JSON del programa: lo que bash diga por su cuenta (que una pasada
;; murió por una señal) se descarta, y el programa conserva su salida de errores en el 3.
(define jellyfin-subtitles-loop
  (mixed-text-file
   "jellyfin-subtitles-loop"
   coreutils "/bin/sleep 120\n"
   "exec 3>&2 2>/dev/null\n"
   "while :; do\n"
   "  if [ -s " %account-file " ]; then\n"
   "   "
   #~(string-append #$@(append-map (lambda (word) (list " " word))
                                   jellyfin-subtitles-run))
   " 2>&3\n"
   "  fi\n"
   "  " coreutils "/bin/sleep 600\n"
   "done\n"))

;; No espera a la red: solo habla con este equipo.  Su límite (1 h) también lo aplica el
;; programa: el de Shepherd solo avisaría al envoltorio.
(define jellyfin-subtitles-clean
  (when-configured
   "jellyfin-subtitles-clean"
   (list %admin-key-file)
   (list jellyfin-subtitles-clean-sandboxed "clean"
         "--jellyfin-url" %jellyfin-url
         "--admin-key-file" %admin-key-file
         "--metrics-file" %clean-metrics-file)))

;; sudo jellyfin-subtitles-register ADMINISTRADOR
;; Pide su contraseña (la lee el programa, sin mostrarla) y deja la cuenta de `run' y la
;; clave de `clean'.  El programa los crea como root con modo 0600, en carpetas donde solo
;; escribe root: nadie más los lee antes de que tengan su grupo.
(define jellyfin-subtitles-register
  (program-file
   "jellyfin-subtitles-register"
   #~(begin
       (define (fail message)
         (format (current-error-port) "~a~%" message)
         (exit 1))
       (unless (zero? (getuid))
         (fail "Hay que ejecutarlo con sudo."))
       (unless (= 2 (length (command-line)))
         (fail "uso: sudo jellyfin-subtitles-register ADMINISTRADOR-DE-JELLYFIN"))
       (define (give file group)
         (when (file-exists? file)
           (chown file 0 (group:gid (getgrnam group)))
           (chmod file #o440)))
       (umask #o077)
       (let ((status (system* #$jellyfin-subtitles-program "register"
                              "--jellyfin-url" #$%jellyfin-url
                              "--account-file" #$%account-file
                              "--admin-key-file" #$%admin-key-file
                              "--admin-user" (cadr (command-line)))))
         ;; También si falla a medias: puede haber escrito uno de los dos.
         (give #$%account-file #$%subtitles-user)
         (give #$%admin-key-file #$%clean-user)
         (unless (eqv? 0 (status:exit-val status))
           (exit 1))
         (format #t "Listo.  La cuenta de OpenSubtitles.com, opcional, va en ~a~%"
                 #$%opensubtitles-file)))))

;; El perfil del sistema solo admite paquetes.
(define jellyfin-subtitles-register-command
  (package
    (name "jellyfin-subtitles-register")
    (version "1")
    (source #f)
    (build-system trivial-build-system)
    (arguments
     (list #:builder
           #~(let ((bin (string-append #$output "/bin")))
               (mkdir #$output)
               (mkdir bin)
               (symlink #$jellyfin-subtitles-register
                        (string-append bin "/jellyfin-subtitles-register")))))
    (home-page "https://github.com/horellana/x260-media-server")
    (synopsis "Prepara las cuentas de Jellyfin de los subtítulos")
    (description synopsis)
    (license license:expat)))

(define subtitles-shepherd-services
  (list
   ;; Sin nscd, por lo mismo que rtorrent (ver x260-torrent.scm).
   ;; `herd restart jellyfin-subtitles' adelanta la siguiente pasada a 2 minutos.
   (shepherd-service
    (documentation "Busca y sincroniza los subtítulos que faltan.")
    (provision '(jellyfin-subtitles))
    (requirement '(user-processes networking syslogd pool))
    (start
     #~(make-forkexec-constructor
        ;; La red se espera una vez, al arrancar, no en cada pasada.  Proceso de fondo:
        ;; CPU y disco solo cuando nadie más los quiere.
        (list #$(file-append coreutils "/bin/nice") "-n" "19"
              #$(file-append util-linux "/bin/ionice") "-c" "3"
              #$wait-for-network #$(file-append bash-minimal "/bin/bash")
              #$jellyfin-subtitles-loop)
        #:user #$%subtitles-user #:group #$%subtitles-user
        #:supplementary-groups '("rtorrent") ;leer las descargas
        #:directory "/"
        #:environment-variables
        (list (string-append "SSL_CERT_DIR="
                             #$(file-append nss-certs "/etc/ssl/certs")))
        #:log-file "/var/log/jellyfin-subtitles.log"))
    (stop #~(make-kill-destructor)))
   ;; `clean' va por su cuenta: lo que sobra es raro (un marcado que se ha podido mejorar)
   ;; y no molesta unas horas.  Puede coincidir con una pasada y el programa lo admite.
   (shepherd-service
    (documentation "Borra los subtítulos marcados que ya sobran.")
    (provision '(jellyfin-subtitles-clean))
    (requirement '(user-processes networking syslogd))
    (modules '((shepherd service timer)))
    (start
     #~(make-timer-constructor
        (cron-string->calendar-event "15 */6 * * *")
        (command (list #$jellyfin-subtitles-clean)
                 #:user #$%clean-user #:group #$%clean-user
                 #:supplementary-groups '()
                 #:directory "/"
                 #:environment-variables '())
        #:log-file "/var/log/jellyfin-subtitles-clean.log"
        #:wait-for-termination? #t))
    (stop #~(make-timer-destructor))
    (actions (list shepherd-trigger-action)))))

(define %subtitles-accounts
  (append
   (map (lambda (name) (user-group (name name) (system? #t)))
        (list %subtitles-user %clean-user))
   (map (lambda (name groups comment)
          (user-account
           (name name)
           (group name)
           (supplementary-groups groups)
           (system? #t)
           (comment comment)
           (home-directory "/var/empty")
           (create-home-directory? #f)
           (shell (file-append shadow "/sbin/nologin"))))
        (list %subtitles-user %clean-user)
        '(("rtorrent") ())
        '("Subtitulos de Jellyfin" "Limpieza de subtitulos"))))

(define %subtitles-activation
  (with-imported-modules '((guix build utils))
    #~(begin
        (use-modules (guix build utils))
        (define (own file user group mode)
          (chown file (passwd:uid (getpwnam user)) (group:gid (getgrnam group)))
          (chmod file mode))
        (mkdir-p #$%subtitles-state)
        (own #$%subtitles-directory "root" #$%subtitles-user #o750)
        (own #$%subtitles-state #$%subtitles-user #$%subtitles-user #o700)
        ;; Se crea vacío para que ya tenga permisos al escribir las credenciales.
        (unless (file-exists? #$%opensubtitles-file)
          (call-with-output-file #$%opensubtitles-file (const #t)))
        (own #$%opensubtitles-file "root" #$%subtitles-user #o440)
        (when (file-exists? #$%account-file)
          (own #$%account-file "root" #$%subtitles-user #o440))
        ;; No llevan secretos; /var/lib/prometheus y cada carpeta se pueden recorrer.
        (for-each (lambda (directory user)
                    (mkdir-p directory)
                    (chmod (dirname directory) #o755)
                    (own directory user user #o755))
                  (list #$%subtitles-metrics-directory #$%clean-metrics-directory)
                  (list #$%subtitles-user #$%clean-user))
        (mkdir-p #$%clean-directory)
        (own #$%clean-directory "root" #$%clean-user #o750)
        (when (file-exists? #$%admin-key-file)
          (own #$%admin-key-file "root" #$%clean-user #o440)))))

(define subtitles-services
  (list (simple-service 'subtitles-accounts account-service-type
                        %subtitles-accounts)
        (simple-service 'subtitles-directories activation-service-type
                        %subtitles-activation)
        (simple-service 'subtitles-register profile-service-type
                        (list jellyfin-subtitles-register-command))
        (simple-service 'subtitles-timers shepherd-root-service-type
                        subtitles-shepherd-services)))
