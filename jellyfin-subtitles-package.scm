;; jellyfin-subtitles, compilado desde subtitles/.  Se carga desde x260-subtitles.scm.
;;
;; Los crates salen de subtitles/Cargo.lock, que ya da el SHA-256 de cada uno: no hay una
;; segunda lista que mantener.  Para añadir o actualizar uno basta con cambiar Cargo.lock:
;;
;;   cd subtitles && guix shell rust rust:cargo -- cargo add NOMBRE     (o cargo update)
;;
;; Solo valen crates de crates.io: uno de git no se recoge y la compilación falla.
(use-modules (gnu)
             (guix base16)
             (guix build-system cargo)
             (guix download)
             (guix gexp)
             ((guix licenses) #:prefix license:)
             (guix packages)
             (guix utils)
             (ice-9 regex)
             (ice-9 textual-ports))
(use-package-modules pkg-config tls)

(define %subtitles-source (string-append (current-source-directory) "/subtitles"))

(define (locked-crates lock)
  ;; El paquete propio no tiene "checksum" y no aparece.
  (map (lambda (found)
         (let ((name (match:substring found 1))
               (version (match:substring found 2)))
           (origin
             (method url-fetch)
             (uri (crate-uri name version))
             ;; El prefijo "rust-" es lo que cargo-build-system reconoce como crate.
             (file-name (string-append "rust-" name "-" version ".tar.gz"))
             (sha256 (base16-string->bytevector (match:substring found 3))))))
       (list-matches
        (string-append "name = \"([^\"]+)\"\nversion = \"([^\"]+)\"\n"
                       "source = \"registry[^\"]*\"\nchecksum = \"([0-9a-f]{64})\"")
        (call-with-input-file lock get-string-all))))

(define jellyfin-subtitles
  (package
    (name "jellyfin-subtitles")
    (version "0.1.0")
    (source (local-file "subtitles" "jellyfin-subtitles-source"
                        #:recursive? #t
                        ;; Sin target/ ni nada que no haga falta para compilar.
                        #:select?
                        (lambda (file stat)
                          (let ((name (substring file
                                                 (+ 1 (string-length %subtitles-source)))))
                            (or (member name '("Cargo.toml" "Cargo.lock" "src"))
                                (string-prefix? "src/" name))))))
    (build-system cargo-build-system)
    (arguments
     (list #:install-source? #f
           #:tests? #f))                ;son de caja negra y van aparte, en CI
    (native-inputs (list pkg-config))
    (inputs (cons openssl (locked-crates
                           (string-append %subtitles-source "/Cargo.lock"))))
    (home-page "https://github.com/horellana/x260-media-server")
    (synopsis "Subtítulos en español sincronizados para Jellyfin")
    (description "Busca en el addon OpenSubtitles de Stremio y, si hay cuenta, en
OpenSubtitles.com los subtítulos en español que faltan en Jellyfin, los sincroniza con el
audio y los sube.")
    (license license:expat)))

;; Solo para las pruebas: lee variables de entorno que cambian servidores, reloj y
;; alineador.  No instalarlo.
(define jellyfin-subtitles/test-hooks
  (package
    (inherit jellyfin-subtitles)
    (name "jellyfin-subtitles-test-hooks")
    (arguments
     (append (list #:features '(list "test-hooks"))
             (package-arguments jellyfin-subtitles)))))

jellyfin-subtitles
