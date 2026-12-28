;; Espera de red para los servicios en contenedor.  Se carga desde x260.scm.
(use-modules (gnu)
             (guix gexp))
(use-package-modules base bash gnome)

;; Se antepone a la orden de un servicio.
(define wait-for-network
  (program-file
   "wait-for-network"
   #~(apply execl #$(file-append bash-minimal "/bin/bash") "bash"
            #$(mixed-text-file
               "wait-for-network.sh"
               ;; Solo para la espera; no se exporta al servicio.
               "OLD_PATH=${PATH-}\nPATH=" coreutils "/bin:"
               network-manager "/bin\n"
               ". " (local-file "wait-for-network.sh") "\n")
            (cdr (command-line)))))
