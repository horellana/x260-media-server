;; Mantiene abierto en el router el puerto de rtorrent por IPv6 aunque el
;; proveedor cambie el prefijo.  Se carga desde x260.scm.
;;
;; Corre con su propio usuario, en un contenedor que solo ve su directorio.  La
;; contraseña del router está ahí y no en este repositorio (ver README.md).
(use-modules (gnu)
             (gnu build linux-container)
             (gnu services shepherd)
             (gnu system file-systems)
             (gnu system shadow)
             (guix gexp)
             (guix least-authority))
(use-package-modules admin python)

(define %router-state "/var/lib/router-sync")
(define %router-host "192.168.100.1")
(define %router-user "entel")
(define %router-rule "x260v6")          ;nombre de la regla en el router

(define router-sync.py (local-file "router-ipv6-sync.py"))

(define python-router-sandboxed
  (least-authority-wrapper
   (file-append python "/bin/python3")
   #:name "router-sync-sandboxed"
   #:mappings (list (file-system-mapping (source %router-state) (target source)
                                         (writable? #t))
                    (file-system-mapping (source router-sync.py) (target source)))
   #:namespaces (delq 'net %namespaces)))

(define router-shepherd-services
  (list
   (shepherd-service
    (documentation "Corrige la regla IPv6 del router si cambia la dirección.")
    (provision '(router-sync))
    (requirement '(user-processes networking syslogd))
    (modules '((shepherd service timer)))
    (start #~(make-timer-constructor
              (cron-string->calendar-event "*/5 * * * *")
              (command (list #$python-router-sandboxed "-I" "-B" "-u"
                             #$router-sync.py
                             "--host" #$%router-host
                             "--user" #$%router-user
                             "--rule" #$%router-rule
                             "--directory" #$%router-state)
                       #:user "router-sync" #:group "router-sync"
                       #:directory "/"
                       #:environment-variables '("LANG=C.UTF-8"))
              #:wait-for-termination? #t))
    (stop #~(make-timer-destructor))
    (actions (list shepherd-trigger-action)))))

(define %router-accounts
  (list (user-group (name "router-sync") (system? #t))
        (user-account
         (name "router-sync")
         (group "router-sync")
         (system? #t)
         (comment "Regla IPv6 del router")
         (home-directory "/var/empty")
         (create-home-directory? #f)
         (shell (file-append shadow "/sbin/nologin")))))

(define %router-activation
  (with-imported-modules '((guix build utils))
    #~(begin
        (use-modules (guix build utils))
        (let* ((user (getpwnam "router-sync"))
               (password (string-append #$%router-state "/password"))
               (own (lambda (file mode)
                      (chown file (passwd:uid user) (passwd:gid user))
                      (chmod file mode))))
          (mkdir-p #$%router-state)
          (own #$%router-state #o700)
          ;; Se crea vacío para que ya tenga permisos al escribir la contraseña.
          (unless (file-exists? password)
            (call-with-output-file password (const #t)))
          (own password #o400)))))

(define router-services
  (list (simple-service 'router-accounts account-service-type %router-accounts)
        (simple-service 'router-directory activation-service-type
                        %router-activation)
        (simple-service 'router-timer shepherd-root-service-type
                        router-shepherd-services)))
