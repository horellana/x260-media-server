;; Servidor headless en un ThinkPad X260 (Intel), administrado por SSH.
;; Kernel propio (kernel/); firmware y microcódigo de nonguix.  Los discos
;; van por etiqueta (ver x260-storage.scm): arranca igual por USB o por SATA.
;;
;; Las contraseñas NO están aquí: viven en /etc/shadow del equipo y Guix las
;; conserva en cada reconfigure.  Se cambian con `passwd`.
(use-modules (gnu)
             (guix channels)
             (gnu services shepherd)
             (nongnu packages linux)
             (nongnu system linux-initrd))

;; Kernel propio: define linux-x260.
(add-to-load-path (string-append (dirname (current-filename)) "/kernel/channel"))
(use-modules (x260 linux))

(use-package-modules linux version-control vim)
(use-service-modules avahi dbus desktop networking ssh linux mcron pm)

(load "x260-network.scm")              ;define wait-for-network
(load "x260-storage.scm")              ;define storage-services y los discos
(load "x260-torrent.scm")              ;define torrent-services
(load "x260-jellyfin.scm")             ;define jellyfin-services
(load "x260-router.scm")               ;define router-services
(load "x260-subtitles.scm")            ;define subtitles-services
(load "x260-accounts.scm")             ;define accounts-services
(load "x260-monitoring.scm")           ;define monitoring-services
(load "x260-web.scm")                  ;define web-services
(load "x260-github-deploy.scm")        ;define github-deploy-services

(define nonguix-key (local-file "nonguix-signing-key.pub"))
;; Firma del kernel que compila GitHub Actions (kernel/README.md).
(define kernel-key (local-file "kernel/keys/substitutes.pub"))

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
  (kernel linux-x260)
  (initrd microcode-initrd)
  (firmware (list linux-firmware))
  ;; Servidor sin pantalla: la consola se apaga tras 60 s sin uso.  La tapa no
  ;; suspende porque no hay elogind; si algún día se añade (p. ej. con un
  ;; escritorio), hay que ponerle (handle-lid-switch 'ignore) y las variantes
  ;; -docked y -external-power.
  ;; El kernel no trae Wi-Fi, Bluetooth ni cámara.  No bloquear rtsx_pci
  ;; (lector SD): sin su driver el procesador no entra en reposo profundo y el
  ;; equipo gasta unos 0,8 W más.  El audio también gasta menos con driver.
  (kernel-arguments
   (cons "consoleblank=60" %default-kernel-arguments))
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
                 '("wheel" "netdev" "audio" "video" "rtorrent")))
               %base-user-accounts))

  (packages (append (list git vim) %base-packages))

  (services
   (append
    storage-services
    torrent-services
    jellyfin-services
    router-services
    subtitles-services
    accounts-services
    monitoring-services
    web-services
    github-deploy-services
    (list
     ;; Red: DHCP automático por cable.  NetworkManager exige wpa-supplicant.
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
               ;; Con "power" la CPU no pasa de 1,2-1,4 GHz y Jellyfin no convierte a tiempo
               ;; el HEVC de 10 bits (23 fps; con "balance_performance", 38).  Se prefiere
               ;; gastar menos y evitar esas conversiones: ver jellyfin-copies.sh.
               (cpu-energy-perf-policy-on-ac "power")
               (cpu-energy-perf-policy-on-bat "power")
               (energy-perf-policy-on-ac "powersave")
               (cpu-boost-on-ac? #f)    ;sin turbo: menos consumo y calor
               (cpu-boost-on-bat? #f)

               ;; ASPM lo controla la BIOS, que ya activa L1 en cada enlace.
               (pcie-aspm-on-ac "default")
               (pcie-aspm-on-bat "default")
               ;; Sin ahorro en el enlace SATA: con med_power_with_dipm el equipo gasta
               ;; 1,3 W menos, pero el 2026-12-29, al probarlo, el SSD (Kingston A400)
               ;; dejó de responder y el kernel tuvo que reiniciar el enlace.  Sus
               ;; pausas de 13-37 s al leer datos antiguos ocurren también sin ahorro.
               (sata-linkpwr-on-ac "max_performance")
               (sata-linkpwr-on-bat "max_performance")
               ;; host0 está vacío y rechaza el ajuste; si no se excluye, TLP
               ;; tampoco lo aplica al SSD (host1).
               (sata-linkpwr-blacklist "host0")
               (runtime-pm-on-ac "auto")
               ;; El cable es la única vía de administración: no suspenderlo.
               (runtime-pm-driver-blacklist '("e1000e"))
               (sound-power-save-on-ac 1)
               (max-lost-work-secs-on-ac 60)))

     ;; Webcam y Bluetooth: el kernel no trae sus controladores, pero el hardware
     ;; seguiría encendido.  Bluetooth se desconecta del USB; la webcam se suspende.
     (udev-rules-service 'webcam-bluetooth-off
                         (udev-rule "90-webcam-bluetooth-off.rules" "\
ACTION==\"add\", SUBSYSTEM==\"rfkill\", ATTR{name}==\"tpacpi_bluetooth_sw\", ATTR{soft}=\"1\"
ACTION==\"add\", SUBSYSTEM==\"usb\", ATTR{idVendor}==\"04ca\", ATTR{idProduct}==\"7058\", ATTR{power/control}=\"auto\"
"))

     ;; consoleblank apaga la pantalla, pero el kernel la vuelve a encender cada
     ;; vez que un programa suelta la gráfica (Jellyfin, al convertir vídeo): 1 W
     ;; con la tapa cerrada.  Con la tapa abierta no se toca, por si hace falta
     ;; la consola.
     (simple-service 'screen-off-lid-closed mcron-service-type
                     (list #~(job '(next-minute (range 0 60 5))
                                  #$(program-file "screen-off-lid-closed"
                                     #~(begin
                                         (use-modules (ice-9 rdelim))
                                         (define (line file)
                                           (call-with-input-file file read-line))
                                         (when (and (string-suffix?
                                                     "closed"
                                                     (line "/proc/acpi/button/lid/LID/state"))
                                                    (not (string=?
                                                          "0"
                                                          (line "/sys/class/backlight/intel_backlight/actual_brightness"))))
                                           (call-with-output-file "/sys/class/graphics/fb0/blank"
                                             (lambda (port) (display "4" port)))))))))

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
          ;; El sitio del kernel va al final: solo da lo que no tienen los demás.
          (append (list "https://substitutes.nonguix.org")
                  %default-substitute-urls
                  (list "https://horellana.github.io/x260-media-server")))
         (authorized-keys
          (cons* nonguix-key kernel-key %default-authorized-guix-keys)))))))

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
