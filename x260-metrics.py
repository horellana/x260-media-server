"""Métricas del X260 que node-exporter no da, en formato de texto de Prometheus.

    x260-metrics.py SALIDA --smartctl RUTA --herd RUTA
                    --nft RUTA --services a,b --pool RUTA --pool-disks /mnt/x,/mnt/y
                    [--import PREFIJO=RUTA]...

- Pausas de disco: mira /proc/diskstats cada segundo.  Las medias las ocultan.
- Consumo (RAPL), que solo puede leer root.
- Tiempo del procesador en cada estado de reposo (C1 a C10).
- Tiempo que trabaja cada motor de la gráfica (contadores de i915, solo root) y su
  temperatura.
- SMART, servicios de Shepherd y discos del pool.
- Red: tráfico por servicio y bloqueos (contadores de nftables), y conexiones
  abiertas por servicio y dispositivo.
- Métricas de programas sin privilegios (los subtítulos), filtradas, en subtitles.prom junto
  a SALIDA: node-exporter no lee sus carpetas, donde podrían publicar cualquier serie o
  estropear el resto.
"""
import argparse
import ctypes
import glob
import ipaddress
import json
import math
import mmap
import os
import pwd
import re
import stat
import struct
import subprocess
import threading
import time

STALL = 2  # segundos sin completar nada, con operaciones pendientes
SMART_EVERY = 600
SMART_SLOW = 10  # segundos; lo normal es menos de 1
SMART_RETRY = 86400
SERVICES_EVERY = 60
WRITE_EVERY = 15
GPU = "/sys/bus/event_source/devices/i915"
GPU_PCI = "/sys/class/drm/card0/device"
# "PP1 (GT) temperature in degrees (C)", bits 7:0: registro 5980h de MCHBAR (Intel
# 332688-003, 7.78), que la gráfica deja leer a partir de 0x140000.
GPU_TEMPERATURE = 0x140000 + 0x5980
# Motores de la gráfica: vcs lee y codifica vídeo; vecs lo escala.
ENGINES = {"vcs0": "video", "vecs0": "escalado", "rcs0": "3d", "bcs0": "copia"}
PORTS = {22: "ssh", 80: "web", 443: "web", 8096: "jellyfin"}
# Topes de un archivo importado.
IMPORT_BYTES = 64 * 1024
IMPORT_SERIES = 500
NAME = r"[a-zA-Z_][a-zA-Z0-9_]*"
SAMPLE = re.compile(rf"({NAME})(?:\{{([^{{}}]*)\}})? "
                    r"(-?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)", re.ASCII)
TYPE = re.compile(rf"# TYPE ({NAME}) (counter|gauge)", re.ASCII)
LABEL = re.compile(r'(state|source|result|kind|process)="[a-z0-9_.-]{1,64}"')


def read(path):
    with open(path) as f:
        return f.read().strip()


def parse_diskstats(text):
    """{disco: (operaciones completadas, pendientes)}, solo discos enteros."""
    disks = {}
    for line in text.splitlines():
        f = line.split()
        if len(f) < 14 or not re.fullmatch(r"sd[a-z]+|nvme\d+n\d+", f[2]):
            continue
        n = [int(x) for x in f[3:]]
        done = n[0] + n[4] + sum(n[i] for i in (11, 15) if i < len(n))
        disks[f[2]] = (done, n[8])
    return disks


class Stalls:
    """Acumula las pausas de cada disco."""

    def __init__(self):
        self.last, self.current, self.count, self.seconds = {}, {}, {}, {}

    def sample(self, disks, elapsed):
        for gone in set(self.last) - set(disks):
            self.last.pop(gone)
            self.current.pop(gone, None)
        for name, (done, pending) in disks.items():
            self.count.setdefault(name, 0)
            self.seconds.setdefault(name, 0.0)
            before = self.last.get(name)
            self.last[name] = (done, pending)
            if before is None or done != before[0] or not (pending and before[1]):
                self.current[name] = 0.0
                continue
            old = self.current.get(name, 0.0)
            new = self.current[name] = old + elapsed
            if new >= STALL:
                if old < STALL:
                    self.count[name] += 1
                    self.seconds[name] += new
                else:
                    self.seconds[name] += elapsed


class Energy:
    """Convierte los contadores de RAPL, que vuelven a cero, en acumulados."""

    def __init__(self):
        self.last, self.total = {}, {}

    def sample(self, domain, value, maximum):
        before = self.last.get(domain, value)
        self.last[domain] = value
        step = value - before if value >= before else maximum - before + value
        self.total[domain] = self.total.get(domain, 0) + step


def idle_seconds(root="/sys/devices/system/cpu"):
    """{estado: segundos en reposo, sumando todos los procesadores}."""
    total = {}
    for d in glob.glob(root + "/cpu[0-9]*/cpuidle/state[0-9]*"):
        name = read(d + "/name")
        total[name] = total.get(name, 0) + int(read(d + "/time"))
    return {name: micros / 1e6 for name, micros in total.items()}


def gpu_engines(events):
    """{motor: número de su contador de tiempo ocupado}."""
    found = {}
    for engine, name in ENGINES.items():
        try:
            found[name] = int(read(f"{events}/{engine}-busy").split("=")[1], 16)
        except OSError:
            pass
    return found


def gpu_temperature(device=GPU_PCI):
    """Grados de la gráfica, o None.  Linux no los publica para Skylake: se leen del
    registro, sin escribir nunca, y solo en la gráfica del X260 (0x1916)."""
    try:
        if read(device + "/device").strip() != "0x1916":
            return None
        page = GPU_TEMPERATURE & ~(mmap.PAGESIZE - 1)
        with open(device + "/resource0", "rb", buffering=0) as f, \
             mmap.mmap(f.fileno(), mmap.PAGESIZE, prot=mmap.PROT_READ,
                       offset=page) as registers, \
             memoryview(registers) as raw, raw.cast("I") as words:
            value = words[(GPU_TEMPERATURE - page) // 4]
    except (OSError, ValueError):
        return None
    # Todo unos: la gráfica está apagada y no contesta.
    return None if value in (0, 0xffffffff) else value & 0xff


class Gpu:
    """Segundos de trabajo de cada motor.  No hay archivo en /sys que lo diga: se
    pide al kernel con perf_event_open, que Python no trae."""

    def __init__(self, device=GPU):
        self.device, self.counters = device, {}

    def open(self):
        kind = int(read(self.device + "/type"))
        libc = ctypes.CDLL(None, use_errno=True)
        for name, config in gpu_engines(self.device + "/events").items():
            # struct perf_event_attr: tipo, tamaño y contador; lo demás, a cero.
            attr = struct.pack("IIQ", kind, 112, config).ljust(112, b"\0")
            # 298: perf_event_open en x86_64.  Todo el equipo (-1), desde la CPU 0.
            fd = libc.syscall(298, ctypes.create_string_buffer(attr, 112), -1, 0, -1, 8)
            if fd < 0:
                raise OSError(ctypes.get_errno(), "perf_event_open " + name)
            self.counters[name] = fd

    def sample(self):
        # El driver puede cargar después que este programa: se reintenta.
        if not self.counters and os.path.exists(self.device):
            self.open()
        return {name: struct.unpack("Q", os.read(fd, 8))[0] / 1e9
                for name, fd in self.counters.items()}


def parse_smart(text):
    """[(métrica, etiquetas, valor)] a partir de `smartctl -j`."""
    data, out = json.loads(text or "{}"), []
    if "passed" in data.get("smart_status", {}):
        out.append(("x260_smart_passed", {}, int(data["smart_status"]["passed"])))
    if "current" in data.get("temperature", {}):
        out.append(("x260_smart_temperature_celsius", {},
                    data["temperature"]["current"]))
    if "hours" in data.get("power_on_time", {}):
        out.append(("x260_smart_power_on_hours", {}, data["power_on_time"]["hours"]))
    for row in data.get("ata_smart_attributes", {}).get("table", []):
        if row["id"] in (5, 187, 196, 197, 198, 199, 231):
            out.append(("x260_smart_attribute", {"id": row["id"], "name": row["name"]},
                        row["raw"]["value"]))
    return out


class Smart:
    """Pregunta la salud de los discos sin insistir con los que no contestan.

    Hay adaptadores USB que dejan la orden colgada 60 s, hasta que el kernel los
    reinicia.  A esos no se les vuelve a preguntar en un día o hasta que se
    reconecten (cambia su número de secuencia).
    """

    def __init__(self, ask, clock=time.monotonic):
        self.ask, self.clock, self.resume = ask, clock, {}

    def poll(self, disk, sequence):
        key = (disk, sequence)
        if self.clock() < self.resume.get(key, 0):
            return []
        # Primero "sat": hay adaptadores USB que no se reconocen solos, y el JMicron
        # de x260-data3 se toma por NVMe y se cuelga 60 s.
        for options in (("-d", "sat"), ()):
            start = self.clock()
            found = parse_smart(self.ask(disk, *options))
            seconds = self.clock() - start
            if seconds > SMART_SLOW:
                self.resume[key] = self.clock() + SMART_RETRY
                print(f"{disk} tardó {seconds:.0f} s en contestar a SMART; "
                      "no le pregunto más en un día", flush=True)
            if found or seconds > SMART_SLOW:
                return found
        return []


def parse_services(text):
    """Servicios en marcha según `herd status`."""
    running, section = set(), ""
    for line in text.splitlines():
        if line and not line[0].isspace():
            section = line
        elif section.startswith("Started") and line.strip()[:1] in "+*":
            running.add(line.strip()[2:].strip())
    return running


def parse_address(text):
    """Dirección de /proc/net/tcp*: hexadecimal, en grupos de 4 bytes al revés."""
    raw = bytes.fromhex(text)
    raw = b"".join(raw[i:i + 4][::-1] for i in range(0, len(raw), 4))
    address = ipaddress.ip_address(raw)
    return getattr(address, "ipv4_mapped", None) or address


def parse_connections(text, torrent_uid):
    """{(servicio, cliente): conexiones abiertas}.  Los pares de rtorrent son
    muchos y cambian sin parar: se cuentan juntos, sin su dirección."""
    found = {}
    for line in text.splitlines():
        f = line.split()
        if len(f) < 8 or f[3] != "01":  # 01: establecida
            continue
        client = parse_address(f[2].split(":")[0])
        if client.is_loopback:
            continue
        service = PORTS.get(int(f[1].split(":")[1], 16))
        if service:
            key = (service, str(client))
        elif int(f[7]) == torrent_uid:
            key = ("rtorrent", "")
        else:
            continue
        found[key] = found.get(key, 0) + 1
    return found


def parse_counters(text):
    """[(métrica, etiquetas, valor)] a partir de `nft -j list counters`."""
    out = []
    for item in json.loads(text or "{}").get("nftables", []):
        counter = item.get("counter")
        if not counter:
            continue
        name, _, end = counter["name"].rpartition("_")
        if name == "blocked":
            out.append(("x260_blocked_packets_total", {"origin": end},
                        counter["packets"]))
        elif name == "newpeers":
            out.append(("x260_torrent_incoming_total", {"ip": end}, counter["packets"]))
        elif end in ("in", "out"):
            out.append(("x260_net_bytes_total", {"service": name, "direction": end},
                        counter["bytes"]))
    return out


def disk_names():
    """{sda: nombre}.  sda y sdb cambian al reiniciar; las etiquetas, no."""
    names = {}
    for link in sorted(glob.glob("/dev/disk/by-label/*")):
        part = os.path.basename(os.path.realpath(link))
        disk = os.path.basename(os.path.dirname(
            os.path.realpath("/sys/class/block/" + part)))
        label = os.path.basename(link)
        if label == "x260-system":
            names[disk] = "interno"
        elif re.fullmatch(r"[\w-]+", label):
            names.setdefault(disk, label)
    return names


def render(samples):
    lines, previous = [], None
    for name, labels, value in sorted(samples, key=lambda s: s[0]):
        if name != previous:
            kind = "counter" if name.endswith("_total") else "gauge"
            lines.append(f"# TYPE {name} {kind}")
            previous = name
        text = ",".join(f'{k}="{v}"' for k, v in labels.items())
        lines.append(f"{name}{{{text}}} {value}")
    return "\n".join(lines) + "\n"


def write(path, text):
    with open(path + ".new", "w") as f:
        f.write(text)
    os.chmod(path + ".new", 0o644)
    os.rename(path + ".new", path)


def read_untrusted(path):
    """El contenido de un archivo que controla otro usuario, o ValueError u OSError.  No
    sigue enlaces, ni en el archivo ni en su carpeta, ni se queda esperando en una FIFO."""
    folder, name = os.path.split(path)
    directory = os.open(folder or ".", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    finally:
        os.close(directory)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError("no es un archivo normal")
        with open(fd, "rb", closefd=False) as f:
            data = f.read(IMPORT_BYTES + 1)
    finally:
        os.close(fd)
    if len(data) > IMPORT_BYTES:
        raise ValueError("demasiado grande")
    return data


def parse_import(data, accepts):
    """(tipos, series, líneas descartadas) de las métricas cuyo nombre vale."""
    types, series, dropped = {}, {}, 0
    for raw in data.split(b"\n"):
        line = raw.decode("ascii", "replace")
        kind, sample = TYPE.fullmatch(line), SAMPLE.fullmatch(line)
        if kind and accepts(kind[1]):
            types.setdefault(kind[1], kind[2])
            continue
        if sample and accepts(sample[1]) and math.isfinite(float(sample[3])):
            labels = sample[2].split(",") if sample[2] else []
            names = {label.split("=")[0] for label in labels}
            if len(names) == len(labels) and all(map(LABEL.fullmatch, labels)):
                series.setdefault((sample[1], tuple(sorted(labels))), sample[3])
                continue
        # Lo vacío y los comentarios (HELP, que no se copia) no cuentan.
        if line and (not line.startswith("#") or line.startswith("# TYPE ")):
            dropped += 1
    if len(series) > IMPORT_SERIES:
        raise ValueError("demasiadas series")
    return types, series, dropped


class Imports:
    """Copia a `destination` las métricas válidas de archivos que no son de fiar.  Cada uno
    solo puede publicar las de su prefijo; si dos encajan, manda el más largo."""

    def __init__(self, specs, destination):
        self.sources = [tuple(spec.split("=", 1)) for spec in specs]
        self.destination, self.warned = destination, set()

    def warn(self, path, problem):
        """Avisa una vez, hasta que el problema desaparezca.  Sin copiar contenido."""
        if problem is None:
            self.warned.discard(path)
        elif path not in self.warned:
            self.warned.add(path)
            print(f"{path}: {problem}", flush=True)

    def read(self, prefix, path):
        def accepts(name):
            fitting = [p for p, _ in self.sources if name.startswith(p)]
            return bool(fitting) and max(fitting, key=len) == prefix

        try:
            types, series, dropped = parse_import(read_untrusted(path), accepts)
        except FileNotFoundError:
            self.warn(path, None)
            return []
        except Exception as error:
            reason = getattr(error, "strerror", None) or str(error)
            self.warn(path, f"no se importa: {reason}")
            return []
        self.warn(path, f"se descartan {dropped} líneas no válidas" if dropped else None)
        lines, previous = [], None
        for (name, labels), value in sorted(series.items()):
            if name != previous and name in types:
                lines.append(f"# TYPE {name} {types[name]}")
            previous = name
            text = "{" + ",".join(labels) + "}" if labels else ""
            lines.append(f"{name}{text} {value}")
        return lines

    def collect(self):
        """Una recogida.  No falla."""
        lines = [line for source in self.sources for line in self.read(*source)]
        try:
            write(self.destination, "".join(line + "\n" for line in lines))
        except OSError as error:
            self.warn(self.destination, f"no se puede escribir: {error.strerror}")
        else:
            self.warn(self.destination, None)


def run(*command, timeout=60):
    # smartctl usa su código de salida para avisos; lo que importa es el texto.
    try:
        return subprocess.run(command, capture_output=True, text=True,
                              timeout=timeout).stdout
    except subprocess.TimeoutExpired:
        return ""


def every(seconds, function):
    """Repite en otro hilo: un disco congelado no debe parar el muestreo."""
    def loop():
        while True:
            try:
                function()
            except Exception as error:
                print(f"{function.__name__}: {error!r}", flush=True)
            time.sleep(seconds)
    threading.Thread(target=loop, daemon=True).start()


def main():
    p = argparse.ArgumentParser()
    p.add_argument("output")
    for name in ("smartctl", "herd", "nft", "services", "pool", "pool-disks"):
        p.add_argument("--" + name, required=True)
    p.add_argument("--import", dest="imports", action="append", default=[])
    a = p.parse_args()
    gpu, gpu_failed = Gpu(), False
    stalls, energy, slow = Stalls(), Energy(), {"smart": [], "services": [], "network": []}

    checker = Smart(lambda disk, *options: run(
        a.smartctl, "-j", "-i", "-H", "-A", *options, "/dev/" + disk))

    def smart():
        out = []
        for disk in parse_diskstats(read("/proc/diskstats")):
            label = {"disk": disk_names().get(disk, disk)}
            try:
                sequence = read(f"/sys/block/{disk}/diskseq")
            except OSError:  # lo acaban de desconectar
                continue
            out += [(n, {**label, **l}, v) for n, l, v in checker.poll(disk, sequence)]
        slow["smart"] = out

    def services():
        running = parse_services(run(a.herd, "status"))
        if running:
            slow["services"] = [("x260_service_up", {"service": s}, int(s in running))
                                for s in a.services.split(",")]

    def network():
        slow["network"] = []  # si algo falla, sin datos mejor que datos viejos
        try:
            uid = pwd.getpwnam("rtorrent").pw_uid
        except KeyError:
            uid = None
        connections = parse_connections(
            read("/proc/net/tcp") + "\n" + read("/proc/net/tcp6"), uid)
        slow["network"] = parse_counters(run(a.nft, "-j", "list", "counters")) + [
            ("x260_connections", {"service": s, "client": c}, n)
            for (s, c), n in connections.items()]

    every(SMART_EVERY, smart)
    every(WRITE_EVERY, network)
    every(SERVICES_EVERY, services)
    # En su hilo, para que nada de lo que lee retrase lo propio.
    every(WRITE_EVERY, Imports(
        a.imports, os.path.join(os.path.dirname(a.output), "subtitles.prom")).collect)
    last, written = time.monotonic(), 0
    while True:
        now = time.monotonic()
        disks = parse_diskstats(read("/proc/diskstats"))
        stalls.sample(disks, now - last)
        last = now
        if now - written >= WRITE_EVERY:
            written = now
            for d in glob.glob("/sys/class/powercap/intel-rapl:*"):
                try:
                    energy.sample(read(d + "/name"), int(read(d + "/energy_uj")),
                                  int(read(d + "/max_energy_range_uj")))
                except OSError:
                    pass
            try:
                branches = os.getxattr(a.pool + "/.mergerfs",
                                       "user.mergerfs.branches").decode()
            except OSError:
                branches = ""
            names = disk_names()
            out = [("x260_pool_disk_present", {"path": d},
                    int(any(b.split("=")[0] == d for b in branches.split(":"))))
                   for d in a.pool_disks.split(",")]
            for d in disks:
                label = {"disk": names.get(d, d)}
                out += [("x260_disk_stalls_total", label, stalls.count[d]),
                        ("x260_disk_stall_seconds_total", label,
                         round(stalls.seconds[d], 1))]
            out += [("x260_energy_joules_total", {"domain": k}, v / 1e6)
                    for k, v in energy.total.items()]
            out += [("x260_cpu_idle_seconds_total", {"state": k}, v)
                    for k, v in idle_seconds().items()]
            try:
                out += [("x260_gpu_busy_seconds_total", {"engine": k}, v)
                        for k, v in gpu.sample().items()]
            except OSError as error:
                if not gpu_failed:
                    print(f"gráfica: {error!r}", flush=True)
                gpu_failed = True
            degrees = gpu_temperature()
            if degrees is not None:
                out.append(("x260_gpu_temperature_celsius", {}, degrees))
            write(a.output, render(out + slow["smart"] + slow["services"] + slow["network"]))
        time.sleep(1)


if __name__ == "__main__":
    main()
