;; Jellyfin, a partir del binario oficial: está hecho en .NET y Guix no puede
;; compilarlo.  Trae su propio .NET; solo se le indican las bibliotecas de Guix.
;;
;; Para actualizarlo: cambiar la versión y el hash (`guix download URL`).
;; Sale una versión con arreglos de seguridad cada pocas semanas: a diferencia
;; del resto del sistema, `guix pull` no la actualiza.
(define-module (jellyfin-package)
  #:use-module (gnu packages)
  #:use-module (gnu packages base)
  #:use-module (gnu packages compression)
  #:use-module (gnu packages elf)
  #:use-module (gnu packages fontutils)
  #:use-module (gnu packages gcc)
  #:use-module (gnu packages icu4c)
  #:use-module (gnu packages tls)
  #:use-module (guix build-system copy)
  #:use-module (guix download)
  #:use-module (guix gexp)
  #:use-module ((guix licenses) #:prefix license:)
  #:use-module (guix packages))

(define-public jellyfin
  (package
    (name "jellyfin")
    (version "12.4")
    (source (origin
              (method url-fetch)
              (uri (string-append
                    "https://repo.jellyfin.org/files/server/linux/stable/v"
                    version "/amd64/jellyfin_" version "-amd64.tar.xz"))
              (sha256
               (base32
                "0prph3d15ajrhb4v7smm6kd33yrpp338b005sg8ii439lpyip0r9"))))
    (build-system copy-build-system)
    (arguments
     (list
      #:install-plan #~'(("." "lib/jellyfin"))
      #:strip-binaries? #f              ;strip estropea los binarios de .NET
      #:phases
      #~(modify-phases %standard-phases
          (add-after 'install 'patch-elf
            (lambda* (#:key inputs #:allow-other-keys)
              (let* ((lib (string-append #$output "/lib/jellyfin"))
                     (rpath (string-join
                             (cons "$ORIGIN"
                                   (map (lambda (file)
                                          (dirname (search-input-file inputs file)))
                                        '("lib/libc.so.6" "lib/libstdc++.so.6"
                                          "lib/libicuuc.so" "lib/libssl.so"
                                          "lib/libfontconfig.so" "lib/libz.so")))
                             ":")))
                (with-directory-excursion lib
                  ;; Trazas de LTTng: opcional y con una biblioteca antigua.
                  (delete-file "libcoreclrtraceptprovider.so")
                  (for-each
                   (lambda (file)
                     (make-file-writable file)
                     (invoke "patchelf" "--set-rpath" rpath file))
                   (append '("jellyfin" "createdump") (find-files "." "\\.so$")))
                  (for-each
                   (lambda (file)
                     (invoke "patchelf" "--set-interpreter"
                             (search-input-file inputs "lib/ld-linux-x86-64.so.2")
                             file)
                     (chmod file #o555))
                   '("jellyfin" "createdump")))
                (mkdir-p (string-append #$output "/bin"))
                (symlink (string-append lib "/jellyfin")
                         (string-append #$output "/bin/jellyfin"))))))))
    (native-inputs (list patchelf))
    (inputs (list fontconfig `(,gcc "lib") glibc icu4c openssl zlib))
    (supported-systems '("x86_64-linux"))
    (home-page "https://jellyfin.org")
    (synopsis "Servidor multimedia")
    (description "Jellyfin organiza películas, series y música, y las reproduce
en el navegador, la tele o el teléfono.")
    (license license:gpl2)))

jellyfin
