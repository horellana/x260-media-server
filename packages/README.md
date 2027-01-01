# Paquetes propios ya compilados

El X260 tiene dos núcleos: lo que hay que compilar lo compila GitHub, y el X260 lo descarga del
mismo sitio y con la misma clave que el kernel (`kernel/README.md`). El deploy se niega a
instalar si tendría que compilar alguno.

- **Añadir un paquete**: ponerlo en `published-packages.scm` y sus archivos en los `paths` de
  `.github/workflows/packages.yml`. Solo los que se compilan; Jellyfin, Flood, Grafana y demás ya
  vienen compilados. Lo que firma esa clave se ejecuta como `root` en el X260.
- **Orden**: primero se fusiona el paquete y se espera a que `packages` lo publique; después se
  fusiona y se instala lo que lo usa.
- **Tras un `guix pull` en el X260**: cada día se compila también para el Guix más reciente. Si el
  deploy dice que compilaría algo, lanzar `packages` a mano en *Actions* con el commit de Guix del
  X260 (`guix describe`) y repetir.

Solo se firma si dos compilaciones, en máquinas distintas, dan el mismo resultado. GitHub Pages
reemplaza el sitio entero en cada despliegue, así que todo workflow que lo publique tiene que
llamar a `carry-site.sh` antes y a `wait-published.sh` después. Se guardan las 8 últimas
rutas de cada paquete.

| Archivo | Qué hace |
|---|---|
| `paths.scm` | calcula qué ruta tiene cada paquete |
| `build.sh` | compila lo que falta en el sitio |
| `make-site.sh` | comprueba, firma y prepara el sitio |
| `carry-site.sh` | conserva lo que ya estaba publicado |
| `wait-published.sh` | espera a que el sitio muestre lo nuevo |
| `tests/` | el recorrido entero con paquetes de mentira |
