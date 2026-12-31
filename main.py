import hashlib
import hmac
import logging
import os
import socket
import ssl
from urllib.parse import urlparse

from fastapi import FastAPI, Header, HTTPException

logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"))
log = logging.getLogger("inter-flach-inter")
app = FastAPI(title="INTER FLACH INTER - MikroTik RouterOS 6 Bridge", version="2.0.0")

API_KEY = os.environ.get("API_KEY", "").strip()
ROUTER_HOST_RAW = os.environ.get("MIKROTIK_HOST", "").strip()
ROUTER_USER = os.environ.get("MIKROTIK_USER", "").strip()
ROUTER_PASS = os.environ.get("MIKROTIK_PASSWORD", "")
ROUTER_PORT = int(os.environ.get("MIKROTIK_PORT", "8728"))
ROUTER_USE_SSL = os.environ.get("MIKROTIK_USE_SSL", "false").lower() in ("1", "true", "yes", "on")
VERIFY_TLS = os.environ.get("MIKROTIK_VERIFY_TLS", "true").lower() in ("1", "true", "yes", "on")
ROUTER_TIMEOUT = float(os.environ.get("MIKROTIK_TIMEOUT", "15"))


def _router_host(value: str) -> str:
    if not value:
        return ""
    if "://" in value:
        return urlparse(value).hostname or ""
    return value.split("/", 1)[0].split(":", 1)[0].strip()


ROUTER_HOST = _router_host(ROUTER_HOST_RAW)


def authorize(x_api_key: str | None):
    if not API_KEY:
        raise HTTPException(503, "Falta configurar API_KEY en las variables de Render.")
    if not x_api_key or not hmac.compare_digest(x_api_key, API_KEY):
        raise HTTPException(401, "Clave API incorrecta.")


def _encode_length(length: int) -> bytes:
    if length < 0x80:
        return bytes([length])
    if length < 0x4000:
        length |= 0x8000
        return bytes([(length >> 8) & 0xFF, length & 0xFF])
    if length < 0x200000:
        length |= 0xC00000
        return bytes([(length >> 16) & 0xFF, (length >> 8) & 0xFF, length & 0xFF])
    if length < 0x10000000:
        length |= 0xE0000000
        return bytes([(length >> 24) & 0xFF, (length >> 16) & 0xFF, (length >> 8) & 0xFF, length & 0xFF])
    return b"\xF0" + length.to_bytes(4, "big")


def _recv_exact(sock: socket.socket, length: int) -> bytes:
    chunks = []
    while length:
        chunk = sock.recv(length)
        if not chunk:
            raise ConnectionError("Conexión interrumpida por MikroTik.")
        chunks.append(chunk)
        length -= len(chunk)
    return b"".join(chunks)


def _decode_length(sock: socket.socket) -> int:
    first = sock.recv(1)
    if not first:
        raise ConnectionError("MikroTik cerró la conexión.")
    c = first[0]
    if c < 0x80:
        return c
    if c < 0xC0:
        return ((c & 0x3F) << 8) | _recv_exact(sock, 1)[0]
    if c < 0xE0:
        return ((c & 0x1F) << 16) | int.from_bytes(_recv_exact(sock, 2), "big")
    if c < 0xF0:
        return ((c & 0x0F) << 24) | int.from_bytes(_recv_exact(sock, 3), "big")
    if c == 0xF0:
        return int.from_bytes(_recv_exact(sock, 4), "big")
    raise ConnectionError("Prefijo de longitud API no válido.")


def _send_sentence(sock: socket.socket, words: list[str]):
    for word in words:
        raw = word.encode("utf-8")
        sock.sendall(_encode_length(len(raw)) + raw)
    sock.sendall(b"\x00")


def _read_sentence(sock: socket.socket) -> list[str]:
    words = []
    while True:
        length = _decode_length(sock)
        if length == 0:
            return words
        words.append(_recv_exact(sock, length).decode("utf-8", errors="replace"))


def _attributes(words: list[str]) -> dict:
    attrs = {}
    for word in words[1:]:
        if word.startswith("=") and "=" in word[1:]:
            key, value = word[1:].split("=", 1)
            attrs[key] = value
    return attrs


def _read_reply(sock: socket.socket) -> list[tuple[str, dict]]:
    replies = []
    while True:
        words = _read_sentence(sock)
        if not words:
            continue
        kind, attrs = words[0], _attributes(words)
        if kind == "!re":
            replies.append((kind, attrs))
        elif kind == "!trap":
            message = attrs.get("message", "Error devuelto por MikroTik.")
            raise RuntimeError(message)
        elif kind == "!fatal":
            raise ConnectionError(attrs.get("message", "Error fatal de MikroTik."))
        elif kind == "!done":
            replies.append((kind, attrs))
            return replies


def _api_command(sock: socket.socket, command: str, *args: str) -> list[dict]:
    _send_sentence(sock, [command, *args])
    return [attrs for kind, attrs in _read_reply(sock) if kind == "!re"]


def _connect_router():
    if not all((ROUTER_HOST, ROUTER_USER, ROUTER_PASS)):
        raise HTTPException(503, "Faltan MIKROTIK_HOST, MIKROTIK_USER o MIKROTIK_PASSWORD en Render.")
    raw_sock = socket.create_connection((ROUTER_HOST, ROUTER_PORT), timeout=ROUTER_TIMEOUT)
    raw_sock.settimeout(ROUTER_TIMEOUT)
    sock = raw_sock
    if ROUTER_USE_SSL:
        context = ssl.create_default_context() if VERIFY_TLS else ssl._create_unverified_context()
        sock = context.wrap_socket(raw_sock, server_hostname=ROUTER_HOST)
    try:
        # RouterOS 6.43+ (incluido 6.49) admite autenticación directa.
        _send_sentence(sock, ["/login", f"=name={ROUTER_USER}", f"=password={ROUTER_PASS}"])
        reply = _read_reply(sock)
        done = next((attrs for kind, attrs in reply if kind == "!done"), {})
        # Compatibilidad con versiones antiguas de RouterOS 6 con challenge MD5.
        challenge = done.get("ret")
        if challenge:
            response = "00" + hashlib.md5(
                b"\x00" + ROUTER_PASS.encode("utf-8") + bytes.fromhex(challenge)
            ).hexdigest()
            _send_sentence(sock, ["/login", f"=name={ROUTER_USER}", f"=response={response}"])
            _read_reply(sock)
        return sock
    except Exception:
        sock.close()
        raise


def router_request(command: str, *args: str) -> list[dict]:
    sock = None
    try:
        sock = _connect_router()
        return _api_command(sock, command, *args)
    except HTTPException:
        raise
    except (OSError, ssl.SSLError, TimeoutError, ConnectionError) as exc:
        log.exception("No se pudo conectar con la API clásica de MikroTik")
        raise HTTPException(502, "No se pudo conectar con MikroTik por la API clásica. Revisa IP/VPN, puerto 8728 (o 8729 con SSL), usuario y firewall.") from exc
    except RuntimeError as exc:
        log.warning("MikroTik rechazó la operación: %s", exc)
        raise HTTPException(502, f"MikroTik: {exc}") from exc
    finally:
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass


@app.get("/")
def health():
    return {
        "service": "INTER FLACH INTER",
        "status": "online",
        "router_configured": bool(ROUTER_HOST and ROUTER_USER and ROUTER_PASS),
        "router_api": "classic",
        "router_port": ROUTER_PORT,
        "router_ssl": ROUTER_USE_SSL,
        "compatible_with": "RouterOS 6",
    }


@app.get("/api")
def api_health():
    return health()


@app.get("/api/pppoe/users")
def list_pppoe_users(x_api_key: str | None = Header(default=None, alias="X-API-Key")):
    authorize(x_api_key)
    rows = router_request("/ppp/secret/print")
    users = []
    for row in rows:
        users.append({
            "id": str(row.get(".id", "")),
            "username": str(row.get("name", "")),
            "comment": str(row.get("comment", "")),
            "profile": str(row.get("profile", "")),
            "disabled": str(row.get("disabled", "false")).lower() in ("true", "yes", "1"),
        })
    return {"users": users}


def _find_secret(username: str) -> dict:
    rows = router_request("/ppp/secret/print")
    match = next((row for row in rows if row.get("name") == username), None)
    if not match:
        raise HTTPException(404, "No existe ese usuario PPPoE en MikroTik.")
    if not match.get(".id"):
        raise HTTPException(502, "MikroTik no devolvió el identificador del usuario PPPoE.")
    return match


@app.post("/api/pppoe/users/{username}/disable")
def disable_pppoe_user(username: str, x_api_key: str | None = Header(default=None, alias="X-API-Key")):
    authorize(x_api_key)
    match = _find_secret(username)
    router_request("/ppp/secret/set", f"=.id={match['.id']}", "=disabled=yes")
    # Cierra también las sesiones activas para aplicar el corte inmediatamente.
    active = router_request("/ppp/active/print")
    for session in active:
        if session.get("name") == username and session.get(".id"):
            router_request("/ppp/active/remove", f"=.id={session['.id']}")
    return {"success": True, "message": f"Usuario {username} deshabilitado."}


@app.post("/api/pppoe/users/{username}/enable")
def enable_pppoe_user(username: str, x_api_key: str | None = Header(default=None, alias="X-API-Key")):
    authorize(x_api_key)
    match = _find_secret(username)
    router_request("/ppp/secret/set", f"=.id={match['.id']}", "=disabled=no")
    return {"success": True, "message": f"Usuario {username} habilitado."}
