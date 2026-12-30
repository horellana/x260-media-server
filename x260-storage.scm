;; Discos del X260.  Se carga desde x260.scm.
;;
;; SSD interno:  X260-BOOT (EFI), x260-swap, x260-system (/), x260-state
;; (/var/lib, datos de los servicios) y x260-data1.
;; SSD de 960 GB por USB: x260-data2.  Disco duro viejo de 500 GB por USB:
;; x260-data3.  Son opcionales: el sistema arranca sin ellos.
;; Las particiones x260-dataN se ven juntas en /srv/pool mediante mergerfs.  No
;; es redundancia: si muere un disco se pierde lo que tuviera.
(use-modules (gnu)
             (gnu services linux)
             (gnu services shepherd)
             (guix gexp))
(use-package-modules attr base bash file-systems linux)

(define mergerfs (load "mergerfs-package.scm"))

(define %pool "/srv/pool")
(define %data1 "/mnt/data1")

;; Discos externos del pool, MONTAJE=ETIQUETA.  No van en `file-systems': si
;; faltara uno, el arranque se quedaría esperándolo.
(define %external-disks '("/mnt/data2=x260-data2" "/mnt/data3=x260-data3"))

(define umount (file-append util-linux "/bin/umount"))

(define pool-disks
  (program-file
   "pool-disks"
   #~(begin
       (setenv "PATH" (string-join
                       (map (lambda (dir) (string-append dir "/bin"))
                            (list #$attr #$coreutils #$grep #$util-linux
                                  #$e2fsprogs))
                       ":"))
       (apply execl #$(file-append bash-minimal "/bin/sh") "sh"
              #$(local-file "pool-disks.sh")
              (append (cdr (command-line))
                      (cons #$%pool '#$%external-disks))))))

(define (ext4 label mount-point)
  (file-system
    (mount-point mount-point)
    (device (file-system-label label))
    (type "ext4")
    (flags '(no-atime))
    ;; La activación crea directorios ahí antes de que Shepherd monte discos.
    (needed-for-boot? #t)))

(define %storage-file-systems
  (list (ext4 "x260-system" "/")
        (ext4 "x260-state" "/var/lib")
        (ext4 "x260-data1" %data1)
        (file-system
          (mount-point "/boot/efi")
          (device (file-system-label "X260-BOOT"))
          (type "vfat"))))

;; Reserva: solo se usa cuando se llena el zram, que tiene más prioridad.
(define %storage-swap
  (list (swap-space (target (file-system-label "x260-swap"))
                    (priority 10)
                    (discard? #t))))

(define pool-shepherd-service
  (shepherd-service
   (documentation "Une los discos de datos en una sola carpeta (mergerfs).")
   (provision '(pool))
   (requirement '(user-processes udev))
   (start #~(lambda _
              ;; Pasa a segundo plano cuando el montaje ya está disponible.
              ;; cache.files: lo exigen passthrough.io y el mmap de rtorrent.
              ;; passthrough.io=ro: al leer (compartir, ver vídeo), el kernel va al disco
              ;; sin pasar por mergerfs.  No usar rw: anula moveonenospc, y con un disco
              ;; lleno las descargas fallan (probado en una VM el 2026-12-29).
              (and
               (zero? (system* #$(file-append mergerfs "/bin/mergerfs")
                              "-o" (string-append
                                    "allow_other,cache.files=auto-full,"
                                    "passthrough.io=ro,"
                                    "dropcacheonclose=true,category.create=mfs,"
                                    "moveonenospc=true,minfreespace=10G,"
                                    "fsname=pool")
                              #$%data1 #$%pool))
               ;; Antes que rtorrent, o daría por perdidos los archivos que
               ;; están en los discos externos.
               (zero? (system* #$pool-disks "once")))))
   (stop #~(lambda _
             (for-each
              (lambda (dir)
                ;; -l solo si algo lo tiene ocupado, para no colgar el apagado.
                (or (zero? (system* #$umount dir))
                    (system* #$umount "-l" dir)))
              (cons #$%pool
                    (map (lambda (disk) (car (string-split disk #\=)))
                         '#$%external-disks)))
             #f))))

(define pool-disks-shepherd-service
  (shepherd-service
   (documentation "Añade y retira del pool los discos externos.")
   (provision '(pool-disks))
   (requirement '(pool))
   (start #~(make-forkexec-constructor (list #$pool-disks "watch")
                                       #:log-file "/var/log/pool-disks.log"))
   (stop #~(make-kill-destructor))))

(define storage-services
  (list (service zram-device-service-type
                 (zram-device-configuration
                  (size "4G")
                  (compression-algorithm 'zstd)
                  (priority 100)))
        (simple-service 'pool-directory activation-service-type
                        (with-imported-modules '((guix build utils))
                          #~(begin
                              (use-modules (guix build utils))
                              (mkdir-p #$%pool)
                              ;; Contenido propio: lo escribe hector.
                              (let ((user (getpwnam "hector")))
                                (for-each
                                 (lambda (name)
                                   (let ((dir (string-append #$%data1 name)))
                                     (mkdir-p dir)
                                     (chown dir (passwd:uid user)
                                            (passwd:gid user))
                                     (chmod dir #o755)))
                                 '("/media" "/media/peliculas" "/media/series"
                                   "/media/musica" "/steam"))))))
        (simple-service 'pool shepherd-root-service-type
                        (list pool-shepherd-service pool-disks-shepherd-service))))
