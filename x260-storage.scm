;; Discos del X260.  Se carga desde x260.scm.
;;
;; SSD interno:  X260-BOOT (EFI), x260-swap, x260-system (/), x260-state
;; (/var/lib, datos de los servicios) y x260-data1.
;; Las particiones x260-dataN se ven juntas en /srv/pool mediante mergerfs.  No
;; es redundancia: si muere un disco se pierde lo que tuviera.
(use-modules (gnu)
             (gnu services linux)
             (gnu services shepherd)
             (guix gexp))
(use-package-modules file-systems linux)

(define %pool "/srv/pool")
(define %data1 "/mnt/data1")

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
              ;; cache.files: rtorrent usa mmap, que no funciona sin caché.
              (zero? (system* #$(file-append mergerfs "/bin/mergerfs")
                              "-o" (string-append
                                    "allow_other,use_ino,cache.files=auto-full,"
                                    "dropcacheonclose=true,category.create=mfs,"
                                    "moveonenospc=true,minfreespace=10G,"
                                    "fsname=pool")
                              #$%data1 #$%pool))))
   (stop #~(lambda _
             (not (zero? (system* #$(file-append util-linux "/bin/umount")
                                  #$%pool)))))))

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
                        (list pool-shepherd-service))))
