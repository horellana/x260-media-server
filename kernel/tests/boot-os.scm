;; Sistema mínimo para arrancar el kernel del X260 en una VM: el firewall real y
;; boot-checks.sh, que se ejecuta al arrancar y escribe el resultado en la consola
;; serie.  Lo usa kernel/scripts/boot-test.sh.  No necesita nonguix, a diferencia de
;; x260.scm.
(use-modules (gnu)
             (gnu services linux)
             (gnu services networking)
             (gnu services shepherd)
             (guix gexp))
(use-package-modules disk file-systems linux)

(add-to-load-path (string-append (dirname (current-filename)) "/../channel"))
(use-modules (x260 linux))

(operating-system
  (kernel linux-x260)
  (kernel-arguments '("console=tty0" "console=ttyS0" "panic=10"))
  (host-name "x260-test")
  (timezone "UTC")
  (bootloader (bootloader-configuration
               (bootloader grub-bootloader)
               (targets '("/dev/vda"))))
  (file-systems (cons (file-system
                        (mount-point "/")
                        (device "/dev/vda1")
                        (type "ext4"))
                      %base-file-systems))
  ;; El ruleset usa los usuarios rtorrent y github-runner.
  (groups (cons* (user-group (name "rtorrent") (system? #t))
                 (user-group (name "github-runner") (system? #t))
                 %base-groups))
  (users (cons* (user-account (name "rtorrent") (group "rtorrent") (system? #t))
                (user-account (name "github-runner") (group "github-runner")
                              (system? #t))
                %base-user-accounts))
  (packages (cons* nftables mergerfs dosfstools %base-packages))
  (services
   (append
    (list (service dhcpcd-service-type)
          (service nftables-service-type
                   (nftables-configuration
                    (ruleset (local-file "../../x260-nftables.ruleset"))))
          (service zram-device-service-type
                   (zram-device-configuration
                    (size "128M")
                    (compression-algorithm 'zstd)))
          (simple-service
           'boot-checks shepherd-root-service-type
           (list (shepherd-service
                  (provision '(boot-checks))
                  (requirement '(user-processes nftables networking))
                  (one-shot? #t)
                  (start #~(make-forkexec-constructor
                            (list "/run/current-system/profile/bin/bash"
                                  #$(local-file "boot-checks.sh"))
                            #:environment-variables
                            '("PATH=/run/current-system/profile/bin:/run/current-system/profile/sbin")))))))
    %base-services)))
