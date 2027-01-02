#!/usr/bin/env bash
# Prueba con el jellyfin-setup de verdad (x260-jellyfin.scm) que ninguna biblioteca guarda
# los subtítulos junto al vídeo (SaveSubtitlesWithMedia=false): Jellyfin solo ve los vídeos en
# solo lectura.  No necesita Jellyfin ni nonguix: solo guix y python3.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

tmp=$(mktemp -d)
trap 'chmod -R u+rwX "$tmp"; rm -rf "$tmp"' EXIT

# x260-jellyfin.scm importa intel-media-driver/nonfree de nonguix para el contenedor y el
# servicio, que aquí no se construyen: jellyfin-setup no lo usa.  Un módulo vacío con ese
# nombre permite cargar el archivo tal cual sin el canal.  wait-for-network, %pool y %data1
# los define normalmente quien carga el archivo (x260.scm).
mkdir -p "$tmp/canal/nongnu/packages"
cat > "$tmp/canal/nongnu/packages/video.scm" <<'SCM'
(define-module (nongnu packages video)
  #:export (intel-media-driver/nonfree))
(define intel-media-driver/nonfree #f)
SCM
setup=$(guix build -L "$tmp/canal" -e '(begin (use-modules (guix gexp))
  (define wait-for-network #f)
  (define %pool "/srv/pool")
  (define %data1 "/mnt/data1")
  (load (string-append (getcwd) "/x260-jellyfin.scm"))
  jellyfin-setup)')

failures=0
fail() {
  echo "FALLO: $*" >&2
  failures=$((failures + 1))
}

# run ESTADO: ejecuta jellyfin-setup con el entorno vacío, como Shepherd, y con touch en el
# lugar de Jellyfin.  Comprueba que se llega a ejecutar la orden final.
run() {
  local state=$1 marker=$1.arrancado
  rm -f "$marker"
  timeout 30 env -i "$setup" "$state" "$tmp/pool" "$(command -v touch)" "$marker" ||
    fail "${state##*/}: jellyfin-setup termina con error"
  [[ -e $marker ]] || fail "${state##*/}: no se ejecuta la orden final"
}

# check_saved ARCHIVO [ORIGINAL]: ARCHIVO tiene un solo SaveSubtitlesWithMedia, a false, y,
# si se da ORIGINAL, conserva todo lo demás.  Compara el XML, no el formato.
check_saved() {
  local message
  message=$(python3 -I - "$@" 2>&1 <<'PY'
import sys
import xml.etree.ElementTree as ET

TAG = "SaveSubtitlesWithMedia"


def load(path):
    try:
        root = ET.parse(path).getroot()
    except (OSError, ET.ParseError) as error:
        sys.exit(f"no se puede leer: {error}")
    if root.tag != "LibraryOptions":
        sys.exit(f"el elemento raíz es {root.tag}")
    return root


def canon(element):
    children = [canon(child) for child in element if child.tag != TAG]
    text = element.text or ""
    if len(element) and not text.strip():
        text = ""
    return (element.tag, sorted(element.attrib.items()), text, children)


new = load(sys.argv[1])
values = [element.text for element in new.iter(TAG)]
direct = [element.text for element in new.findall(TAG)]
if values != ["false"] or direct != ["false"]:
    sys.exit(f"{TAG} debería estar una vez y a false; valores: {values}")
if len(sys.argv) > 2 and canon(new) != canon(load(sys.argv[2])):
    sys.exit("se han cambiado otras opciones")
PY
  ) || fail "${1#"$tmp/"}: $message"
}

# options VALOR: un options.xml como los de Jellyfin.  VALOR es true, false o ausente.
options() {
  local save=
  [[ $1 == ausente ]] || save="<SaveSubtitlesWithMedia>$1</SaveSubtitlesWithMedia>"
  cat <<XML
<?xml version="1.0" encoding="utf-8"?>
<LibraryOptions xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" xmlns:xsd="http://www.w3.org/2001/XMLSchema">
  <Enabled>true</Enabled>
  <EnableRealtimeMonitor>false</EnableRealtimeMonitor>
  <PathInfos>
    <MediaPathInfo>
      <Path>/srv/pool/media/Música &amp; vídeos de Héctor</Path>
    </MediaPathInfo>
    <MediaPathInfo>
      <Path>/srv/pool/media/otra carpeta</Path>
    </MediaPathInfo>
  </PathInfos>
  <PreferredMetadataLanguage>es</PreferredMetadataLanguage>
  <MetadataCountryCode />
  <SubtitleDownloadLanguages>
    <string>spa</string>
    <string>eng</string>
  </SubtitleDownloadLanguages>
  $save
  <SaveLyricsWithMedia>true</SaveLyricsWithMedia>
  <TypeOptions>
    <TypeOptions>
      <Type>Movie</Type>
      <MetadataFetchers>
        <string>TheMovieDb</string>
      </MetadataFetchers>
    </TypeOptions>
  </TypeOptions>
</LibraryOptions>
XML
}

# library ESTADO NOMBRE VALOR: biblioteca ya existente.  Deja además una copia del
# options.xml original en ESTADO.orig para compararlo.
library() {
  local dir="$1/data/root/default/$2"
  mkdir -p "$dir" "$1.orig"
  options "$3" > "$dir/options.xml"
  cp "$dir/options.xml" "$1.orig/$2.xml"
  : > "$dir/movies.collection"
  printf '/srv/pool/media/peliculas' > "$dir/peliculas-0.mblink"
}

check_library() {
  check_saved "$1/data/root/default/$2/options.xml" "$1.orig/$2.xml"
}

# Contenido, identidad y fecha de todo lo que hay en las bibliotecas.
snapshot() {
  (
    cd "$1/data/root/default"
    find . -printf '%p %y %i %T@\n' | sort
    find . -type f -print0 | sort -z | xargs -0 sha256sum
  )
}

# --- T52: las bibliotecas nuevas no guardan los subtítulos junto al vídeo
new="$tmp/nuevo"
mkdir "$new"
run "$new"
for entry in "Series:torrents/completed/tv media/series" \
  "Películas:torrents/completed/movies media/peliculas" \
  "Anime:torrents/completed/anime"; do
  name=${entry%%:*}
  file="$new/data/root/default/$name/options.xml"
  check_saved "$file"
  # El resto de lo que ya se creaba sigue ahí.
  grep -Eq '<EnableRealtimeMonitor>true</EnableRealtimeMonitor>' "$file" ||
    fail "biblioteca nueva $name: falta EnableRealtimeMonitor"
  for folder in ${entry#*:}; do
    grep -qF "<Path>$tmp/pool/$folder</Path>" "$file" ||
      fail "biblioteca nueva $name: falta la carpeta $folder"
  done
done

# --- T52: las existentes pasan a false y conservan todo lo demás
old="$tmp/existente"
library "$old" "Series" true
library "$old" "Películas" ausente
library "$old" "Anime" false
# Creadas desde la web: su nombre no está en la lista de x260-jellyfin.scm.
library "$old" "Música de Héctor" true
library "$old" "Documentales" ausente
names=$(cd "$old/data/root/default" && find . | sort)
run "$old"
for name in "Series" "Películas" "Anime" "Música de Héctor" "Documentales"; do
  check_library "$old" "$name"
  dir="$old/data/root/default/$name"
  [[ -f $dir/movies.collection && $(< "$dir/peliculas-0.mblink") == /srv/pool/media/peliculas ]] ||
    fail "existente $name: han cambiado sus otros archivos"
done
[[ $(cd "$old/data/root/default" && find . | sort) == "$names" ]] ||
  fail "existente: se han añadido o quitado archivos de las bibliotecas"

# --- T52: una segunda ejecución no cambia nada
for state in "$new" "$old"; do
  before=$(snapshot "$state")
  run "$state"
  [[ $(snapshot "$state") == "$before" ]] ||
    fail "${state##*/}: la segunda ejecución cambia las bibliotecas"
  for file in "$state/data/root/default"/*/options.xml; do
    check_saved "$file"
  done
done

# --- T53: un options.xml ausente o ilegible no impide arrancar ni corregir las demás
for kind in ausente sin-permiso directorio vacio danado; do
  state="$tmp/$kind"
  # Bibliotecas sanas antes y después de la rota, para cualquier orden de recorrido.
  library "$state" "0 web" true
  library "$state" "Anime" ausente
  library "$state" "Series" true
  library "$state" "zz web" ausente
  library "$state" "Películas" true
  broken="$state/data/root/default/Películas/options.xml"
  case $kind in
    ausente) rm "$broken" ;;
    sin-permiso) chmod 000 "$broken" ;;
    directorio) rm "$broken" && mkdir "$broken" ;;
    vacio) : > "$broken" ;;
    danado) printf '\377\376\000<LibraryOptions><Enab' > "$broken" ;;
  esac
  run "$state"
  for name in "0 web" "Anime" "Series" "zz web"; do
    check_library "$state" "$name"
  done
  # Lo que no se puede leer no se sustituye: se perderían sus opciones.
  if [[ $kind == sin-permiso ]]; then
    chmod u+rw "$broken"
    cmp -s "$broken" "$state.orig/Películas.xml" ||
      fail "sin-permiso: se ha sustituido el options.xml que no se podía leer"
  fi
done

if ((failures > 0)); then
  echo "jellyfin-setup: $failures fallos" >&2
  exit 1
fi
echo "jellyfin-setup: correcto"
