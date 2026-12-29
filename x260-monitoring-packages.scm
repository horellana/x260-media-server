;; Grafana, VictoriaMetrics, Loki y Vector no están en Guix: se usan los
;; binarios oficiales.  Para actualizar, cambia versión y SHA-256 (hexadecimal,
;; el que publica cada proyecto junto al archivo).
(use-modules (guix packages)
             (guix download)
             (guix base16)
             (guix build-system copy)
             ((guix licenses) #:prefix license:))

(use-package-modules compression)

(define (monitoring-binary name version uri sha256-hex install-plan
                           home-page synopsis license)
  (package
    (name name)
    (version version)
    (source (origin
              (method url-fetch)
              (uri uri)
              (sha256 (base16-string->bytevector sha256-hex))))
    (build-system copy-build-system)
    ;; Son ejecutables estáticos de Go o Rust: no hay nada que ajustar.
    (arguments (list #:install-plan install-plan
                     #:strip-binaries? #f
                     #:validate-runpath? #f))
    (native-inputs (list unzip))
    (supported-systems '("x86_64-linux"))
    (home-page home-page)
    (synopsis synopsis)
    (description synopsis)
    (license license)))

(define grafana
  (let ((version "13.4.1"))
    (monitoring-binary
     "grafana" version
     (string-append "https://dl.grafana.com/oss/release/grafana-" version
                    ".linux-amd64.tar.gz")
     "b5b19a018c5cd20bb94b6fdbe248a1572a04a51b060e9cf4ee16275ccc8f32ba"
     ''(("." "share/grafana"))
     "https://grafana.com" "Paneles y alertas" license:agpl3)))

(define victoria-metrics
  (let ((version "1.159.0"))
    (monitoring-binary
     "victoria-metrics" version
     (string-append "https://github.com/VictoriaMetrics/VictoriaMetrics/releases"
                    "/download/v" version "/victoria-metrics-linux-amd64-v"
                    version ".tar.gz")
     "0c618112363f0e9e98969f344e3d8f478a523a8e040eb87c386d9d722806127f"
     ''(("victoria-metrics-prod" "bin/victoria-metrics"))
     "https://victoriametrics.com" "Base de datos de métricas"
     license:asl2.0)))

(define loki
  (let ((version "3.7.11"))
    (monitoring-binary
     "loki" version
     (string-append "https://github.com/grafana/loki/releases/download/v"
                    version "/loki-linux-amd64.zip")
     "85063c20203a7c1f24c2eaab3b057ae088a849118a1ee7828351785ce195af79"
     ''(("loki-linux-amd64" "bin/loki"))
     "https://grafana.com/oss/loki" "Base de datos de logs" license:agpl3)))

(define vector-agent
  (let ((version "0.64.0"))
    (monitoring-binary
     "vector" version
     (string-append "https://github.com/vectordotdev/vector/releases/download/v"
                    version "/vector-" version
                    "-x86_64-unknown-linux-musl.tar.gz")
     "1f686cb0a3765cf1603e6520805b8101760307a21d0fe5acc503777e8fda57a3"
     ''(("bin/vector" "bin/vector"))
     "https://vector.dev" "Recolector de logs" license:mpl2.0)))
