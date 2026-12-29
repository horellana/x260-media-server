;; Servidor headless en un ThinkPad X260 (Intel), administrado por SSH.
;; Usa Linux y firmware de nonguix.  Los discos van por etiqueta
;; (ver x260-storage.scm): arranca igual por USB o por SATA.
;;
;; Las contraseñas NO están aquí: viven en /etc/shadow del equipo y Guix las
;; conserva en cada reconfigure.  Se cambian con `passwd`.
(use-modules (gnu)
             (guix channels)
             (gnu services shepherd)
             (nongnu packages linux)
             (nongnu system linux-initrd))

(use-package-modules linux version-control vim)
(use-service-modules avahi dbus desktop networking ssh linux mcron pm)

(load "x260-network.scm")              ;define wait-for-network
(load "x260-storage.scm")              ;define storage-services y los discos
(load "x260-torrent.scm")              ;define torrent-services
(load "x260-jellyfin.scm")             ;define jellyfin-services
(load "x260-router.scm")               ;define router-services
(load "x260-accounts.scm")             ;define accounts-services
(load "x260-monitoring.scm")           ;define monitoring-services
(load "x260-web.scm")                  ;define web-services

(define nonguix-key (local-file "nonguix-signing-key.pub"))

(define %x260-channels
  (cons (channel
         (name 'nonguix)
         (url "https://gitlab.com/nonguix/nonguix")
         (branch "master")
         (introduction
          (make-channel-introduction
           "897c1a470da759236cc11798f4e0a5f7d4d59fbc"
           (openpgp-fingerprint
            "2A39 3FFF 68F4 EF7A 3D29  12AF 6F51 20A0 22FB B2D5"))))
        %default-channels))

;; sshd como demonio normal.  Por defecto Shepherd acepta cada conexión y lanza
;; un sshd; si llega una durante el apagado, vuelve a iniciar NetworkManager y
;; el reinicio se cuelga (pasó el 2026-12-27).
(define sshd-daemon-service-type
  (let ((sshd-config (@@ (gnu services ssh) openssh-config-file)))
    (define (daemonize config)
      (lambda (service)
        (shepherd-service
         (inherit service)
         (start #~(make-forkexec-constructor
                   (list #$(file-append (openssh-configuration-openssh config)
                                        "/sbin/sshd")
                         "-D" "-f" #$(sshd-config config))
                   #:pid-file #$(openssh-configuration-pid-file config)))
         (stop #~(make-kill-destructor)))))
    (service-type
     (inherit openssh-service-type)
     (extensions
      (map (lambda (extension)
             (if (eq? (service-extension-target extension)
                      shepherd-root-service-type)
                 (service-extension
                  shepherd-root-service-type
                  (lambda (config)
                    (map (daemonize config)
                         ((service-extension-compute extension) config))))
                 extension))
           (service-type-extensions openssh-service-type))))))

(operating-system
  (kernel linux)
  (initrd microcode-initrd)
  (firmware (list linux-firmware wireless-regdb))
  ;; Servidor sin pantalla: la consola se apaga tras 60 s sin uso.  La tapa no
  ;; suspende porque no hay elogind; si algún día se añade (p. ej. con un
  ;; escritorio), hay que ponerle (handle-lid-switch 'ignore) y las variantes
  ;; -docked y -external-power.
  ;; Se bloquean Wi-Fi, Bluetooth y cámara para ahorrar energía.  Para recuperar
  ;; el Wi-Fi, quitar "iwlwifi" de la lista y reiniciar.  No bloquear rtsx_pci
  ;; (lector SD): sin su driver el procesador no entra en reposo profundo y el
  ;; equipo gasta unos 0,8 W más.  El audio también gasta menos con driver.
  (kernel-arguments
   (cons* "consoleblank=60"
          "modprobe.blacklist=iwlwifi,btusb,uvcvideo"
          %default-kernel-arguments))
  (host-name "x260")
  (locale "en_US.utf8")
  (timezone "America/Santiago")
  (keyboard-layout (keyboard-layout "latam"))

  ;; root existe siempre; aquí solo se declara el usuario normal.
  (users (cons (user-account
                (name "hector")
                (comment "Hector Orellana")
                (group "users")
                ;; rtorrent: acceso a las descargas en /srv/pool/torrents.
                (supplementary-groups
                 '("wheel" "netdev" "audio" "video" "kvm" "rtorrent")))
               %base-user-accounts))

  (packages (append (list git vim) %base-packages))

  (services
   (append
    storage-services
    torrent-services
    jellyfin-services
    router-services
    accounts-services
    monitoring-services
    web-services
    (list
     ;; Red: DHCP automático por cable; Wi-Fi con `sudo nmtui`.
     (service network-manager-service-type)
     (service wpa-supplicant-service-type)
     (service dbus-root-service-type)
     (service polkit-service-type)
     (service avahi-service-type)
     (service ntp-service-type)

     (service sshd-daemon-service-type
              (openssh-configuration
               (port-number 22)
               (permit-root-login #f)
               (password-authentication? #f) ;solo clave pública
               (authorized-keys
                `(("hector" ,(local-file "hector-ssh.pub"))))))

     (service nftables-service-type
              (nftables-configuration
               (ruleset (local-file "x260-nftables.ruleset"))))

     ;; Consumo mínimo.  El equipo está siempre enchufado y los valores -on-ac
     ;; de TLP favorecen el rendimiento, así que se igualan a los de batería.
     (service tlp-service-type
              (tlp-configuration
               ;; Carga entre 75 % y 80 %, para no desgastar las baterías.
               (start-charge-thresh-bat0 75)
               (stop-charge-thresh-bat0 80)
               (start-charge-thresh-bat1 75)
               (stop-charge-thresh-bat1 80)

               (cpu-scaling-governor-on-ac '("powersave"))
               (cpu-scaling-governor-on-bat '("powersave"))
               (cpu-energy-perf-policy-on-ac "power")
               (cpu-energy-perf-policy-on-bat "power")
               (energy-perf-policy-on-ac "powersave")
               (cpu-boost-on-ac? #f)    ;sin turbo: menos consumo y calor
               (cpu-boost-on-bat? #f)

               ;; ASPM lo controla la BIOS, que ya activa L1 en cada enlace.
               (pcie-aspm-on-ac "default")
               (pcie-aspm-on-bat "default")
               ;; Sin ahorro en el enlace SATA, por prudencia: el SSD (Kingston A400)
               ;; se congelaba 13-17 s al leer datos antiguos y el 2026-12-28 llegó a
               ;; 37 s.  Quitar el ahorro no lo arregló: no era la causa.
               (sata-linkpwr-on-ac "max_performance")
               (sata-linkpwr-on-bat "max_performance")
               ;; host0 está vacío y rechaza el ajuste; si no se excluye, TLP
               ;; tampoco lo aplica al SSD (host1).
               (sata-linkpwr-blacklist "host0")
               (runtime-pm-on-ac "auto")
               ;; El cable es la única vía de administración: no suspenderlo.
               (runtime-pm-driver-blacklist '("e1000e"))
               (wifi-pwr-on-ac? #t)
               (sound-power-save-on-ac 1)
               (max-lost-work-secs-on-ac 60)))

     (simple-service 'periodic-fstrim mcron-service-type
                     (list #~(job "0 12 * * 0"
                                  (string-append
                                   #$(file-append util-linux "/sbin/fstrim")
                                   " -av")))))

    (modify-services %base-services
      (guix-service-type config =>
        (guix-configuration
         (inherit config)
         (channels %x260-channels)
         (substitute-urls
          (cons "https://substitutes.nonguix.org" %default-substitute-urls))
         (authorized-keys
          (cons nonguix-key %default-authorized-guix-keys)))))))

  ;; "removable" escribe EFI/BOOT/BOOTX64.EFI: arranca sin entrada en la NVRAM.
  (bootloader (bootloader-configuration
               (bootloader grub-efi-removable-bootloader)
               (targets '("/boot/efi"))
               (keyboard-layout keyboard-layout)))

  ;; hector usa sudo sin contraseña (decisión del usuario).  Va al final porque en
  ;; sudoers manda la última regla que coincide.
  (sudoers-file
   (plain-file "sudoers" "\
root ALL=(ALL) ALL
%wheel ALL=(ALL) ALL
hector ALL=(ALL) NOPASSWD: ALL
"))

  (swap-devices %storage-swap)
  (file-systems (append %storage-file-systems %base-file-systems)))
