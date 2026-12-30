#!/usr/bin/env bash
# Prueba con rtorrent de verdad la configuración de x260-torrent.scm (ver torrent-sort.py).
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

config=$(guix build -e '(begin (use-modules (guix gexp))
  (define wait-for-network #f)
  (load (string-append (getcwd) "/x260-torrent.scm"))
  rtorrent.rc)')
rtorrent=$(guix build rtorrent)
python3 -I tests/torrent-sort.py "$rtorrent/bin/rtorrent" "$config"
