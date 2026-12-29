;; nginx delante de Jellyfin, Flood y Grafana, con HTTPS.  Se carga desde x260.scm.
;;
;; https://horellanaf.duckdns.org es la portada; cada servicio va en una ruta
;; (/flood).  El nombre es público pero apunta a la IP de la LAN; de él y del
;; certificado de Let's Encrypt se ocupa web-certificate.sh.
(use-modules (gnu)
             (gnu services shepherd)
             (gnu services web)
             (gnu system shadow)
             (guix gexp)
             (srfi srfi-1))
(use-package-modules admin base bash curl linux tls web)

(define %web-name "horellanaf.duckdns.org")
(define %web-state "/var/lib/web-certificate")

(define web-certificate
  (program-file
   "web-certificate"
   #~(begin
       (setenv "PATH" (string-join
                       '(#$(file-append coreutils "/bin")
                         #$(file-append diffutils "/bin")
                         #$(file-append grep "/bin")
                         #$(file-append sed "/bin")
                         #$(file-append iproute "/sbin")
                         #$(file-append curl "/bin")
                         #$(file-append openssl "/bin")
                         #$(file-append uacme "/bin")
                         #$(file-append shepherd-1.0 "/bin"))
                       ":"))
       (setenv "SSL_CERT_DIR" "/etc/ssl/certs")
       (setenv "SSL_CERT_FILE" "/etc/ssl/certs/ca-certificates.crt")
       ;; uacme vuelve a llamar a este mismo programa.
       (setenv "WEB_HOOK" (car (command-line)))
       (apply execl #$(file-append bash-minimal "/bin/sh") "sh"
              #$(local-file "web-certificate.sh") (cdr (command-line))))))

(define %web-root
  (file-union "web-root" `(("index.html" ,(local-file "web-index.html")))))

;; PATH -> http://127.0.0.1:PORT.  Con strip?, el servicio no ve PATH.
(define* (service-locations path port #:key strip?)
  (list
   (nginx-location-configuration
    (uri (string-append "= " path))
    (body (list (string-append "return 301 " path "/;"))))
   (nginx-location-configuration
    (uri (string-append path "/"))
    (body (append
           (list (string-append "proxy_pass http://127.0.0.1:"
                                (number->string port) (if strip? "/;" ";")))
           (if strip?
               ;; Jellyfin a veces responde con la dirección completa.
               (list (string-append "proxy_redirect ~^(https?://[^/]+)?/(.*)$ "
                                    path "/$2;"))
               '())
           '("proxy_http_version 1.1;"
             "proxy_set_header Host $host;"
             "proxy_set_header X-Real-IP $remote_addr;"
             "proxy_set_header X-Forwarded-For $remote_addr;"
             "proxy_set_header X-Forwarded-Proto $scheme;"
             "proxy_set_header X-Forwarded-Host $host;"
             ;; WebSocket: Jellyfin y Grafana.
             "proxy_set_header Upgrade $http_upgrade;"
             "proxy_set_header Connection $connection_upgrade;"
             ;; Vídeo y avisos en directo: pasar los datos según llegan.
             "proxy_buffering off;"
             "proxy_request_buffering off;"
             "proxy_read_timeout 1h;"
             "proxy_send_timeout 1h;"
             "client_max_body_size 100m;"))))))

(define %web-servers
  (list
   ;; Nombre desconocido: cortar.
   (nginx-server-configuration
    (listen '("80 default_server" "[::]:80 default_server"
              "443 ssl default_server" "[::]:443 ssl default_server"))
    (server-name '("_"))
    (root %web-root)
    (raw-content '("ssl_reject_handshake on;" "return 444;")))
   (nginx-server-configuration
    (listen '("80" "[::]:80"))
    (server-name (list %web-name))
    (root %web-root)
    (raw-content '("return 301 https://$host$request_uri;")))
   (nginx-server-configuration
    (listen '("443 ssl" "[::]:443 ssl"))
    (server-name (list %web-name))
    (root %web-root)
    (ssl-certificate (string-append %web-state "/web.crt"))
    (ssl-certificate-key (string-append %web-state "/web.key"))
    (locations
     (append
      ;; Jellyfin no sabe que está en /jellyfin: así el 8096 sigue igual para
      ;; las teles y aplicaciones que entran directamente.
      (service-locations "/jellyfin" 8096 #:strip? #t)
      (service-locations "/flood" 3000)
      (service-locations "/grafana" 3001))))))

(define web-services
  (list
   ;; nginx no arranca sin certificado: uno provisional hasta tener el bueno.
   (simple-service 'web-certificate-init activation-service-type
                   #~(system* #$web-certificate "init" #$%web-name))
   (service nginx-service-type
            (nginx-configuration
             (server-blocks %web-servers)
             ;; Vector lo lleva a Loki.  Sin los parámetros de la dirección: Jellyfin
             ;; pone ahí la clave de sesión.  Guix no añade las comillas simples.
             (log-formats
              (list (nginx-log-format-configuration
                     (name 'x260)
                     (escape 'json)
                     (format (string-append
                              "'{\"time\":$msec,"
                              ;; Loki descarta las líneas repetidas: esto las distingue.
                              "\"id\":\"$connection-$connection_requests\","
                              "\"client\":\"$remote_addr\","
                              "\"method\":\"$request_method\","
                              "\"path\":\"$uri\","
                              "\"status\":\"$status\","
                              "\"bytes\":\"$bytes_sent\","
                              ;; Hasta que responde el servicio, y en total.
                              "\"wait\":\"$upstream_header_time\","
                              "\"total\":\"$request_time\","
                              "\"agent\":\"$http_user_agent\"}'")))))
             (log-format 'x260)
             (extra-content "\
    map $http_upgrade $connection_upgrade { default upgrade; '' ''; }
    ssl_protocols TLSv1.2 TLSv1.3;
    ssl_session_cache shared:web:2m;
    server_tokens off;
")))
   (simple-service 'web-certificate shepherd-root-service-type
                   (list
                    (shepherd-service
                     (documentation "Publica la IP y renueva el certificado.")
                     (provision '(web-certificate))
                     (requirement '(user-processes networking nginx))
                     (start #~(make-forkexec-constructor
                               (list #$web-certificate "run" #$%web-name)
                               #:log-file "/var/log/web-certificate.log"))
                     (stop #~(make-kill-destructor)))))))
