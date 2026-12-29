# Nombre público y certificado de Let's Encrypt para las webs de la LAN.
#
#   web-certificate.sh init NOMBRE    certificado provisional, para que nginx arranque
#   web-certificate.sh run NOMBRE     publica la IP y renueva el certificado, sin parar
#   web-certificate.sh MÉTODO ...     lo llama uacme para demostrar que NOMBRE es nuestro
#
# NOMBRE está en DuckDNS y apunta a la IP de la LAN: desde Internet no
# se llega.  La prueba es un registro DNS, así que no hay que abrir puertos.
set -u
state=${WEB_STATE:-/var/lib/web-certificate}
token=${WEB_TOKEN:-/var/lib/acme/duckdns-token}
api=${WEB_API:-https://www.duckdns.org}
umask 077

# update NOMBRE PARÁMETROS
update() {
    # La URL lleva el token: por la entrada estándar, porque en los argumentos se
    # vería con `ps`.  DuckDNS responde 200 también cuando rechaza; cuenta el OK.
    answer=$(printf 'url = "%s/update?domains=%s&token=%s&%s"\n' \
        "$api" "${1%.duckdns.org}" "$(cat "$token")" "$2" |
        curl -sS --fail --connect-timeout 10 --max-time 30 -K -) &&
        [ "$answer" = OK ]
}

address() {
    # Dirección de la interfaz con la ruta por defecto; no envía nada.
    ip -4 route get 192.0.2.1 2>/dev/null | sed -n 's/.* src \([0-9.]*\).*/\1/p'
}

private() {
    case $1 in
        10.* | 192.168.* | 172.1[6-9].* | 172.2[0-9].* | 172.3[01].*) return 0 ;;
    esac
    return 1
}

publish_address() {
    now=$(address)
    [ "$now" = "$(cat "$state/address" 2>/dev/null)" ] && return 0
    # Nunca publicar otra cosa que una dirección de red interna.
    private "$now" || { echo "sin dirección de LAN: '$now'"; return 1; }
    update "$1" "ip=$now" || { echo "no he podido publicar $now"; return 1; }
    echo "$now" >"$state/address"
    echo "$1 -> $now"
}

# Copia el certificado a la ruta que lee nginx.  0 si es nuevo.
install_certificate() {
    new=$state/acme/$1/cert.pem key=$state/acme/private/$1/key.pem
    [ -s "$new" ] && [ -s "$key" ] || return 1
    cmp -s "$new" "$state/web.crt" && cmp -s "$key" "$state/web.key" && return 1
    cp "$key" "$state/web.key.new" && cp "$new" "$state/web.crt.new" &&
        sync "$state/web.key.new" "$state/web.crt.new" &&
        mv "$state/web.key.new" "$state/web.key" &&
        mv "$state/web.crt.new" "$state/web.crt"
}

renew() {
    mkdir -p "$state/acme"
    acme="uacme ${WEB_STAGING:+-s} -c $state/acme"
    # Que haya clave no basta: el registro pudo cortarse después de crearla.
    if [ ! -e "$state/acme/registered" ]; then
        $acme -y new && touch "$state/acme/registered" || return 1
    fi
    # Termina con 1 si todavía no toca renovar.
    $acme -h "${WEB_HOOK:-$0}" issue "$1"
    [ $? -le 1 ] || return 1
    if install_certificate "$1"; then
        echo "certificado nuevo"
        herd reload nginx
    fi
    return 0
}

case ${1-} in
    init)
        mkdir -p "$state"
        [ -s "$state/web.crt" ] && [ -s "$state/web.key" ] &&
            openssl x509 -in "$state/web.crt" -noout -ext subjectAltName 2>/dev/null |
            grep -q "DNS:$2\$" && exit 0
        openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes \
            -days 30 -subj "/CN=$2" -addext "subjectAltName=DNS:$2" \
            -keyout "$state/web.key" -out "$state/web.crt" 2>/dev/null
        ;;
    run)
        next=0
        while :; do
            if [ -s "$token" ]; then
                # De vez en cuando se publica aunque no cambie, por si allí es otra.
                [ "$(date +%s)" -lt $next ] || rm -f "$state/address"
                publish_address "$2"
                if [ "$(date +%s)" -ge $next ]; then
                    # Tras un fallo, esperar: Let's Encrypt limita los intentos.
                    if renew "$2"; then wait=43200; else wait=7200; echo "sin renovar"; fi
                    next=$(($(date +%s) + wait))
                fi
            fi
            sleep 60 &
            wait $!
        done
        ;;
    begin)
        # begin TIPO NOMBRE TOKEN VALOR.  Distinto de 0: rechaza ese tipo de prueba.
        [ "$2" = dns-01 ] || exit 1
        update "$3" "txt=$5" || exit 1
        # Tiempo para que llegue a todos los servidores de DuckDNS.
        sleep "${WEB_DNS_WAIT:-60}"
        ;;
    done | failed)
        [ "$2" = dns-01 ] && update "$3" "txt=$5&clear=true"
        ;;
    *)
        echo "orden desconocida: ${1-}" >&2
        exit 2
        ;;
esac
