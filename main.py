import os
import hmac
import uuid
import logging
from urllib.parse import quote
from typing import Any

import requests
from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel
from requests.auth import HTTPBasicAuth

logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"))
log = logging.getLogger("inter-flach-inter")
app = FastAPI(title="INTER FLACH INTER - MikroTik Bridge", version="1.1.0")

API_KEY = os.environ.get("API_KEY", "").strip()
ROUTER_HOST = os.environ.get("MIKROTIK_HOST", "").strip().rstrip("/")
ROUTER_USER = os.environ.get("MIKROTIK_USER", "").strip()
ROUTER_PASS = os.environ.get("MIKROTIK_PASSWORD", "")
VERIFY_TLS = os.environ.get("MIKROTIK_VERIFY_TLS", "true").lower() in ("1", "true", "yes", "on")
ROUTER_ROS_VERSION = os.environ.get("MIKROTIK_ROS_VERSION", "6").strip()

# Cola simple en memoria para compatibilidad con /api/commands y /agent/*
COMMANDS: dict[str, dict[str, Any]] = {}
PENDING_QUEUE: list[str] = []


class CommandCreate(BaseModel):
    action: str | None = None
    type: str | None = None
    payload: dict[str, Any] = {}


class AgentResult(BaseModel):
    command_id: str
    ok: bool = True
    result: dict[str, Any] = {}
    error: str | None = None


class PPPoEUserCreate(BaseModel):
    username: str
    password: str
    profile: str = "default"
    comment: str = ""
    service: str = "pppoe"
    disabled: bool = False


def authorize(x_api_key: str | None):
    if not API_KEY:
        raise HTTPException(503, "Falta configurar API_KEY en las variables de Render.")
    if not x_api_key or not hmac.compare_digest(x_api_key, API_KEY):
        raise HTTPException(401, "Clave API incorrecta.")


def router_request(method: str, path: str, payload=None):
    if ROUTER_ROS_VERSION.startswith("6"):
        raise HTTPException(
            501,
            "RouterOS v6.49.17 no soporta /rest nativo. Usa la cola /agent/next y /agent/result desde un agente local.",
        )
    if not all((ROUTER_HOST, ROUTER_USER, ROUTER_PASS)):
        raise HTTPException(503, "Faltan MIKROTIK_HOST, MIKROTIK_USER o MIKROTIK_PASSWORD en Render.")
    url = f"{ROUTER_HOST}/rest/{path.lstrip('/')}"
    try:
        response = requests.request(
            method,
            url,
            auth=HTTPBasicAuth(ROUTER_USER, ROUTER_PASS),
            json=payload,
            timeout=15,
            verify=VERIFY_TLS,
            headers={"Accept": "application/json"},
        )
        if response.status_code >= 400:
            log.error("RouterOS respondió %s: %s", response.status_code, response.text[:500])
            raise HTTPException(502, f"MikroTik respondió HTTP {response.status_code}.")
        if not response.content:
            return {}
        return response.json()
    except requests.RequestException as exc:
        log.exception("No se pudo contactar con RouterOS")
        raise HTTPException(502, "No se pudo conectar con MikroTik. Revisa VPN, dirección y API REST.") from exc


@app.get("/")
def health():
    return {
        "service": "INTER FLACH INTER",
        "status": "online",
        "routeros_version": ROUTER_ROS_VERSION,
        "router_configured": bool(ROUTER_HOST and ROUTER_USER and ROUTER_PASS),
    }


@app.get("/api")
def api_health():
    return health()


@app.get("/api/pppoe/users")
def list_pppoe_users(x_api_key: str | None = Header(default=None, alias="X-API-Key")):
    authorize(x_api_key)
    rows = router_request("GET", "ppp/secret")
    if not isinstance(rows, list):
        raise HTTPException(502, "Respuesta inesperada de MikroTik al consultar PPP secrets.")
    users = [
        {
            "id": str(row.get(".id", "")),
            "username": str(row.get("name", "")),
            "comment": str(row.get("comment", "")),
            "profile": str(row.get("profile", "")),
            "disabled": str(row.get("disabled", "false")).lower() == "true",
        }
        for row in rows
    ]
    return {"users": users}


@app.post("/api/pppoe/users")
def create_pppoe_user(
    body: PPPoEUserCreate,
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),
):
    authorize(x_api_key)
    cmd_id = uuid.uuid4().hex
    record = {
        "id": cmd_id,
        "status": "pending",
        "command": {"action": "create_pppoe_user", "payload": body.model_dump()},
        "result": None,
        "error": None,
    }
    COMMANDS[cmd_id] = record
    PENDING_QUEUE.append(cmd_id)
    return {"queued": True, "command_id": cmd_id, "status": "pending"}


@app.post("/api/commands")
def enqueue_command(
    body: CommandCreate,
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),
):
    authorize(x_api_key)
    cmd_id = uuid.uuid4().hex
    record = {
        "id": cmd_id,
        "status": "pending",
        "command": body.model_dump(),
        "result": None,
        "error": None,
    }
    COMMANDS[cmd_id] = record
    PENDING_QUEUE.append(cmd_id)
    return {"id": cmd_id, "command_id": cmd_id, "status": "pending"}


@app.get("/api/commands/{command_id}")
def get_command(command_id: str, x_api_key: str | None = Header(default=None, alias="X-API-Key")):
    authorize(x_api_key)
    record = COMMANDS.get(command_id)
    if not record:
        raise HTTPException(404, "Comando no encontrado.")
    return record


@app.get("/agent/next")
def agent_next(x_api_key: str | None = Header(default=None, alias="X-API-Key")):
    authorize(x_api_key)
    while PENDING_QUEUE:
        cmd_id = PENDING_QUEUE.pop(0)
        record = COMMANDS.get(cmd_id)
        if record and record["status"] == "pending":
            record["status"] = "running"
            return {"command": record}
    return {"command": None}


@app.post("/agent/result")
def agent_result(body: AgentResult, x_api_key: str | None = Header(default=None, alias="X-API-Key")):
    authorize(x_api_key)
    record = COMMANDS.get(body.command_id)
    if not record:
        raise HTTPException(404, "Comando no encontrado.")
    record["status"] = "completed" if body.ok else "failed"
    record["result"] = body.result
    record["error"] = body.error
    return {"ok": True, "command_id": body.command_id, "status": record["status"]}


@app.post("/api/pppoe/users/{username}/disable")
def disable_pppoe_user(username: str, x_api_key: str | None = Header(default=None, alias="X-API-Key")):
    authorize(x_api_key)
    rows = router_request("GET", "ppp/secret")
    match = next((r for r in rows if r.get("name") == username), None)
    if not match:
        raise HTTPException(404, "No existe ese usuario PPPoE en MikroTik.")
    router_id = match.get(".id")
    router_request("PATCH", f"ppp/secret/{quote(str(router_id), safe='')}", {"disabled": "true"})
    active = router_request("GET", "ppp/active")
    for session in active if isinstance(active, list) else []:
        if session.get("name") == username and session.get(".id"):
            router_request("DELETE", f"ppp/active/{quote(str(session['.id']), safe='')}")
    return {"success": True, "message": f"Usuario {username} deshabilitado."}


@app.post("/api/pppoe/users/{username}/enable")
def enable_pppoe_user(username: str, x_api_key: str | None = Header(default=None, alias="X-API-Key")):
    authorize(x_api_key)
    rows = router_request("GET", "ppp/secret")
    match = next((r for r in rows if r.get("name") == username), None)
    if not match:
        raise HTTPException(404, "No existe ese usuario PPPoE en MikroTik.")
    router_id = match.get(".id")
    router_request("PATCH", f"ppp/secret/{quote(str(router_id), safe='')}", {"disabled": "false"})
    return {"success": True, "message": f"Usuario {username} habilitado."}
