;; Kernel propio del X260: el de kernel.org, sin parches, solo con lo que este equipo
;; usa.
;;
;; La configuración está en aux-files/x260.defconfig y no se edita a mano: la genera
;; kernel/scripts/configure.sh.  La versión y el hash los cambia
;; kernel/scripts/update-linux.sh, que comprueba la firma.  La compilación falla
;; pronto si falta alguna opción de aux-files/required-options.txt.
(define-module (x260 linux)
  #:use-module (guix base32)
  #:use-module (guix download)
  #:use-module (guix gexp)
  #:use-module (guix packages)
  #:use-module (guix utils)
  #:use-module (gnu packages linux)
  #:use-module (gnu packages llvm)
  #:use-module (srfi srfi-1)
  #:export (linux-x260))

(define %linux-version "7.3.11")
(define %linux-hash "0pn6rzv3zjjn0fy9n7lw9n3z7mrsddk5qkhk7ql73fgk80nv44w1")

(define %linux-source
  (origin
    (method url-fetch)
    (uri (string-append "https://cdn.kernel.org/pub/linux/kernel/v"
                        (version-major %linux-version) ".x/linux-"
                        %linux-version ".tar.xz"))
    (sha256 (base32 %linux-hash))))

(define %check-required-options (local-file "aux-files/check-required-options.sh"))
(define %required-options (local-file "aux-files/required-options.txt"))

;; linux-libre sin su archivo de configuración: no se usa, pero formaría parte de la
;; receta y obligaría a recompilar cada vez que Guix lo cambia.
(define %base-kernel
  ((@@ (gnu packages linux) make-linux-libre*)
   linux-libre-version linux-libre-gnu-revision linux-libre-source
   '("x86_64-linux")))

(define linux-x260
  (let ((base (customize-linux
               #:name "linux-x260"
               #:linux %base-kernel
               #:source %linux-source
               #:defconfig (local-file "aux-files/x260.defconfig")
               #:extra-version "x260")))
    (package
      (inherit base)
      (version %linux-version)
      ;; Módulos que Guix pone en el initrd.  Los discos SATA y USB van dentro del
      ;; kernel; aquí quedan el teclado USB y lo que necesita `guix system vm'.
      (properties
       (cons '(base-initrd-modules
               . (("x86_64-linux"
                   ;; Los discos van dentro del kernel y Guix los omite del initrd,
                   ;; pero sin nombrarlos `reconfigure' cree que faltan y se niega.
                   . ("ahci" "usb-storage" "uas"
                      "usbhid" "hid-generic"
                      "virtio_pci" "virtio_blk" "virtio_net" "virtio_console"
                      "9pnet_virtio" "9p" "cirrus-qemu"))))
             (alist-delete 'base-initrd-modules (package-properties base))))
      (native-inputs
       (modify-inputs (package-native-inputs base)
         ;; El envoltorio de lld añade -rpath a las herramientas del propio kernel.
         (append clang-23 (make-lld-wrapper lld-23) llvm-23)))
      (arguments
       (substitute-keyword-arguments (package-arguments base)
         ((#:phases phases)
          #~(modify-phases #$phases
              (add-before 'configure 'use-clang-toolchain
                (lambda _
                  (setenv "LLVM" "1")
                  ;; El Makefile pasa -mtune=generic y -march solo no lo sustituye.
                  ;; Nunca "native": compila otro equipo, no el X260.
                  (setenv "KCFLAGS" "-march=skylake -mtune=skylake")
                  ;; glibc carga libgcc_s al terminar un hilo y clang, a diferencia
                  ;; del GCC de Guix, no la enlaza en las herramientas del kernel.
                  (setenv "HOSTLDLIBS"
                          "-Wl,--no-as-needed -lgcc_s -Wl,--as-needed")))
              (add-after 'configure 'check-required-options
                (lambda _
                  (invoke "bash" #$%check-required-options
                          #$%required-options ".config"))))))))))
