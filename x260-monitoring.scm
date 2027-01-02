;; Métricas, logs y alertas del X260.  Se carga desde x260.scm.
;;
;;   node-exporter + x260-metrics.py -> VictoriaMetrics (1 año) \
;;   Vector (lee /var/log)           -> Loki (30 días)           > Grafana
;;
;; La red se mide en nftables (tráfico y bloqueos) y en nginx (peticiones).
;;
;; Todo escucha en 127.0.0.1; a Grafana se entra por nginx (ver x260-web.scm).
;;  Las alertas solo se ven en Grafana: no se envían.
;; La contraseña inicial de Grafana se genera en el equipo y solo la lee root.
(use-modules (gnu)
             (gnu build linux-container)
             (gnu services monitoring)
             (gnu services shepherd)
             (gnu system file-systems)
             (gnu system shadow)
             (guix gexp)
             (guix least-authority)
             (srfi srfi-1))
(use-package-modules admin linux python)

(load "x260-monitoring-packages.scm") ;grafana victoria-metrics loki vector-agent

(define %metrics-retention "1y")
(define %logs-retention "720h")        ;30 días
(define %grafana-port 3001)

(define %grafana-state "/var/lib/grafana")
(define %metrics-state "/var/lib/victoria-metrics")
(define %logs-state "/var/lib/loki")
(define %vector-state "/var/lib/vector")
(define %textfile-directory "/var/lib/prometheus/node-exporter")

;; Servicios de Shepherd que siempre deben estar en marcha.
(define %watched-services
  '("rtorrent" "flood" "jellyfin" "jellyfin-subtitles" "pool" "pool-disks" "ssh-daemon" "ntpd" "nftables"
    "NetworkManager" "grafana" "victoria-metrics" "loki" "vector"
    "nginx" "web-certificate" "avahi-daemon"))


;;; Configuración de cada programa.

(define scrape.yml
  (plain-file "scrape.yml" "\
global:
  scrape_interval: 15s
scrape_configs:
  - job_name: x260
    static_configs:
      - targets: ['127.0.0.1:9100']
"))

(define loki.yaml
  (plain-file "loki.yaml" (string-append "\
auth_enabled: false
analytics:
  reporting_enabled: false
server:
  http_listen_address: 127.0.0.1
  http_listen_port: 3100
  grpc_listen_address: 127.0.0.1
  grpc_listen_port: 9096
  log_level: warn
common:
  instance_addr: 127.0.0.1
  path_prefix: " %logs-state "
  replication_factor: 1
  ring:
    kvstore:
      store: inmemory
  storage:
    filesystem:
      chunks_directory: " %logs-state "/chunks
      rules_directory: " %logs-state "/rules
schema_config:
  configs:
    - from: 2026-01-01
      store: tsdb
      object_store: filesystem
      schema: v13
      index:
        prefix: index_
        period: 24h
compactor:
  working_directory: " %logs-state "/compactor
  retention_enabled: true
  delete_request_store: filesystem
limits_config:
  retention_period: " %logs-retention "
  reject_old_samples_max_age: " %logs-retention "
")))

;; Etiquetas: file y app.  Lo que escriben los servicios sin archivo propio pasa
;; por Shepherd, con el nombre del ejecutable delante.
(define vector.yaml
  (plain-file "vector.yaml" (string-append "\
data_dir: " %vector-state "
timezone: America/Santiago
sources:
  files:
    type: file
    include:
      - /var/log/messages
      - /var/log/secure
      - /var/log/*.log
      - /var/log/nginx/access.log
      - /var/log/nginx/error.log
      - /var/lib/jellyfin/log/log_*.log
    read_from: beginning
    ignore_older_secs: 86400
    # Busca archivos nuevos cada 15 s, no cada segundo.  Los ya abiertos los sigue
    # leyendo igual.
    glob_minimum_cooldown_ms: 15000
transforms:
  parse:
    type: remap
    inputs: [files]
    source: |
      path = string!(.file)
      line = string!(.message)
      name = replace(string!(basename!(path)), r'\\.log$', \"\")
      app = name
      if starts_with(path, \"/var/lib/jellyfin/\") {
        name = \"jellyfin\"
        app = \"jellyfin\"
        m, err = parse_regex(line, r'^\\[(?P<t>\\S+ \\S+ \\S+)\\] ?(?P<rest>.*)$')
        if err == null {
          t, err = parse_timestamp(string!(m.t), \"%Y-%m-%d %H:%M:%S%.3f %:z\")
          if err == null { .timestamp = t; line = string!(m.rest) }
        }
      } else if path == \"/var/log/nginx/access.log\" {
        name = \"peticiones\"
        app = \"nginx\"
        r, err = parse_json(line)
        if err == null {
          t, err = from_unix_timestamp(to_int(float!(r.time) * 1000), unit: \"milliseconds\")
          if err == null { .timestamp = t }
          s, err = parse_regex(string!(r.path), r'^/(?P<s>jellyfin|flood|grafana)(/|$)')
          if err == null { r.service = s.s } else { r.service = \"portada\" }
          del(r.time)
          line = encode_json(r)
        }
      } else {
        m, err = parse_regex(line, r'^(?P<t>\\d{4}-\\d\\d-\\d\\d \\d\\d:\\d\\d:\\d\\d) (?P<rest>.*)$')
        if err == null {
          t, err = parse_timestamp(string!(m.t), \"%Y-%m-%d %H:%M:%S\")
          if err == null { .timestamp = t; line = string!(m.rest) }
        }
        if name == \"messages\" || name == \"secure\" {
          m, err = parse_regex(line, r'^\\S+ (?P<app>[\\w./-]+)(\\[\\d+\\])?: (?P<rest>.*)$')
          if err == null {
            app = string!(m.app)
            line = string!(m.rest)
            if app == \"shepherd\" {
              s, err = parse_regex(line, r'^(?P<app>[\\w.-]+)\\[\\d+\\] (?P<rest>.*)$')
              if err == null {
                app = replace(string!(s.app), r'^[a-z0-9]{32}-', \"\")
                line = string!(s.rest)
                if contains(line, \"\\\"name\\\":\\\"flood\") { app = \"flood\" }
              }
            }
          }
        }
      }
      # Los subtítulos escriben JSON: la línea se queda como está y su fecha manda.
      if name == \"jellyfin-subtitles\" || name == \"jellyfin-subtitles-clean\" {
        r, err = parse_json(line)
        if err == null {
          t, err = parse_timestamp(r.time, \"%+\")
          if err == null { .timestamp = t }
        }
      }
      if app == \"linux\" { app = \"kernel\" }
      if app == \"kernel\" && contains(line, \"fw-bloqueado \") { app = \"firewall\" }
      app = replace(app, r'-sandboxed$', \"\")
      # Nombre del primer ejecutable con que Shepherd lanza cada servicio.
      if app == \"nice\" { app = \"rtorrent\" }
      if app == \"wait-for-network\" || app == \"jellyfin-setup\" { app = \"jellyfin\" }
      . = {\"timestamp\": .timestamp, \"message\": line, \"file\": name, \"app\": app}
sinks:
  loki:
    type: loki
    inputs: [parse]
    endpoint: http://127.0.0.1:3100
    healthcheck:
      enabled: false
    labels:
      file: \"{{ file }}\"
      app: \"{{ app }}\"
    remove_label_fields: true
    encoding:
      codec: text
    buffer:
      type: disk
      max_size: 268435488
")))

(define datasources.yaml
  (plain-file "x260.yaml" "\
apiVersion: 1
datasources:
  - name: Métricas
    uid: metrics
    type: prometheus
    url: http://127.0.0.1:8428
    isDefault: true
    jsonData:
      timeInterval: 15s
  - name: Logs
    uid: logs
    type: loki
    url: http://127.0.0.1:3100
"))

;; Accesos por SSH, con el equipo en la etiqueta "ip".  Solo del archivo "secure":
;; "messages" repite las mismas líneas.
(define (ssh-logins pattern)
  (string-append "{file=\"secure\", app=\"sshd-session\"} |~ `" pattern
                 "` | regexp `(?P<ip>[0-9a-f.:]+) port \\d+`"))

;; Equipos desde los que es normal entrar (expresión regular): el portátil.
(define %ssh-known-clients "192[.]168[.]100[.]19")

;; (rule ID TÍTULO CONSULTA UMBRAL ESPERA QUÉ-HACER): avisa si CONSULTA > UMBRAL
;; durante ESPERA.
(define* (rule id title query threshold wait summary #:key logs? (no-data "OK"))
  (string-append "
      - uid: x260-" id "
        title: '" title "'
        condition: C
        for: " wait "
        noDataState: " no-data "
        execErrState: Error
        annotations:
          summary: '" summary "'
        data:
          - refId: A
            datasourceUid: " (if logs? "logs" "metrics") "
            relativeTimeRange: {from: 600, to: 0}
            model:
              refId: A
              instant: true
              range: false
              queryType: " (if logs? "instant" "''") "
              expr: '" query "'
          - refId: C
            datasourceUid: __expr__
            model:
              refId: C
              type: threshold
              expression: A
              conditions:
                - evaluator: {type: gt, params: [" (number->string threshold) "]}"))

(define alerts.yaml
  (plain-file
   "x260.yaml"
   (string-append "\
apiVersion: 1
groups:
  - orgId: 1
    name: x260
    folder: X260
    interval: 1m
    rules:"
    ;; Solo x260.prom: el otro archivo, que cambia aunque x260-metrics deje de medir, lo
    ;; taparía.  Con "+" y no "or": sin etiquetas, "or" se quedaría siempre con la izquierda.
    (rule "sin-metricas" "Sin métricas"
          (string-append "(1 - min(up)) + (time() - max(node_textfile_mtime_seconds"
                         "{file=\"" %textfile-directory "/x260.prom\"}) > bool 180)")
          0 "3m" "node-exporter o x260-metrics no responde." #:no-data "Alerting")
    (rule "servicio" "Servicio caído"
          "1 - x260_service_up" 0 "3m"
          "{{ $labels.service }} no está en marcha.")
    (rule "pausas" "Un disco se congela"
          "sum by (disk) (increase(x260_disk_stall_seconds_total[10m]))" 5 "0s"
          "El disco {{ $labels.disk }} estuvo parado con lecturas o escrituras pendientes.")
    (rule "errores-disco" "Errores de disco en el kernel"
          "sum(count_over_time({app=\"kernel\"} |~ \"I/O error|Remounting filesystem read-only|EXT4-fs error\" [10m]))"
          0 "0s" "Ver los logs de kernel." #:logs? #t)
    (rule "web" "Errores en las webs"
          "sum by (service) (count_over_time({file=\"peticiones\"} | json | status=~\"5..\" [10m]))"
          10 "0s" "{{ $labels.service }} falla; ver las peticiones con error." #:logs? #t)
    ;; Umbral bajo: tras unos 4 fallos seguidos, sshd corta las conexiones de ese equipo
    ;; durante un rato y ya no los apunta como fallos.
    (rule "ssh-fallos" "Intentos fallidos por SSH"
          (string-append "sum by (ip) (count_over_time("
                         (ssh-logins "(authenticating|invalid) user .* port ")
                         " [10m]))")
          3 "0s" "Varios accesos por SSH fallidos desde {{ $labels.ip }}." #:logs? #t)
    (rule "ssh-equipo" "Entrada por SSH desde otro equipo"
          (string-append "sum by (ip) (count_over_time("
                         (ssh-logins "^Accepted ")
                         " | ip!~`" %ssh-known-clients "` [10m]))")
          0 "0s" "{{ $labels.ip }} ha entrado por SSH y no es el portátil." #:logs? #t)
    (rule "solo-lectura" "Disco en solo lectura"
          "node_filesystem_readonly{fstype=~\"ext4|vfat\", mountpoint!~\"/gnu/store.*\"}" 0 "1m"
          "{{ $labels.mountpoint }} no admite escrituras.")
    ;; x260-data3 ya venía dado por malo y solo guarda contenido reemplazable.
    (rule "smart" "SMART da el disco por malo"
          "1 - x260_smart_passed{disk!=\"x260-data3\"}" 0 "0s"
          "Cambiar el disco {{ $labels.disk }}.")
    (rule "sectores" "Sectores dañados nuevos"
          "sum by (disk) (x260_smart_attribute{id=~\"5|187|197|198\"} - min_over_time(x260_smart_attribute{id=~\"5|187|197|198\"}[1d]))" 0 "0s"
          "El disco {{ $labels.disk }} tiene más sectores dañados que ayer.")
    (rule "disco-externo" "Falta un disco del pool"
          "1 - x260_pool_disk_present" 0 "2m"
          "{{ $labels.path }} no está en el pool.")
    (rule "espacio" "Poco espacio"
          "100 - 100 * node_filesystem_avail_bytes{fstype=~\"ext4|vfat\"} / node_filesystem_size_bytes"
          90 "10m" "{{ $labels.mountpoint }} está a más del 90 %.")
    (rule "temp-cpu" "Procesador caliente"
          "max(node_hwmon_temp_celsius{chip=~\"platform_coretemp.*\"})" 85 "5m"
          "Más de 85 °C durante 5 minutos.")
    (rule "temp-disco" "Disco caliente"
          "max by (disk) (x260_smart_temperature_celsius)" 60 "10m"
          "El disco {{ $labels.disk }} pasa de 60 °C.")
    (rule "memoria" "Poca memoria"
          "100 - 100 * node_memory_MemAvailable_bytes / node_memory_MemTotal_bytes"
          90 "10m" "Menos del 10 % de RAM disponible.")
    (rule "luz" "Corte de luz"
          "1 - max(node_power_supply_online{power_supply=\"AC\"})" 0 "1m"
          "El X260 funciona con batería.")
    ;; Sin ninguna pasada buena todavía, se cuenta desde las primeras métricas.
    (rule "subtitulos-sin-pasada" "Subtítulos sin pasada buena"
          (string-append "time() - (max(subtitles_last_success_timestamp_seconds > 0)"
                         " or min(tfirst_over_time(subtitles_pass_running[30d])))")
          43200 "0s" "Hace más de 12 horas que no termina bien una búsqueda de subtítulos.")
    ;; La media y no el valor: al acabar cada pausa hay un instante sin ella hasta el
    ;; siguiente fallo.  Con menos de 23 h de datos no avisa.
    (rule "subtitulos-fuente" "Fuente de subtítulos caída"
          (string-append "avg_over_time(subtitles_source_paused[24h])"
                         " and lifetime(subtitles_source_paused[24h]) > 82800")
          0.9 "0s" "{{ $labels.source }} lleva 24 horas en pausa.")
    (rule "subtitulos-limpieza" "Limpieza de subtítulos sin terminar"
          (string-append
           "time() - (max(subtitles_clean_last_success_timestamp_seconds > 0)"
           " or min(tfirst_over_time(subtitles_clean_last_pass_timestamp_seconds[30d])))")
          86400 "0s" "Hace más de 24 horas que no termina bien la limpieza de marcados.")
    (rule "reinicio" "El X260 se ha reiniciado"
          "(time() - node_boot_time_seconds) < bool 600" 0 "0s"
          "Arrancó hace menos de 10 minutos.")
    "\n")))

(define dashboards.yaml
  (mixed-text-file "x260.yaml" "\
apiVersion: 1
providers:
  - name: x260
    folder: X260
    type: file
    options:
      path: "
   (file-union "dashboards" `(("x260.json" ,(local-file "grafana-x260.json"))))
   "\n"))

(define grafana-provisioning
  (file-union "grafana-provisioning"
              `(("datasources/x260.yaml" ,datasources.yaml)
                ("dashboards/x260.yaml" ,dashboards.yaml)
                ("alerting/x260.yaml" ,alerts.yaml)
                ;; Vacía: si falta, Grafana da un error al arrancar.
                ("plugins/x260.yaml"
                 ,(plain-file "x260.yaml" "apiVersion: 1\napps: []\n")))))

;; Fuentes de datos que trae Grafana y aquí no se usan.  Cada una es un proceso aparte
;; (unos 30 MB) al que Grafana despierta cada segundo.  Para usar una, quitarla de aquí.
(define %grafana-unused-plugins
  '("cloudwatch" "elasticsearch" "grafana-azure-monitor-datasource"
    "grafana-postgresql-datasource" "grafana-pyroscope-datasource" "influxdb"
    "jaeger" "mssql" "mysql" "opentsdb" "stackdriver" "tempo" "zipkin"))

;; [provisioning] es la sincronización con Git, que no se usa; no afecta a
;; grafana-provisioning.
(define grafana.ini
  (mixed-text-file "grafana.ini" "\
[paths]
data = " %grafana-state "
logs = " %grafana-state "/log
plugins = " %grafana-state "/plugins
provisioning = " grafana-provisioning "
[server]
http_addr = 127.0.0.1
http_port = " (number->string %grafana-port) "
domain = horellanaf.duckdns.org
root_url = https://horellanaf.duckdns.org/grafana/
serve_from_sub_path = true
[log]
mode = console
level = warn
[analytics]
reporting_enabled = false
check_for_updates = false
check_for_plugin_updates = false
feedback_links_enabled = false
[news]
news_feed_enabled = false
[plugins]
preinstall_disabled = true
disable_plugins = " (string-join %grafana-unused-plugins ",") "
[provisioning]
enabled = false
[security]
admin_user = hector
admin_password = $__file{" %grafana-state "/admin-password}
secret_key = $__file{" %grafana-state "/secret-key}
disable_gravatar = true
cookie_secure = true
[users]
allow_sign_up = false
default_language = es-ES
[dashboards]
default_home_dashboard_path = " (local-file "grafana-x260.json") "
"))


;;; Servicios.

(define (sandboxed name program state . read-only)
  (least-authority-wrapper
   program
   #:name (string-append name "-sandboxed")
   #:mappings (cons (file-system-mapping (source state) (target source)
                                         (writable? #t))
                    (map (lambda (file)
                           (file-system-mapping (source file) (target source)))
                         read-only))
   #:preserved-environment-variables
   (cons "GOMAXPROCS" %default-preserved-environment-variables)
   #:namespaces (delq 'net %namespaces)))

(define (daemon name documentation requirement command)
  (shepherd-service
   (documentation documentation)
   (provision (list (string->symbol name)))
   (requirement `(user-processes networking ,@requirement))
   (start #~(make-forkexec-constructor
             (list #$@command)
             #:user #$name #:group #$name
             #:directory "/"
             #:file-creation-mask #o077
             ;; Un solo hilo de trabajo: con varios, los programas en Go los
             ;; despiertan unos a otros cientos de veces por segundo sin hacer nada.
             #:environment-variables '("GOMAXPROCS=1")
             #:log-file #$(string-append "/var/log/" name ".log")))
   (stop #~(make-kill-destructor #:grace-period 20))))

(define monitoring-shepherd-services
  (list
   (daemon "victoria-metrics" "Base de datos de métricas." '()
           (list (sandboxed "victoria-metrics"
                            (file-append victoria-metrics "/bin/victoria-metrics")
                            %metrics-state scrape.yml)
                 "-httpListenAddr=127.0.0.1:8428"
                 (string-append "-storageDataPath=" %metrics-state)
                 (string-append "-retentionPeriod=" %metrics-retention)
                 #~(string-append "-promscrape.config=" #$scrape.yml)
                 "-memory.allowedBytes=256MB"
                 "-loggerLevel=WARN"))
   (daemon "loki" "Base de datos de logs." '()
           (list (sandboxed "loki" (file-append loki "/bin/loki")
                            %logs-state loki.yaml)
                 #~(string-append "-config.file=" #$loki.yaml)))
   (daemon "grafana" "Paneles y alertas." '(victoria-metrics loki)
           (list (sandboxed "grafana"
                            (file-append grafana "/share/grafana/bin/grafana")
                            %grafana-state grafana grafana.ini
                            grafana-provisioning)
                 "server"
                 "--homepath" (file-append grafana "/share/grafana")
                 "--config" grafana.ini))
   ;; root: los logs son de varios usuarios.  Solo ve los logs, en lectura.
   (shepherd-service
    (documentation "Envía los logs a Loki.")
    (provision '(vector))
    (requirement '(user-processes networking loki))
    (start #~(make-forkexec-constructor
              (list #$(least-authority-wrapper
                       (file-append vector-agent "/bin/vector")
                       #:name "vector-sandboxed"
                       #:mappings
                       (cons (file-system-mapping (source %vector-state)
                                                  (target source) (writable? #t))
                             (map (lambda (file)
                                    (file-system-mapping (source file)
                                                         (target source)))
                                  (list "/var/log" "/var/lib/jellyfin/log"
                                        vector.yaml)))
                       #:namespaces (fold delq %namespaces '(net user)))
                    "--quiet" "--threads" "1" "--config" #$vector.yaml)
              #:directory "/"
              #:environment-variables '()
              #:log-file "/var/log/vector.log"))
    (stop #~(make-kill-destructor #:grace-period 20)))
   ;; root: contadores de consumo, SMART y Shepherd.  No escucha en la red.
   (shepherd-service
    (documentation "Métricas propias: pausas de disco, consumo, SMART y pool.")
    (provision '(x260-metrics))
    (requirement '(user-processes prometheus-node-exporter))
    (start #~(make-forkexec-constructor
              (list #$(file-append python "/bin/python3") "-I" "-B" "-u"
                    #$(local-file "x260-metrics.py")
                    #$(string-append %textfile-directory "/x260.prom")
                    "--smartctl" #$(file-append smartmontools "/sbin/smartctl")
                    "--nft" #$(file-append nftables "/sbin/nft")
                    "--herd" #$(file-append shepherd-1.0 "/bin/herd")
                    "--services" #$(string-join %watched-services ",")
                    "--pool" #$%pool
                    ;; Las métricas de los subtítulos (x260-subtitles.scm).  node-exporter
                    ;; no lee sus carpetas: aquí se filtran.
                    "--import" #$(string-append "subtitles_=" %subtitles-metrics-file)
                    "--import" #$(string-append "subtitles_clean_=" %clean-metrics-file)
                    "--pool-disks"
                    #$(string-join (map (lambda (disk)
                                          (car (string-split disk #\=)))
                                        %external-disks)
                                   ","))
              #:log-file "/var/log/x260-metrics.log"))
    (stop #~(make-kill-destructor)))))

(define %monitoring-users '("grafana" "loki" "victoria-metrics"))

(define monitoring-services
  (list
   (service prometheus-node-exporter-service-type
            (prometheus-node-exporter-configuration
             (web-listen-address "127.0.0.1:9100")
             (textfile-directory %textfile-directory)
             ;; Linux cuenta como descartadas las tramas de pausa de Ethernet, que
             ;; no llevan datos.  Con esto el panel puede restarlas.
             (extra-options
              '("--collector.ethtool"
                "--collector.ethtool.device-include=^en"
                "--collector.ethtool.metrics-include=flow_control"))))
   (simple-service 'monitoring-accounts account-service-type
                   (append-map
                    (lambda (name)
                      (list (user-group (name name) (system? #t))
                            (user-account
                             (name name)
                             (group name)
                             (system? #t)
                             (comment name)
                             (home-directory "/var/empty")
                             (create-home-directory? #f)
                             (shell (file-append shadow "/sbin/nologin")))))
                    %monitoring-users))
   (simple-service
    'monitoring-directories activation-service-type
    (with-imported-modules '((guix build utils))
      #~(begin
          (use-modules (guix build utils) (ice-9 binary-ports)
                       (rnrs bytevectors))
          (define (private-directory directory user)
            (mkdir-p directory)
            (chown directory (passwd:uid user) (passwd:gid user))
            (chmod directory #o700))
          ;; 24 caracteres hexadecimales.
          (define (write-secret file user)
            (unless (file-exists? file)
              (let ((secret (string-concatenate
                             (map (lambda (byte)
                                    (string-pad (number->string byte 16) 2 #\0))
                                  (bytevector->u8-list
                                   (call-with-input-file "/dev/urandom"
                                     (lambda (port) (get-bytevector-n port 12))
                                     #:binary #t)))))
                    (port (open file (logior O_CREAT O_EXCL O_WRONLY) #o400)))
                (display secret port)
                (chown port (passwd:uid user) (passwd:gid user))
                (close-port port))))
          (for-each (lambda (directory name)
                      (private-directory directory (getpwnam name)))
                    '#$(list %grafana-state %logs-state %metrics-state
                             %vector-state)
                    '#$(append %monitoring-users '("root")))
          ;; Vector lo necesita aunque Jellyfin no haya arrancado nunca.
          (private-directory "/var/lib/jellyfin/log" (getpwnam "jellyfin"))
          (for-each (lambda (name)
                      (write-secret (string-append #$%grafana-state "/" name)
                                    (getpwnam "grafana")))
                    '("admin-password" "secret-key")))))
   (simple-service 'monitoring shepherd-root-service-type
                   monitoring-shepherd-services)))
