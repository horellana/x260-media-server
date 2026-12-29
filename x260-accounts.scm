;; Cuentas iniciales de Flood y Jellyfin.  Se carga desde x260.scm.
;;
;; En una instalación nueva, el primero que abre esas webs se convierte en
;; administrador.  Este servicio se adelanta: crea la cuenta con una contraseña
;; aleatoria y la deja en %accounts-state, que solo puede leer root.  Si ya hay
;; cuenta no hace nada.
(use-modules (gnu)
             (gnu services shepherd)
             (gnu system shadow)
             (guix gexp))
(use-package-modules admin curl)

(define %accounts-state "/var/lib/first-accounts")
(define %accounts-user "hector")

;; first-accounts CARPETA USUARIO SOCKET-DE-RTORRENT
(define first-accounts
  (program-file
   "first-accounts"
   #~(begin
       (use-modules (ice-9 binary-ports) (ice-9 match) (ice-9 popen)
                    (ice-9 regex)
                    (ice-9 textual-ports) (rnrs bytevectors) (srfi srfi-1))
       (define flood "http://127.0.0.1:3000/flood/api")
       (define jellyfin "http://127.0.0.1:8096")

       ;; Respuesta, o #f si falla.  El cuerpo va por la entrada estándar: en los
       ;; argumentos, la contraseña se vería con `ps`.
       (define (request url body)
         (let* ((arguments
                 (append (list #$(file-append curl "/bin/curl")
                               "-sf" "--connect-timeout" "3" "--max-time" "15")
                         (if body
                             '("-H" "Content-Type: application/json"
                               "--data-binary" "@-")
                             '())
                         (list url)))
                (pids (call-with-values
                          (lambda () (pipeline (list arguments)))
                        list)))
           (match pids
             ((from to (pid))
              (when body (display body to))
              (close-port to)
              (let ((answer (get-string-all from)))
                (close-port from)
                (and (eqv? 0 (status:exit-val (cdr (waitpid pid)))) answer))))))

       (define* (retry thunk #:optional (times 90))
         (or (thunk)
             (and (> times 0)
                  (begin (sleep 2) (retry thunk (- times 1))))))

       ;; 24 caracteres hexadecimales: 96 bits y nada que escapar en JSON.
       (define (random-password)
         (string-concatenate
          (map (lambda (byte)
                 (string-pad (number->string byte 16) 2 #\0))
               (bytevector->u8-list
                (call-with-input-file "/dev/urandom"
                  (lambda (port) (get-bytevector-n port 12))
                  #:binary #t)))))

       ;; Se guarda antes de crear la cuenta: si algo se corta, no se pierde.  Si
       ;; quedó de un intento anterior, se reutiliza.
       (define (password-for directory name)
         (let ((file (string-append directory "/" name)))
           (unless (file-exists? file)
             (let ((new (string-append file ".new")))
               (call-with-output-file new
                 (lambda (port)
                   (display (random-password) port)
                   (newline port) (force-output port) (fsync port)))
               (rename-file new file)))
           (string-trim-both (call-with-input-file file get-string-all))))

       (define (report name result)
         (format #t "~a: ~a~%" name result)
         (force-output)
         result)

       (define (setup-jellyfin directory user)
         (define info
           ;; Al arrancar responde un rato sin ese dato: esperar a que lo dé.
           (retry (lambda ()
                    (let ((answer (request (string-append jellyfin
                                                          "/System/Info/Public")
                                           #f)))
                      (and answer
                           (string-match "\"StartupWizardCompleted\":(true|false)"
                                         answer)
                           answer)))))
         (cond
          ((not info) (report "jellyfin" "no responde") #f)
          ((not (string-contains info "\"StartupWizardCompleted\":false"))
           (report "jellyfin" "ya estaba configurado"))
          (else
           (let ((password (password-for directory "jellyfin")))
             (define (step path body)
               (retry (lambda () (request (string-append jellyfin path) body)) 15))
             (if (and (step "/Startup/User" #f) ;prepara el usuario inicial
                      (step "/Startup/Configuration"
                            "{\"UICulture\":\"es\",\"MetadataCountryCode\":\"CL\",\
\"PreferredMetadataLanguage\":\"es\"}")
                      (step "/Startup/User"
                            (string-append "{\"Name\":\"" user "\",\"Password\":\""
                                           password "\"}"))
                      (step "/Startup/Complete" ""))
                 (report "jellyfin" "cuenta creada")
                 (begin (report "jellyfin" "no se pudo crear la cuenta") #f))))))

       (define (setup-flood directory user socket)
         (define (state)
           (request (string-append flood "/auth/verify") #f))
         ;; Con cuentas creadas y sin sesión responde 401, que curl da como fallo:
         ;; por eso se mira aparte si el servidor contesta.
         (define (new?)
           (let ((answer (state)))
             (and answer (string-contains answer "\"initialUser\":true"))))
         (cond
          ((not (retry (lambda ()
                         (request "http://127.0.0.1:3000/" #f))))
           (report "flood" "no responde") #f)
          ((not (new?)) (report "flood" "ya estaba configurado"))
          (else
           (let ((password (password-for directory "flood")))
             (request (string-append flood "/auth/register?cookie=false")
                      (string-append
                       "{\"username\":\"" user "\",\"password\":\"" password
                       "\",\"level\":10,\"client\":{\"client\":\"rTorrent\","
                       "\"type\":\"socket\",\"version\":1,\"socket\":\"" socket
                       "\"}}"))
             (if (new?)
                 (begin (report "flood" "no se pudo crear la cuenta") #f)
                 (report "flood" "cuenta creada"))))))

       (umask #o077)
       (match (command-line)
         ((_ directory user socket)
          (let* ((a (setup-flood directory user socket))
                 (b (setup-jellyfin directory user)))
            (exit (and a b #t))))))))

(define accounts-services
  (list
   (simple-service 'first-accounts-user account-service-type
                   (list (user-group (name "first-accounts") (system? #t))
                         (user-account
                          (name "first-accounts")
                          (group "first-accounts")
                          (system? #t)
                          (comment "Cuentas iniciales de Flood y Jellyfin")
                          (home-directory "/var/empty")
                          (create-home-directory? #f)
                          (shell (file-append shadow "/sbin/nologin")))))
   (simple-service 'first-accounts-directory activation-service-type
                   (with-imported-modules '((guix build utils))
                     #~(begin
                         (use-modules (guix build utils))
                         (let ((user (getpwnam "first-accounts")))
                           (mkdir-p #$%accounts-state)
                           (chown #$%accounts-state
                                  (passwd:uid user) (passwd:gid user))
                           (chmod #$%accounts-state #o700)))))
   (simple-service
    'first-accounts shepherd-root-service-type
    (list
     (shepherd-service
      (documentation "Crear las cuentas de Flood y Jellyfin si no existen.")
      (provision '(first-accounts))
      (requirement '(user-processes flood jellyfin))
      (respawn? #f)
      (start #~(make-forkexec-constructor
                (list #$wait-for-network #$first-accounts #$%accounts-state
                      #$%accounts-user #$%rtorrent-socket)
                #:user "first-accounts" #:group "first-accounts"
                #:directory "/"
                #:environment-variables '("LANG=C.UTF-8")))
      (stop #~(make-kill-destructor)))))))
