;; Deploys desde GitHub Actions.  Se carga desde x260.scm.
;;
;; El runner atiende al repositorio privado x260-deploy: en el público, cualquiera
;; podría abrir un PR que se ejecutara aquí.  No tiene permiso para instalar nada:
;; solo pide «instala este commit» por un socket, y deploy-from-github.py, como root,
;; comprueba por su cuenta que está en master y que pasó las pruebas.
;;
;; Se registra una sola vez, con `sudo github-runner-register`.
(use-modules (gnu)
             (gnu build linux-container)
             (gnu services shepherd)
             (gnu services sysctl)
             (gnu system file-systems)
             (gnu system shadow)
             (guix build-system trivial)
             (guix gexp)
             (guix least-authority)
             ((guix licenses) #:prefix license:)
             (guix packages))
(use-package-modules admin base bash linux nss python version-control)

(load "x260-github-runner.scm")         ;github-runner

(define %deploy-repository "https://github.com/horellana/x260-deploy")
(define %runner-user "github-runner")
(define %runner-state "/var/lib/github-runner")
(define %deploy-state "/var/lib/github-deploy")
(define %deploy-socket "/run/github-deploy/socket")

;; lowest-priority ORDEN...: solo usa la CPU y el disco que nadie más quiere.
;; Necesita kernel.sched_autogroup_enabled=0 (al final).
(define lowest-priority
  (program-file
   "lowest-priority"
   #~(begin
       (apply execl #$(file-append coreutils "/bin/nice") "nice" "-n" "19"
              #$(file-append util-linux "/bin/ionice") "-c" "3"
              #$(file-append util-linux "/bin/chrt") "--idle" "0"
              (cdr (command-line))))))

;; request-deploy COMMIT|master: lo que ejecuta el workflow.
(define request-deploy
  (program-file
   "request-deploy"
   #~(begin
       (use-modules (ice-9 match) (ice-9 rdelim))
       ;; El contenedor no tiene idiomas: sin esto, las tildes salen como «??».
       (fluid-set! %default-port-encoding "UTF-8")
       (set-port-encoding! (current-output-port) "UTF-8")
       (match (command-line)
         ((_ commit)
          (let ((port (socket AF_UNIX SOCK_STREAM 0)))
            (set-port-encoding! port "UTF-8")
            (connect port AF_UNIX #$%deploy-socket)
            (display (string-append commit "\n") port)
            (force-output port)
            (let loop ((last ""))
              (let ((line (read-line port)))
                (if (eof-object? line)
                    (exit (if (string=? last "RESULT ok") 0 1))
                    (begin
                      (display line)
                      (newline)
                      (force-output)
                      (loop line)))))))
         (_ (display "uso: request-deploy COMMIT|master\n" (current-error-port))
            (exit 2))))))

;; Los únicos programas que ve un trabajo.
(define runner-tools
  (file-union "github-runner-tools"
              `(("bash" ,(file-append bash-minimal "/bin/bash"))
                ("sh" ,(file-append bash-minimal "/bin/sh"))
                ;; Lo usa el registro; sin él termina con error.
                ("chmod" ,(file-append coreutils "/bin/chmod"))
                ("request-deploy" ,request-deploy))))

;; El runner escribe en la carpeta que contiene a la suya (bin): se monta la del
;; paquete dentro de su estado, en vez de copiarla.
(define runner-sandboxed
  (let ((ro (lambda* (file #:optional (target file))
              (file-system-mapping (source file) (target target)))))
    (least-authority-wrapper
     (program-file
      "github-runner-listener"
      #~(begin
          (chdir #$%runner-state)
          (apply execl #$(string-append %runner-state "/bin/Runner.Listener")
                 "Runner.Listener" (cdr (command-line)))))
     #:name "github-runner-sandboxed"
     #:mappings
     (cons* (file-system-mapping (source %runner-state) (target source)
                                 (writable? #t))
            (ro (file-append github-runner "/share/github-runner/bin")
                (string-append %runner-state "/bin"))
            (map ro (list github-runner runner-tools nss-certs
                          (dirname %deploy-socket)
                          "/etc/resolv.conf" "/etc/hosts" "/etc/nsswitch.conf"
                          "/etc/services")))
     #:preserved-environment-variables
     '("HOME" "PATH" "SSL_CERT_DIR" "DOTNET_SYSTEM_GLOBALIZATION_INVARIANT"
       "ACTIONS_RUNNER_INPUT_TOKEN")
     #:namespaces (delq 'net %namespaces))))

(define runner-environment
  #~(list (string-append "HOME=" #$%runner-state)
          (string-append "PATH=" #$runner-tools)
          (string-append "SSL_CERT_DIR=" #$(file-append nss-certs "/etc/ssl/certs"))
          ;; Sin ICU: no le hacen falta idiomas.
          "DOTNET_SYSTEM_GLOBALIZATION_INVARIANT=1"))

(define github-runner-register
  (program-file
   "github-runner-register"
   #~(begin
       (use-modules (ice-9 rdelim))
       (unless (zero? (getuid))
         (display "Hay que ejecutarlo con sudo.\n" (current-error-port))
         (exit 1))
       (display "Código de registro (caduca en una hora): ")
       (force-output)
       (let ((token (read-line)) (user (getpwnam #$%runner-user)))
         (setgroups #())
         (setgid (passwd:gid user))
         (setuid (passwd:uid user))
         (umask #o077)
         ;; Por el entorno: en los argumentos se vería con `ps`.
         (environ (cons (string-append "ACTIONS_RUNNER_INPUT_TOKEN=" token)
                        #$runner-environment))
         (execl #$runner-sandboxed "github-runner" "configure" "--unattended"
                "--url" #$%deploy-repository "--name" "x260" "--labels" "x260"
                "--replace" "--disableupdate")))))

;; El perfil del sistema solo admite paquetes.
(define github-runner-register-command
  (package
    (name "github-runner-register")
    (version "1")
    (source #f)
    (build-system trivial-build-system)
    (arguments
     (list #:builder
           #~(let ((bin (string-append #$output "/bin")))
               (mkdir #$output)
               (mkdir bin)
               (symlink #$github-runner-register
                        (string-append bin "/github-runner-register")))))
    (home-page "https://github.com/horellana/x260-media-server")
    (synopsis "Registra el runner del X260 en GitHub")
    (description synopsis)
    (license license:expat)))

(define github-deploy-shepherd-services
  (list
   ;; Escucha sin gastar nada: el programa solo corre durante un deploy.  No depende de
   ;; la red para que una petición durante el apagado no la vuelva a levantar.
   (shepherd-service
    (documentation "Instala un commit de master cuando lo pide el runner.")
    (provision '(github-deploy))
    (requirement '(user-processes))
    (modules `((shepherd endpoints) ,@%default-modules))
    (start #~(make-inetd-constructor
              (list #$lowest-priority
                    #$(file-append python "/bin/python3") "-I" "-B"
                    #$(local-file "deploy-from-github.py")
                    "--guix" "/home/hector/.config/guix/current/bin/guix"
                    "--herd" #$(file-append shepherd-1.0 "/bin/herd")
                    "--git" #$(file-append git-minimal "/bin/git")
                    "--state" #$%deploy-state
                    "--log-file" "/var/log/github-deploy.log")
              (list (endpoint (make-socket-address AF_UNIX #$%deploy-socket)
                              #:socket-owner "root"
                              #:socket-group #$%runner-user
                              #:socket-directory-permissions #o750))
              #:service-name-stem "github-deploy"
              #:max-connections 1
              #:environment-variables
              (list "HOME=/root"
                    "PATH=/run/current-system/profile/bin"
                    (string-append "SSL_CERT_DIR="
                                   #$(file-append nss-certs "/etc/ssl/certs"))
                    "SSL_CERT_FILE=/etc/ssl/certs/ca-certificates.crt"
                    "GIT_SSL_CAINFO=/etc/ssl/certs/ca-certificates.crt")))
    (stop #~(make-inetd-destructor)))
   (shepherd-service
    (documentation "Recibe de GitHub los trabajos del repositorio x260-deploy.")
    (provision '(github-runner))
    ;; nftables: sin sus reglas, el runner entraría a la red de casa.
    ;; Sin github-deploy: Shepherd, al reiniciarlo, pararía también el runner y cortaría
    ;; el trabajo que está esperando la respuesta del deploy.
    (requirement '(user-processes networking nftables))
    (respawn-delay 30)
    (start #~(let ((launch
                    (make-forkexec-constructor
                     (list #$lowest-priority #$wait-for-network
                           #$runner-sandboxed "run")
                     #:user #$%runner-user #:group #$%runner-user
                     #:directory #$%runner-state
                     #:file-creation-mask #o077
                     #:environment-variables #$runner-environment
                     #:log-file "/var/log/github-runner.log")))
               (lambda args
                 (if (file-exists? #$(string-append %runner-state "/.credentials"))
                     (apply launch args)
                     (begin
                       (display "github-runner: falta `sudo github-runner-register`\n")
                       #f)))))
    (stop #~(make-kill-destructor #:grace-period 20)))))

(define github-deploy-services
  (list
   (simple-service 'github-runner-account account-service-type
                   (list (user-group (name %runner-user) (system? #t))
                         (user-account
                          (name %runner-user)
                          (group %runner-user)
                          (system? #t)
                          (comment "Runner de GitHub Actions")
                          (home-directory "/var/empty")
                          (create-home-directory? #f)
                          (shell (file-append shadow "/sbin/nologin")))))
   (simple-service 'github-deploy-directories activation-service-type
                   (with-imported-modules '((guix build utils))
                     #~(begin
                         (use-modules (guix build utils))
                         (let ((user (getpwnam #$%runner-user)))
                           (mkdir-p #$%runner-state)
                           (chown #$%runner-state (passwd:uid user) (passwd:gid user))
                           (chmod #$%runner-state #o700))
                         (mkdir-p #$%deploy-state)
                         (chmod #$%deploy-state #o700))))
   ;; Por defecto el kernel reparte la CPU por sesiones, y chrt y nice solo cuentan
   ;; dentro de cada una: las compilaciones de guix-daemon, que abren la suya,
   ;; competirían de igual a igual con Jellyfin.
   (simple-service 'cpu-priority-between-sessions sysctl-service-type
                   '(("kernel.sched_autogroup_enabled" . "0")))
   (simple-service 'github-runner-register profile-service-type
                   (list github-runner-register-command))
   (simple-service 'github-deploy shepherd-root-service-type
                   github-deploy-shepherd-services)))
