;; Paquetes de mentira: se compilan en un segundo.  FAKE_VERSION cambia la versión del primero.
(use-modules (guix packages) (guix gexp) (guix build-system trivial)
             ((guix licenses) #:prefix license:))

(define* (fake name version #:optional (outputs '("out")))
  (package (name name) (version version) (source #f) (outputs outputs)
    (build-system trivial-build-system)
    (arguments (list #:builder #~(call-with-output-file #$output
                                (lambda (port) (display #$(string-append name version) port)))))
    (synopsis "") (description "") (home-page "") (license license:gpl3+)))

(list (fake "fake-one" (or (getenv "FAKE_VERSION") "1.0"))
      (fake "fake-two" "2.0" (if (getenv "FAKE_DEBUG") '("out" "debug") '("out"))))
