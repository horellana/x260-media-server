"""Mantiene la regla IPv6 del router apuntando a la dirección actual del equipo.

El proveedor puede cambiar el prefijo IPv6, y el router (Huawei HG8145B7N) solo
admite reglas hacia una dirección fija.  Este programa se ejecuta cada pocos
minutos y solo entra al router si la dirección cambió desde la última vez.

Solo modifica una regla que ya existe, buscada por nombre; nunca crea ni borra.

El router bloquea el acceso tras 3 contraseñas erróneas y la cuenta es
compartida, así que si rechaza la contraseña no se vuelve a intentar hasta que
alguien reescriba el archivo que la contiene.
"""
import argparse
import base64
import http.client
import ipaddress
import json
import os
import re
import socket
import sys
import time
from pathlib import Path
from urllib.parse import urlencode

PAGE = "/html/bbsp/ipv6portmapping/ipv6portmapping.asp"
ANONYMOUS = "Cookie=body:Language:english:id=-1"
RETRY_SECONDS = 3600
GLOBAL = ipaddress.ip_network("2000::/3")
RULE_DOMAIN = re.compile(r"InternetGatewayDevice\.[\w.]+\.X_HW_IPv6\.PortForward\.\d+")


class SyncError(Exception):
    """Fallo recuperable: se reintenta más tarde."""


class LoginRejected(Exception):
    """El router no aceptó la contraseña: no reintentar."""


class Router:
    def __init__(self, host, port=80, timeout=10):
        self.host, self.port, self.timeout = host, port, timeout
        self.cookie = ANONYMOUS

    def request(self, method, path, fields=None):
        headers = {"Cookie": self.cookie, "Referer": f"http://{self.host}/"}
        body = None
        if fields is not None:
            headers["Content-Type"] = "application/x-www-form-urlencoded"
            body = urlencode(fields)
        conn = http.client.HTTPConnection(self.host, self.port, timeout=self.timeout)
        try:
            conn.request(method, path, body, headers)
            response = conn.getresponse()
            text = response.read().decode("utf-8-sig", "replace")
            cookie = response.getheader("Set-Cookie")
        except (OSError, http.client.HTTPException) as e:
            raise SyncError(f"el router no respondió a {path.split('?')[0]}: "
                            f"{type(e).__name__}") from e
        finally:
            conn.close()
        if response.status >= 400:
            raise SyncError(f"HTTP {response.status} en {path.split('?')[0]}")
        if cookie:
            self.cookie = cookie.split(";")[0]
        return text

    def login_token(self):
        """Pasos previos que no gastan ningún intento de contraseña."""
        page = self.request("GET", "/")
        for name, limit in (("LockLeftTime", 1), ("LoginTimes", 2)):
            m = re.search(rf"var {name} = '(\d+)'", page)
            if m and int(m[1]) >= limit:
                raise SyncError(f"el router acumula intentos fallidos ({name}={m[1]})")
        token = self.request("POST", "/asp/GetRandCount.asp", {}).strip()
        if not re.fullmatch(r"\w{8,}", token):
            raise SyncError("el router no entregó el token de inicio de sesión")
        return token

    def login(self, user, password, token):
        self.request("POST", "/login.cgi", {
            "UserName": user,
            "PassWord": base64.b64encode(password.encode()).decode(),
            "Language": "english",
            "x.X_HW_Token": token})
        index = self.request("GET", "/index.asp")
        if "txt_Password" in index or "logout.cgi" not in index:
            raise LoginRejected

    def rule(self, name):
        """Devuelve (regla, token) leyendo la página de reglas."""
        page = self.request("GET", PAGE)
        token = re.search(r'id="(?:hw)?onttoken"\s+value="(\w+)"', page)
        if not token:
            raise SyncError("la página de reglas no tiene el formato esperado")
        found = []
        for args in re.findall(r'new stPortMap\(("[^)]*")\)', page):
            values = [re.sub(r"\\x([0-9a-fA-F]{2})", lambda m: chr(int(m[1], 16)), v)
                      for v in re.findall(r'"([^"]*)"', args)]
            if len(values) == 6 and values[5] == name:
                found.append(dict(zip(("domain", "enabled", "client", "remote",
                                       "remote_range", "name"), values)))
        if len(found) != 1:
            raise SyncError(f"hay {len(found)} reglas llamadas {name}; se esperaba 1")
        if not RULE_DOMAIN.fullmatch(found[0]["domain"]):
            raise SyncError("la regla tiene un identificador inesperado")
        return found[0], token[1]

    def set_client(self, name, address):
        """Apunta la regla a address y confirma que quedó.  Dice si cambió."""
        rule, token = self.rule(name)
        if same_address(rule["client"], address):
            return False
        # Los puertos no se envían: así el router conserva los que tiene.
        self.request("POST", f"/complex.cgi?x={rule['domain']}&RequestFile={PAGE[1:]}", {
            "x.Enabled": rule["enabled"],
            "x.Description": rule["name"],
            "x.InternalClient": address,
            "x.RemoteHost": rule["remote"],
            "x.RemoteHostRange": rule["remote_range"],
            "x.X_HW_Token": token})
        if not same_address(self.rule(name)[0]["client"], address):
            raise SyncError("el router no guardó la dirección nueva")
        return True

    def logout(self):
        page = self.request("GET", PAGE)
        token = re.search(r'id="(?:hw)?onttoken"\s+value="(\w+)"', page)
        self.request("POST", "/logout.cgi?RequestFile=html/logout.html",
                     {"x.X_HW_Token": token[1] if token else ""})


def same_address(a, b):
    try:
        return ipaddress.ip_address(a) == ipaddress.ip_address(b)
    except ValueError:
        return False


def current_address():
    """Dirección IPv6 con la que el equipo sale a Internet, o None.

    connect() en UDP no envía nada: solo hace que el kernel elija el origen."""
    with socket.socket(socket.AF_INET6, socket.SOCK_DGRAM) as s:
        try:
            s.connect(("2606:4700:4700::1111", 53))
        except OSError:
            return None
        address = ipaddress.ip_address(s.getsockname()[0])
    return str(address) if address in GLOBAL else None


def load_state(path):
    try:
        state = json.loads(path.read_text())
        return state if isinstance(state, dict) else {}
    except (FileNotFoundError, ValueError):
        return {}               # sin estado basta con volver a comprobar la regla


def save_state(path, state):
    tmp = path.with_suffix(".tmp")
    with open(tmp, "w") as f:
        json.dump(state, f)
        f.flush()
        os.fsync(f.fileno())
    tmp.replace(path)


def sync(router, user, rule, directory, address=current_address, settle=60,
         now=time.time, sleep=time.sleep, log=print):
    """Una pasada.  Devuelve el código de salida."""
    state_file, password_file = directory / "state.json", directory / "password"
    state = load_state(state_file)
    wanted = address()
    if wanted is None or wanted == state.get("address"):
        return 0
    try:
        password = password_file.read_text().rstrip("\r\n")
        stamp = password_file.stat().st_mtime_ns
    except FileNotFoundError:
        password = ""
    if not password:
        log(f"falta la contraseña del router en {password_file}")
        return 1
    if state.get("rejected") == stamp:
        log("el router rechazó esta contraseña; no se reintenta hasta reescribirla")
        return 1
    if now() < state.get("retry_at", 0):
        return 0
    # Al arrancar o renovar hay direcciones de paso: esperar a que se asiente.
    sleep(settle)
    if address() != wanted:
        log("la dirección aún está cambiando; se revisa en la próxima pasada")
        return 0

    def remember(**changes):
        for key in ("rejected", "retry_at"):
            state.pop(key, None)
        state.update(changes)
        save_state(state_file, state)

    try:
        token = router.login_token()
        # Antes de enviar la contraseña: si el proceso muere a mitad, la espera
        # ya está anotada y no se encadenan intentos.
        remember(retry_at=now() + RETRY_SECONDS)
        try:
            router.login(user, password, token)
        except LoginRejected:
            remember(rejected=stamp)
            log("el router rechazó la contraseña; no se reintenta hasta reescribirla")
            return 1
        try:
            changed = router.set_client(rule, wanted)
        finally:
            try:
                router.logout()
            except SyncError as e:
                log(f"no se pudo cerrar la sesión del router: {e}")
        remember(address=wanted)
    except SyncError as e:
        remember(retry_at=now() + RETRY_SECONDS)
        log(f"{e}; se reintenta en una hora")
        return 1
    log(f"regla {rule}: " + (f"actualizada a {wanted}" if changed
                             else f"ya apuntaba a {wanted}"))
    return 0


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--host", required=True)
    p.add_argument("--user", required=True)
    p.add_argument("--rule", required=True)
    p.add_argument("--directory", type=Path, required=True)
    a = p.parse_args()
    return sync(Router(a.host), a.user, a.rule, a.directory)


if __name__ == "__main__":
    sys.exit(main())
