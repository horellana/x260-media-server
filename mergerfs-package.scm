;; mergerfs para el X260.  Se carga desde x260-storage.scm.
;;
;; Guix sigue en la 2.33.5, sin passthrough.io, que deja al kernel leer directamente
;; del disco.  Para actualizarlo: cambiar versión y hash
;; (`guix download URL`) y repetir la prueba del pool en una VM.
(use-modules (guix download)
             (guix gexp)
             (guix packages)
             ((gnu packages file-systems) #:prefix guix:)
             ((gnu packages bash) #:select (bash-minimal))
             ((gnu packages linux) #:select (util-linux)))

(package
  (inherit guix:mergerfs)
  (version "2.42.0")
  (source (origin
            (method url-fetch)
            (uri (string-append "https://github.com/trapexit/mergerfs/releases/"
                                "download/" version "/mergerfs-" version ".tar.gz"))
            (sha256
             (base32 "1gc0fxw57ww7cjpm3vj8zjfxqd6sndpnr92qw09yyj2dd7nnwval"))))
  (arguments
   (list
    #:tests? #f                         ;necesitan FUSE
    ;; Sin NDEBUG compila sin optimizar.
    #:make-flags #~(list "CC=gcc" "CXX=g++" "NDEBUG=1" "STRIP=true"
                         (string-append "PREFIX=" #$output)
                         (string-append "SBINDIR=" #$output "/sbin"))
    #:phases
    #~(modify-phases %standard-phases
        (delete 'configure)
        (add-after 'unpack 'set-file-names
          (lambda _
            (define (quoted file) (string-append "\"" file "\""))
            (substitute* "vendored/libfuse/Makefile"
              (("chown") "true"))       ;no se permite al compilar
            (substitute* "vendored/libfuse/lib/mount_util.h"
              (("\"/bin/mount\"")
               (quoted #$(file-append util-linux "/bin/mount")))
              (("\"/bin/umount\"")
               (quoted #$(file-append util-linux "/bin/umount"))))
            (substitute* "vendored/libfuse/util/mount.mergerfs.cpp"
              (("\"/bin/sh\"")
               (quoted #$(file-append bash-minimal "/bin/sh"))))))))))
