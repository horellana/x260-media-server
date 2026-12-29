;; Runner de GitHub Actions: el binario oficial, porque Guix no lo tiene.  Se carga
;; desde x260-github-deploy.scm.
;;
;; GitHub deja de darle trabajo a un runner 30 días después de que salga una versión
;; más nueva.  Para actualizar, cambia versión y SHA-256 (el que publica GitHub en
;; https://github.com/actions/runner/releases).
(use-modules (guix packages)
             (guix download)
             (guix gexp)
             (guix base16)
             (guix build-system copy)
             ((guix licenses) #:prefix license:)
             ((gnu packages base) #:select (glibc))
             ((gnu packages compression) #:select (zlib))
             ((gnu packages elf) #:select (patchelf))
             ((gnu packages gcc) #:select (gcc-14))
             ((gnu packages tls) #:select (openssl)))

(define github-runner
  (package
    (name "github-runner")
    (version "2.339.1")
    (source (origin
              (method url-fetch)
              (uri (string-append
                    "https://github.com/actions/runner/releases/download/v" version
                    "/actions-runner-linux-x64-" version ".tar.gz"))
              (sha256 (base16-string->bytevector
                       "54f810059f43463d2caf9d57fec2fc04fab8f57fd207c6d77be57ff7f07ba11f"))))
    (build-system copy-build-system)
    (arguments
     (list
      ;; Sin externals/: es Node (337 MB), que solo hace falta para usar acciones de
      ;; JavaScript.  El workflow de deploy no usa ninguna.
      #:install-plan ''(("bin" "share/github-runner/bin"))
      #:strip-binaries? #f              ;los estropearía: llevan datos detrás del ELF
      #:validate-runpath? #f
      #:phases
      #~(modify-phases %standard-phases
          ;; El archivo no tiene una carpeta que lo envuelva todo.
          (replace 'unpack
            (lambda* (#:key source #:allow-other-keys)
              (invoke "tar" "xf" source)))
          (add-after 'install 'patch-elf
            (lambda* (#:key inputs #:allow-other-keys)
              (let ((bin (string-append #$output "/share/github-runner/bin"))
                    (loader (search-input-file inputs "/lib/ld-linux-x86-64.so.2"))
                    (rpath (string-join
                            (cons "$ORIGIN"
                                  (map (lambda (file)
                                         (dirname (search-input-file inputs file)))
                                       '("/lib/libc.so.6" "/lib/libstdc++.so.6"
                                         "/lib/libz.so.1" "/lib/libssl.so")))
                            ":")))
                ;; Trazas con LTTng, que no está.
                (delete-file (string-append bin "/libcoreclrtraceptprovider.so"))
                (for-each (lambda (file)
                            (invoke "patchelf" "--set-rpath" rpath file))
                          (find-files bin "\\.so$"))
                (for-each (lambda (name)
                            (let ((file (string-append bin "/" name)))
                              (chmod file #o755)
                              (invoke "patchelf" "--set-interpreter" loader
                                      "--set-rpath" rpath file)))
                          '("Runner.Listener" "Runner.Worker"))))))))
    (native-inputs (list patchelf))
    (inputs (list glibc `(,gcc-14 "lib") zlib openssl))
    (supported-systems '("x86_64-linux"))
    (home-page "https://github.com/actions/runner")
    (synopsis "Runner de GitHub Actions")
    (description synopsis)
    (license license:expat)))
