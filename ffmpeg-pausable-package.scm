;; El ffmpeg de Guix no se puede pausar, y Jellyfin lo necesita (ver el parche).  Solo lo usa
;; Jellyfin.  Sin sus pruebas, que el parche no toca.
(use-modules (guix gexp)
             (guix packages)
             (guix utils)
             (gnu packages video))

(package
  (inherit ffmpeg)
  (name "ffmpeg-pausable")
  ;; Sin la salida "debug": solo se publica "out", y al X260 le faltaría la otra.
  (outputs '("out"))
  (source (origin
            (inherit (package-source ffmpeg))
            (patches (append (origin-patches (package-source ffmpeg))
                             (list (local-file "ffmpeg-pause.patch"))))))
  (arguments
   (substitute-keyword-arguments (package-arguments ffmpeg)
     ((#:tests? _ #f) #f))))
