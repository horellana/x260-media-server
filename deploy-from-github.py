"""Instala en el X260 un commit de master de x260-media-server.  Corre como root.

    deploy-from-github.py --guix RUTA --herd RUTA --git RUTA [--state DIR] [--log-file ARCHIVO]

Shepherd lo lanza con el socket del runner como entrada estándar.  El runner no es de
fiar: solo manda «master» o un commit, y todo lo demás se comprueba aquí.  La respuesta
son líneas de progreso y una última «RESULT ok» o «RESULT failed: motivo».

Antes de cambiar /etc/guix-system queda una marca en disco.  Mientras exista, el sistema
no está verificado: si el programa muere (corte de luz), el siguiente deploy sabe cuál es
la copia buena y a qué estado hay que volver.
"""
import argparse
import contextlib
import ctypes
import fcntl
import http.client
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import tarfile
import time
import traceback
import urllib.request
from dataclasses import dataclass
from pathlib import Path

REQUEST_LIMIT = 64  # bytes; una petición válida ocupa como mucho 41
# Segundos.  Son topes para no quedarse colgado, no lo que se espera que tarden.
GIT_TIMEOUT = 300
HERD_TIMEOUT = 300
GUIX_TIMEOUT = 2 * 3600
# Nunca se reinician: cortaría el SSH, la red, los discos, el runner o lo que hace falta
# para la vuelta atrás (guix-daemon).  Sus cambios esperan a que se reinicie el equipo.
PROTECTED = {
    "root", "user-processes", "ssh-daemon", "NetworkManager", "wpa-supplicant",
    "loopback", "nftables", "github-runner", "pool", "pool-disks", "udev", "dbus-system",
    "system-log", "root-file-system", "file-systems", "user-file-systems", "timer",
    "transient", "virtual-terminal", "guix-daemon"}
PROTECTED_PREFIXES = ("file-system-", "swap-", "term-", "console-font-")
MAX_CHECK_PAGES = 20
IOPRIO_SET = 251  # número de la llamada al sistema en x86_64
IOPRIO_IDLE = 3 << 13
PR_SET_PDEATHSIG = 1

LIBC = ctypes.CDLL(None, use_errno=True)
# Sin proxies del entorno: las direcciones son fijas.
HTTP = urllib.request.build_opener(urllib.request.ProxyHandler({}))
HTTP_ERRORS = (OSError, ValueError, http.client.HTTPException)


@dataclass
class Settings:
    guix: str
    herd: str
    git: str
    configuration: Path = Path("/etc/guix-system")
    state: Path = Path("/var/lib/github-deploy")
    log_file: Path = Path("/var/log/github-deploy.log")
    current_system: Path = Path("/run/current-system")
    booted_system: Path = Path("/run/booted-system")
    proc: Path = Path("/proc")
    repository_url: str = "https://github.com/horellana/x260-media-server.git"
    checks_url: str = ("https://api.github.com/repos/horellana/x260-media-server"
                       "/commits/{commit}/check-runs")
    ssh_address: tuple = ("127.0.0.1", 22)
    jellyfin_url: str = "http://127.0.0.1:8096/System/Info/Public"
    jellyfin_sessions_url: str = "http://127.0.0.1:8096/Sessions"
    grafana_url: str = "http://127.0.0.1:3001/api/health"
    request_timeout: float = 10  # para la línea entera, no por lectura
    client_timeout: float = 5  # por cada envío al cliente
    client_budget: float = 30  # total de todos los envíos
    network_timeout: float = 30  # por cada intento de HTTP o SSH
    health_timeout: float = 180  # para que las comprobaciones finales salgan bien
    health_settle: float = 30  # y lo sigan haciendo sin fallos durante este tiempo
    health_interval: float = 5
    run_once: frozenset = frozenset({"first-accounts"})  # terminan solos


class DeployError(Exception):
    """str(e) es el motivo; lo que siga a la primera línea es el detalle."""


# --- petición y respuesta --------------------------------------------------

def parse_request(line):
    # fullmatch: «$» dejaría pasar un salto de línea de más.
    match = re.fullmatch(rb"(master|[0-9a-f]{40})\n", line)
    if not match:
        raise DeployError("petición no válida: se espera «master» o un commit entero")
    return match[1].decode()


def read_request(connection, timeout):
    deadline = time.monotonic() + timeout
    received = b""
    while b"\n" not in received:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise DeployError("la petición no llegó a tiempo")
        if len(received) >= REQUEST_LIMIT:
            raise DeployError("petición demasiado larga")
        connection.settimeout(remaining)
        try:
            data = connection.recv(REQUEST_LIMIT - len(received))
        except OSError as error:
            raise DeployError(f"no se pudo leer la petición: {error}") from error
        if not data:
            raise DeployError("petición incompleta")
        received += data
    return parse_request(received)


class Reply:
    """Cada línea va al registro y, mientras escuche, al cliente."""

    def __init__(self, connection, settings):
        self.connection, self.settings = connection, settings
        self.listening = True
        self.sending = 0.0  # segundos gastados enviando

    def say(self, text):
        for line in text.splitlines():
            # El cliente se fía de «RESULT»: la salida de una orden no puede imitarlo.
            self._send("| " + line if line.startswith("RESULT") else line)

    def result(self, problem=None):
        self._send("RESULT ok" if problem is None
                   else "RESULT failed: " + " ".join(problem.split()))

    def _send(self, line):
        data = (line + "\n").encode(errors="replace")
        # Ni un disco lleno ni un cliente que se va o deja de leer paran el deploy.
        with contextlib.suppress(OSError):
            with open(self.settings.log_file, "ab") as log:
                log.write(time.strftime("%F %T ").encode() + data)
        if not self.listening:
            return
        # Un cliente lento pero vivo tampoco puede alargar el deploy sin límite.
        left = self.settings.client_budget - self.sending
        if left <= 0:
            self.listening = False
            return
        start = time.monotonic()
        try:
            self.connection.settimeout(min(self.settings.client_timeout, left))
            self.connection.sendall(data)
        except OSError:
            self.listening = False
        self.sending += time.monotonic() - start


# --- órdenes y prioridad ---------------------------------------------------

def die_with_parent():
    """En el hijo: si matan al deploy, que la orden no siga sin el bloqueo.

    Solo alcanza al hijo directo, no a sus nietos.  Por lo mismo, un reinicio del equipo
    durante un reconfigure lo corta a medias.
    """
    LIBC.prctl(PR_SET_PDEATHSIG, signal.SIGKILL)


def run(*command, timeout):
    command = [str(part) for part in command]
    name = " ".join([Path(command[0]).name, *command[1:]])
    # LC_ALL: la salida de guix y herd se interpreta.  Git no debe leer configuración
    # que pueda cambiar lo que descarga o ejecuta.
    environment = dict(os.environ, LC_ALL="C", GIT_CONFIG_GLOBAL="/dev/null",
                       GIT_CONFIG_NOSYSTEM="1", GIT_TERMINAL_PROMPT="0")
    try:
        # Grupo propio para matar también a sus hijos.  No sesión propia: con
        # sched_autogroup activado tendría otro autogroup, con la prioridad normal.
        process = subprocess.Popen(
            command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, env=environment, process_group=0,
            preexec_fn=die_with_parent)
    except OSError as error:
        raise DeployError(f"no se pudo ejecutar «{name}»: {error}") from error
    with process:
        try:
            output, _ = process.communicate(timeout=timeout)
        except subprocess.TimeoutExpired as expired:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)
            # Un nieto en otro grupo podría no soltar la tubería.
            output = expired.output or b""
            with contextlib.suppress(subprocess.TimeoutExpired):
                output, _ = process.communicate(timeout=10)
            raise DeployError(f"«{name}» no terminó en {timeout} s\n"
                              + output.decode(errors="replace")) from expired
    output = output.decode(errors="replace")
    if process.returncode:
        raise DeployError(f"«{name}» falló (código {process.returncode})\n{output}")
    return output


def lower_priority(pid):
    """CPU y disco solo cuando nadie más los quiera.  pid 0 es este proceso."""
    os.sched_setscheduler(pid, os.SCHED_IDLE, os.sched_param(0))
    os.setpriority(os.PRIO_PROCESS, pid, 19)
    if LIBC.syscall(IOPRIO_SET, 1, pid, IOPRIO_IDLE):  # 1: un proceso
        raise OSError(ctypes.get_errno(), "ioprio_set")
    # Solo hace falta con sched_autogroup activado (el X260 lo desactiva): entonces lo
    # anterior solo cuenta dentro de la sesión y hay que bajar también la sesión entera.
    Path(f"/proc/{pid or 'self'}/autogroup").write_text("19")


def guix_daemons(proc):
    for entry in proc.glob("[0-9]*"):
        with contextlib.suppress(OSError):  # el proceso puede haber terminado
            if (entry / "comm").read_text().strip() == "guix-daemon":
                yield int(entry.name)


# --- integración continua y kernel -----------------------------------------

def fetch_check_runs(url, commit, timeout):
    """Todos los checks del commit.  url es la plantilla con {commit}."""
    page = url.format(commit=commit) + "?per_page=100"
    found = []
    try:
        for _ in range(MAX_CHECK_PAGES):
            request = urllib.request.Request(page, headers={
                "Accept": "application/vnd.github+json", "User-Agent": "x260-deploy"})
            with HTTP.open(request, timeout=timeout) as response:
                body = json.load(response)
                link = response.headers.get("Link", "")
            if not (isinstance(body, dict) and isinstance(body.get("check_runs"), list)
                    and isinstance(body.get("total_count"), int)):
                raise DeployError("GitHub respondió algo inesperado sobre los checks")
            found += body["check_runs"]
            following = re.search(r'<([^>]*)>;\s*rel="next"', link)
            if not following:
                if len(found) < body["total_count"]:
                    raise DeployError("GitHub no devolvió todos los checks")
                return found
            page = following[1]
    except HTTP_ERRORS as error:
        raise DeployError(f"no se pudieron consultar los checks: {error}") from error
    raise DeployError("demasiadas páginas de checks")


def checks_problem(check_runs):
    """Por qué no están en verde, o None si lo están."""
    required = {"test", "system"}
    for check in check_runs:
        if not isinstance(check, dict):
            return "un check no tiene la forma esperada"
        name = " ".join(str(check.get("name", "(sin nombre)")).split())
        if check.get("status") != "completed":
            return f"el check «{name}» no ha terminado"
        if check.get("conclusion") not in ("success", "skipped", "neutral"):
            return f"el check «{name}» terminó en {check.get('conclusion')!r}"
        app = check.get("app")
        if isinstance(app, dict) and app.get("slug") == "github-actions":
            required.discard(name)
    if required:
        return "faltan los checks de GitHub Actions: " + ", ".join(sorted(required))
    return None


def kernel_would_be_built(output):
    """¿Dice «guix build -n» que compilaría el kernel?  Lo que descarga no es .drv."""
    return bool(re.search(r"-linux-x260-\d[^/\s]*\.drv\b", output))


def packages_to_build(output):
    """Lo que «guix build -n» compilaría.  Lo que descarga o ya está no es .drv."""
    return sorted(set(re.findall(r"/gnu/store/[0-9a-z]{32}-([^/\s]+)\.drv\b", output)))


# --- servicios y comprobaciones --------------------------------------------

def parse_running_services(text):
    running, section = set(), None
    for line in text.splitlines():
        if line.endswith(":") and not line.startswith(" "):
            section = line
        elif section in ("Started:", "Running timers:") and line.startswith(" + "):
            running.add(line.split()[1])
    return running


def service_definition(file):
    """(nombres que ofrece, requisitos) de un archivo de servicio de Shepherd."""
    text = Path(file).read_text()
    found = [re.search(pattern + r" \(quote \(([^()]*)\)", text)
             for pattern in (r"(?:\bservice|#:provision)", r"#:requirement")]
    # Sin los requisitos se podría reiniciar algo de lo que depende un protegido.
    if not (all(found) and found[0][1].split()):
        raise DeployError(f"no se entiende el servicio {file}")
    return found[0][1].split(), found[1][1].split()


def system_services(system):
    """{nombre: archivo} de los servicios de Shepherd de un sistema de Guix."""
    try:
        boot = (Path(system) / "boot").read_text()
        configuration = re.search(r'"([^"]*shepherd\.conf)"', boot)
        if not configuration:
            raise DeployError(f"{system}/boot no dice dónde está shepherd.conf")
        files = re.findall(r'"([^"]*-shepherd-[^"/]*\.scm)"',
                           Path(configuration[1]).read_text())
        # El primer nombre es el que usa herd.
        services = {service_definition(file)[0][0]: file for file in files}
    except OSError as error:
        raise DeployError(f"no se pudieron leer los servicios de {system}: {error}") \
            from error
    if not services:
        raise DeployError(f"no se encontró ningún servicio en {system}")
    return services


def plan_restarts(old_systems, new, running, booted=None):
    """(a reiniciar, los que esperan a reiniciar el equipo, todo lo que caería).

    Los sistemas son como los da system_services.  booted es el arrancado: de él pueden
    quedar procesos y cambios sin aplicar.
    """
    extra = [booted] if booted else []
    # Los procesos en marcha pueden tener los requisitos de cualquiera de ellos.
    provides, requires = {}, {}
    for services in (*old_systems, new, *extra):
        for name, file in services.items():
            provisions, requirements = service_definition(file)
            provides.setdefault(name, set()).update(provisions)
            requires.setdefault(name, set()).update(requirements)

    def falling_with(name):
        """`herd restart` para también todo lo que depende de él."""
        found, pending = {name}, [name]
        while pending:
            names = provides[pending.pop()]
            more = {other for other in running - found
                    if requires.get(other, set()) & names}
            found |= more
            pending += more
        return found

    def changed(systems):
        return {name for old in systems for name in running & old.keys() & new.keys()
                if old[name] != new[name]}

    restart, reboot, stopped = set(), set(), set()
    recent = changed(old_systems)
    for name in recent | changed(extra):
        affected = falling_with(name)
        if any(n in PROTECTED or n.startswith(PROTECTED_PREFIXES) for n in affected):
            reboot.add(name)
        elif name in recent:
            restart.add(name)
            stopped |= affected
    return restart, reboot, stopped


def ssh_greets(address, timeout):
    try:
        with socket.create_connection(address, timeout=timeout) as connection:
            greeting = b""
            while len(greeting) < 4 and (data := connection.recv(4 - len(greeting))):
                greeting += data
        return greeting == b"SSH-"
    except OSError:
        return False


def web_answers(url, timeout):
    try:
        with HTTP.open(url, timeout=timeout) as response:
            return response.status == 200
    except HTTP_ERRORS:
        return False


# --- disco -----------------------------------------------------------------

def sync(path):
    descriptor = os.open(path, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def sync_tree(root):
    for directory, _, files in os.walk(root):
        for name in files:
            path = os.path.join(directory, name)
            if not os.path.islink(path):
                sync(path)
        sync(directory)


def write_durably(path, text):
    """Tras un corte queda el contenido anterior o el nuevo, nunca uno a medias."""
    temporary = path.with_name(path.name + ".tmp")
    with open(temporary, "w") as file:
        file.write(text)
        file.flush()
        os.fsync(file.fileno())
    os.replace(temporary, path)
    sync(path.parent)


def rename_durably(source, target):
    os.rename(source, target)
    sync(target.parent)


def remove(path):
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    else:
        path.unlink(missing_ok=True)


def read_marker(path):
    """La marca de un deploy sin verificar, o None."""
    try:
        marker = json.loads(path.read_bytes())
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as error:
        raise DeployError(f"no se puede leer {path}: {error}; revisar a mano") from error
    if not (isinstance(marker, dict)
            and all(isinstance(marker.get(k), str) for k in ("commit", "previous_system"))
            and all(isinstance(marker.get(k), list)
                    and all(isinstance(item, str) for item in marker[k])
                    for k in ("running", "healthy"))):
        raise DeployError(f"{path} está dañado; revisar a mano")
    return marker


# --- el deploy -------------------------------------------------------------

class Deploy:
    def __init__(self, settings, reply, run, lower_priority, sleep, now):
        self.settings, self.reply = settings, reply
        self.run, self.lower_priority = run, lower_priority
        self.sleep, self.now = sleep, now
        configuration = settings.configuration
        # Hermanos de /etc/guix-system: un renombrado no cruza sistemas de archivos.
        self.new, self.previous, self.discarded = (
            configuration.with_name(f"{configuration.name}.{suffix}")
            for suffix in ("new", "previous", "discarded"))
        self.marker = settings.state / "in-progress.json"
        self.deployed = settings.state / "deployed-commit"
        self.repository = settings.state / "repository"
        self.fallen = set()  # lo que paran los reinicios de este deploy

    def guix(self, *arguments):
        output = self.run(self.settings.guix, *arguments, timeout=GUIX_TIMEOUT)
        self.reply.say(output)
        return output

    def herd(self, *arguments):
        return self.run(self.settings.herd, *arguments, timeout=HERD_TIMEOUT)

    def git(self, *arguments):
        return self.run(self.settings.git, f"--git-dir={self.repository}", *arguments,
                        timeout=GIT_TIMEOUT).strip()

    def execute(self, request):
        self.be_nice()
        # Se mira antes de nada: sin saber cuál es la copia buena no se sigue.
        marker = read_marker(self.marker)
        good = self.configuration_copy(marker)
        if not good.is_dir():
            raise DeployError(f"no existe {good}; revisar a mano")

        commit = self.choose_commit(request)
        self.reply.say(f"comprobando los checks de {commit}")
        problem = checks_problem(fetch_check_runs(
            self.settings.checks_url, commit, self.settings.network_timeout))
        if problem:
            raise DeployError(problem)

        self.extract(commit)
        self.reply.say("comprobando que el kernel no haya que compilarlo")
        if kernel_would_be_built(self.guix(
                "build", "-n", "-L", f"{self.new}/kernel/channel", "linux-x260")):
            raise DeployError("guix compilaría el kernel linux-x260 en el X260")
        # Un commit anterior a la lista no la tiene.
        published = self.new / "published-packages.scm"
        if published.exists():
            self.reply.say("comprobando que los paquetes propios ya estén publicados")
            # Sin injertos: aplicarlos sí se hace aquí, y en segundos.
            missing = packages_to_build(
                self.guix("build", "-n", "--no-grafts", "-f", published))
            if missing:
                raise DeployError("guix compilaría en el X260: " + ", ".join(missing))
        # Antes de tocar nada: un error en la configuración no pide vuelta atrás.
        self.reply.say("compilando el sistema")
        output = self.guix("system", "build", f"{self.new}/x260.scm")

        # La última línea es el sistema compilado; antes puede haber avisos.
        self.install(commit, marker, output.strip().rpartition("\n")[2])

    def be_nice(self):
        # Quien compila es guix-daemon, no este proceso.
        for pid in (0, *guix_daemons(self.settings.proc)):
            try:
                self.lower_priority(pid)
            except OSError as error:
                self.reply.say(f"aviso: no se pudo bajar la prioridad ({pid}): {error}")

    def configuration_copy(self, marker):
        """La carpeta de la configuración verificada."""
        if marker and self.previous.exists():
            return self.previous
        return self.settings.configuration

    def choose_commit(self, request):
        self.reply.say("descargando master")
        self.run(self.settings.git, "init", "--quiet", "--bare", self.repository,
                 timeout=GIT_TIMEOUT)
        # Lo deja un fetch interrumpido; con nuestro bloqueo no hay otro en marcha.
        (self.repository / "refs/heads/master.lock").unlink(missing_ok=True)
        self.git("fetch", "--quiet", "--no-tags", self.settings.repository_url,
                 "+refs/heads/master:refs/heads/master")
        commit = (self.git("rev-parse", "--verify", "refs/heads/master")
                  if request == "master" else request)
        if not self.is_ancestor(commit, "refs/heads/master"):
            raise DeployError(f"{commit} no está en master")
        try:
            deployed = self.deployed.read_bytes().decode(errors="replace")
        except FileNotFoundError:
            return commit
        if not re.fullmatch(r"[0-9a-f]{40}\n", deployed):
            raise DeployError(f"{self.deployed} está dañado; revisar a mano")
        if not self.is_ancestor(deployed.strip(), commit):
            raise DeployError(f"{commit} no es posterior al instalado ({deployed.strip()})")
        return commit

    def is_ancestor(self, commit, descendant):
        try:
            self.git("merge-base", "--is-ancestor", commit, descendant)
        except DeployError:  # tampoco si el commit no existe
            return False
        return True

    def extract(self, commit):
        archive = self.settings.state / "tree.tar"
        self.git("archive", "--format=tar", "-o", str(archive), commit)
        remove(self.new)
        self.new.mkdir()
        self.new.chmod(0o755)
        with tarfile.open(archive) as tar:
            tar.extractall(self.new, filter="data")
        archive.unlink()

    def install(self, commit, marker, built):
        """Cambia la configuración, reconfigura y verifica; si falla, vuelve atrás."""
        if not ssh_greets(self.settings.ssh_address, self.settings.network_timeout):
            raise DeployError("el SSH local no responde: no se toca el sistema")
        current = os.path.realpath(self.settings.current_system)
        webs = {"jellyfin": self.settings.jellyfin_url,
                "grafana": self.settings.grafana_url}
        now_running = parse_running_services(self.herd("status"))
        if marker:
            # El estado de ahora es el de un deploy a medias: vale el de antes de él.
            previous_system = marker["previous_system"]
            running = set(marker["running"])
            healthy = marker["healthy"]
        else:
            previous_system = current
            running = now_running
            healthy = [name for name, url in webs.items()
                       if web_answers(url, self.settings.network_timeout)]
        for name in webs:
            if name not in healthy:
                self.reply.say(f"aviso: {name} no respondía antes: no se comprobará")
        old_services = system_services(previous_system)
        # Tras una muerte, el sistema actual puede tener algo que no es ni lo de antes
        # ni lo nuevo, y también hay que reiniciarlo.
        compare_with = [old_services, system_services(current)]
        webs = {name: url for name, url in webs.items() if name in healthy}
        try:
            booted = system_services(self.settings.booted_system)
        except DeployError as error:
            self.reply.say(f"aviso: no se mira el sistema arrancado: {error}")
            booted = None
        # Tras una muerte puede haber en marcha algo que antes no lo estaba: un reinicio
        # también lo pararía.
        alive = running | now_running
        stopped = plan_restarts(compare_with, system_services(built), alive, booted)[2]
        if "jellyfin" in stopped:
            self.check_playback()

        self.sync_new_tree()
        if marker and self.previous.exists():
            self.restore_previous()
        remove(self.previous)
        # La marca está en otro sistema de archivos: sin esto, un corte de luz podría
        # dejarla junto a la .previous antigua, que pasaría por la copia buena.
        sync(self.previous.parent)
        write_durably(self.marker, json.dumps({
            "commit": commit, "previous_system": previous_system,
            "running": sorted(running), "healthy": sorted(healthy)}))

        restart = set()
        try:
            rename_durably(self.settings.configuration, self.previous)
            rename_durably(self.new, self.settings.configuration)
            self.reply.say("reconfigurando")
            self.reconfigure()
            new_services = system_services(self.settings.current_system)
            restart, reboot, self.fallen = plan_restarts(
                compare_with, new_services, alive, booted)
            # El propio deploy, al final: antes hay que comprobar y registrar.
            itself = restart & {"github-deploy"}
            restart -= itself
            self.restart(restart)
            self.check_health(running & new_services.keys(), webs)
        except Exception as error:
            self.roll_back(error, old_services, running, webs, restart, alive, booted)

        # Primero la marca: si sobreviviera a un sistema ya verificado, el siguiente
        # deploy volvería a la carpeta anterior a este.
        try:
            self.remove_marker()
            write_durably(self.deployed, commit + "\n")
        except OSError as error:
            raise DeployError("el sistema nuevo está instalado y comprobado, pero no se "
                              f"pudo registrar: {error}") from error
        if reboot:
            self.reply.say("aviso: hace falta reiniciar el equipo para aplicar: "
                           + ", ".join(sorted(reboot)))
        installed, booted = (os.path.realpath(system / "kernel") for system in
                             (self.settings.current_system, self.settings.booted_system))
        if installed != booted:
            self.reply.say("aviso: el kernel instalado no es el que está en marcha: "
                           "hace falta reiniciar")
        if itself:
            self.restart_itself()

    def check_playback(self):
        """Reiniciar Jellyfin corta lo que se esté viendo: ante la duda, no se sigue."""
        path = self.settings.state / "jellyfin-key"
        try:
            key = path.read_bytes().decode(errors="replace").rstrip("\n")
        except OSError as error:
            raise DeployError(f"no se puede leer la clave de Jellyfin: {error}") from error
        # Comprobada aquí: un error de HTTP con una clave rara podría mostrarla.
        if not re.fullmatch(r"[A-Za-z0-9]+", key):
            raise DeployError(f"{path} no contiene una clave de Jellyfin")
        request = urllib.request.Request(
            self.settings.jellyfin_sessions_url,
            headers={"Authorization": f'MediaBrowser Token="{key}"'})
        unknown = "no se puede saber si alguien está viendo algo en Jellyfin"
        try:
            with HTTP.open(request, timeout=self.settings.network_timeout) as response:
                sessions = json.load(response)
        except HTTP_ERRORS as error:
            # Conexión rechazada: está apagado y nadie puede estar viendo nada.
            if isinstance(getattr(error, "reason", None), ConnectionRefusedError):
                return
            raise DeployError(f"{unknown}: {error}") from error
        if not (isinstance(sessions, list)
                and all(isinstance(session, dict) for session in sessions)):
            raise DeployError(f"{unknown}: respondió algo inesperado")
        # También en pausa.  Sin nombres ni títulos: la respuesta llega a GitHub.
        if any(session.get("NowPlayingItem") is not None for session in sessions):
            raise DeployError("alguien está viendo algo en Jellyfin y este deploy lo "
                              "reiniciaría: repetirlo más tarde")

    def restart_itself(self):
        """Ya sin vuelta atrás: lo instalado está comprobado y registrado."""
        try:
            self.restart({"github-deploy"})
            # Shepherd dice que fue bien aunque el servicio no arranque.
            if "github-deploy" not in parse_running_services(self.herd("status")):
                raise DeployError("no quedó en marcha")
        except DeployError as error:
            raise DeployError(
                "el sistema nuevo está instalado y comprobado, pero no se pudo reiniciar "
                f"github-deploy: ejecutar «sudo herd restart github-deploy»\n{error}") \
                from error

    def sync_new_tree(self):
        sync_tree(self.new)
        sync(self.new.parent)

    def restore_previous(self):
        """Devuelve la copia buena a su sitio; en todo momento queda entera en uno."""
        configuration = self.settings.configuration
        remove(self.discarded)
        if configuration.exists():
            rename_durably(configuration, self.discarded)
        rename_durably(self.previous, configuration)
        remove(self.discarded)

    def remove_marker(self):
        self.marker.unlink()
        sync(self.marker.parent)

    def reconfigure(self):
        self.guix("system", "reconfigure", f"{self.settings.configuration}/x260.scm")

    def restart(self, names):
        for name in sorted(names):
            self.reply.say(f"reiniciando {name}")
            self.reply.say(self.herd("restart", name))

    def check_health(self, services, webs):
        self.reply.say("comprobando servicios, SSH y webs")
        # Un servicio puede arrancar y morir a los pocos segundos: no basta con que
        # salga bien una vez.
        # Los que terminan solos pueden estar en marcha al empezar (recién arrancado el
        # equipo): que acaben no es un servicio caído.
        services = services - self.settings.run_once
        deadline = self.now() + self.settings.health_timeout
        good_since = last = None
        while True:
            problem = self.health_problem(services, webs)
            if problem is None:
                try:
                    pids = self.main_pids(services & self.fallen)
                except DeployError as error:
                    problem = str(error)
                else:
                    # El que muere y Shepherd relanza sin parar casi siempre parece en marcha.
                    changed = [n for n in pids if last and n in last and pids[n] != last[n]]
                    if changed:
                        problem = "servicios que no paran de morir: " + ", ".join(changed)
                    last = pids
            if problem is None:
                if good_since is None:
                    good_since = self.now()
                if self.now() - good_since >= self.settings.health_settle:
                    return
            else:
                good_since = None
                # El límite no corta un periodo bueno que aún no ha terminado.
                if self.now() >= deadline:
                    raise DeployError(problem)
            self.sleep(self.settings.health_interval)

    def main_pids(self, names):
        """{servicio: proceso}; None en los que no tienen, como los temporizadores."""
        found = {}
        for name in sorted(names):
            match = re.search(r"Main PID: (\d+)", self.herd("status", name))
            found[name] = match and match[1]
        return found

    def health_problem(self, services, webs):
        timeout = self.settings.network_timeout
        try:
            down = services - parse_running_services(self.herd("status"))
        except DeployError as error:
            return str(error)
        if down:
            return "servicios parados: " + ", ".join(sorted(down))
        if not ssh_greets(self.settings.ssh_address, timeout):
            return "el SSH local no responde"
        for name, url in webs.items():
            if not web_answers(url, timeout):
                return f"{name} no responde"
        return None

    def roll_back(self, error, old_services, running, webs, restarted, alive,
                  booted):
        """Instala la copia buena.  Siempre termina en DeployError.

        «guix system roll-back» no sirve: solo tiene efecto al reiniciar.
        """
        reason = describe(self.reply, error)
        self.reply.say(f"ha fallado, se vuelve atrás: {reason}")
        try:
            restart = set(restarted)
            # Lo que la configuración fallida llegó a cambiar.
            try:
                current = system_services(self.settings.current_system)
                again, _, fallen = plan_restarts([old_services], current, alive, booted)
                restart |= again
                self.fallen |= fallen
                # El que está en marcha aún es el de antes.
                restart.discard("github-deploy")
            except DeployError as unreadable:
                self.reply.say(str(unreadable))
            if self.previous.exists():
                self.restore_previous()
            self.reconfigure()
            self.restart(restart)
            self.check_health(running & old_services.keys(), webs)
            self.remove_marker()
        except Exception as second:
            raise DeployError(f"{reason}; la vuelta atrás también falló "
                              f"({describe(self.reply, second)}): hay que entrar a mano") \
                from second
        raise DeployError(f"{reason}; se hizo la vuelta atrás y queda instalado el "
                          "sistema anterior") from error


def describe(reply, error):
    """El motivo en una línea; el detalle se manda aparte."""
    if not isinstance(error, DeployError):
        reply.say("".join(traceback.format_exception(error)))
        return f"error inesperado: {type(error).__name__}: {error}"
    lines = str(error).splitlines() or ["error sin explicación"]
    reply.say("\n".join(lines[1:]))
    return lines[0]


@contextlib.contextmanager
def exclusive(path):
    with open(path, "a") as file:
        try:
            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise DeployError("ya hay otro deploy en marcha") from error
        yield


def serve(connection, settings, run=run, lower_priority=lower_priority,
          sleep=time.sleep, now=time.monotonic):
    reply = Reply(connection, settings)
    try:
        request = read_request(connection, settings.request_timeout)
        with exclusive(settings.state / "lock"):
            reply.say(f"deploy pedido: {request}")
            Deploy(settings, reply, run, lower_priority, sleep, now).execute(request)
    except Exception as error:
        reply.result(describe(reply, error))
        return 1
    reply.result()
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    for name in ("--guix", "--herd", "--git"):
        parser.add_argument(name, required=True)
    parser.add_argument("--state", type=Path, default=Settings.state)
    parser.add_argument("--log-file", type=Path, default=Settings.log_file)
    settings = Settings(**vars(parser.parse_args()))
    with socket.socket(fileno=0) as connection:
        return serve(connection, settings)


if __name__ == "__main__":
    sys.exit(main())
