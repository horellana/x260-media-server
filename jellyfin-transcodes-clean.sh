# jellyfin-transcodes-clean.sh CARPETA MINUTOS: borra el vídeo preparado que nadie usa.
#
# Si el navegador se cierra sin avisar, Jellyfin no siempre borra lo que preparó, y su limpieza
# espera 24 horas.  En una carpeta en RAM, unas pocas sesiones así la llenan, y entonces
# ffmpeg entrega trozos vacíos sin dar error.
#
# Cada reproducción es un grupo de archivos que empieza por los mismos 32 caracteres.  Se mira el
# más reciente del grupo: mientras alguien ve la película, se escribe cada pocos minutos.  Si
# estaba en pausa, Jellyfin lo vuelve a preparar al seguir.
set -eu
dir=$1 minutes=$2
cd "$dir"
find . -maxdepth 1 -type f -printf '%f\n' |
    { grep -oE '^[0-9a-f]{32}' || true; } | sort -u |
    while read -r id; do
        if [ -z "$(find . -maxdepth 1 -type f -name "$id*" -mmin "-$minutes" -print -quit)" ]; then
            find . -maxdepth 1 -type f -name "$id*" -delete
            echo "borrado lo preparado y sin uso: $id"
        fi
    done
