#!/usr/bin/env bash
# Compila el sistema completo de x260.scm, sin instalarlo.
#
# Uso: build-system.sh [DIR_NONGUIX]
#   DIR_NONGUIX  copia del canal nonguix, si el guix que se usa no lo incluye (CI)
# Descarga el kernel, el firmware y los paquetes; las claves de nonguix y del kernel
# tienen que estar autorizadas en guix-daemon o los compilaría.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

load_path=()
if (($# > 0)); then
  load_path=(-L "$1")
fi
urls="https://bordeaux.guix.gnu.org https://ci.guix.gnu.org"
urls+=" https://substitutes.nonguix.org https://horellana.github.io/x260-media-server"
system=$(guix system build "${load_path[@]}" --substitute-urls="$urls" x260.scm)
[[ -e "$system/kernel/bzImage" && -e "$system/initrd" && -e "$system/activate" ]] || {
  echo "build-system: a $system le faltan partes" >&2
  exit 1
}
# Las pruebas del deploy usan archivos de servicio imitados: aquí, los que genera Guix,
# leídos con las mismas funciones que usa el deploy.
python3 -I -B - "$system" <<'EOF'
import importlib.util
import re
import sys
from pathlib import Path

spec = importlib.util.spec_from_file_location("deploy", "deploy-from-github.py")
deploy = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = deploy  # dataclass lo busca ahí
spec.loader.exec_module(deploy)

provided, requires = {"root"}, {}  # root es el propio Shepherd: no tiene archivo
for name, file in deploy.system_services(sys.argv[1]).items():
    text = Path(file).read_text()
    for pattern in (r"(?:\bservice|#:provision) \(quote \(", r"#:requirement \(quote \("):
        if len(re.findall(pattern, text)) != 1:
            sys.exit(f"build-system: {file} no tiene una sola lista «{pattern}»")
    provisions, requirements = deploy.service_definition(file)
    if name != provisions[0]:
        sys.exit(f"build-system: {file} declara {provisions} y se le llamó {name}")
    provided.update(provisions)
    requires[name] = set(requirements)

missing = set().union(*requires.values()) - provided
if missing:
    sys.exit(f"build-system: requisitos que nadie ofrece: {sorted(missing)}")
if "jellyfin-transcodes" not in requires["jellyfin"]:
    sys.exit("build-system: jellyfin no requiere jellyfin-transcodes")
# Sin nftables el runner entraría a la red; con github-deploy, reiniciarlo lo mataría.
runner = requires["github-runner"]
if "nftables" not in runner or "github-deploy" in runner:
    sys.exit(f"build-system: requisitos de github-runner: {sorted(runner)}")
print(f"requisitos de {len(requires)} servicios: bien")
EOF
echo "sistema completo: $system"
