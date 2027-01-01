;; guix repl -- paths.scm LISTA: la ruta de cada paquete de LISTA (published-packages.scm), una
;; por línea y en su orden.  Solo la calcula, no compila.  Sin injertos: es lo que se compila
;; y publica; el X260 los aplica después, en segundos.
;; Solo admite paquetes con una salida: si alguna no se publicara, Guix compilaría el paquete
;; entero en el X260 para obtenerla.
(use-modules (guix derivations)
             (guix packages)
             (guix store)
             (ice-9 match))

(match (cdr (command-line))
  ((file)
   (let ((packages (load (canonicalize-path file))))
     (with-store store
       (for-each (lambda (package)
                   (unless (equal? (package-outputs package) '("out"))
                     (format (current-error-port) "~a tiene varias salidas: ~a~%"
                             (package-name package) (package-outputs package))
                     (exit 1))
                   (display (derivation->output-path
                             (package-derivation store package #:graft? #f)))
                   (newline))
                 packages)))))
