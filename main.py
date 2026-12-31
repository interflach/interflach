import os
import hmac
import logging
from urllib.parse import quote

import requests
from fastapi import FastAPI, Header, HTTPException
from requests.auth import HTTPBasicAuth

logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"))
log=logging.getLogger("inter-flach-inter")
app=FastAPI(title="INTER FLACH INTER - MikroTik Bridge", version="1.0.0")

API_KEY=os.environ.get("API_KEY", "").strip()
ROUTER_HOST=os.environ.get("MIKROTIK_HOST", "").strip().rstrip("/")
ROUTER_USER=os.environ.get("MIKROTIK_USER", "").strip()
ROUTER_PASS=os.environ.get("MIKROTIK_PASSWORD", "")
VERIFY_TLS=os.environ.get("MIKROTIK_VERIFY_TLS", "true").lower() in ("1","true","yes","on")


def authorize(x_api_key: str | None):
    if not API_KEY:
        raise HTTPException(503, "Falta configurar API_KEY en las variables de Render.")
    if not x_api_key or not hmac.compare_digest(x_api_key, API_KEY):
        raise HTTPException(401, "Clave API incorrecta.")


def router_request(method: str, path: str, payload=None):
    if not all((ROUTER_HOST, ROUTER_USER, ROUTER_PASS)):
        raise HTTPException(503, "Faltan MIKROTIK_HOST, MIKROTIK_USER o MIKROTIK_PASSWORD en Render.")
    url=f"{ROUTER_HOST}/rest/{path.lstrip('/')}"
    try:
        response=requests.request(method, url, auth=HTTPBasicAuth(ROUTER_USER, ROUTER_PASS),
            json=payload, timeout=15, verify=VERIFY_TLS,
            headers={"Accept":"application/json"})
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
    return {"service":"INTER FLACH INTER", "status":"online", "router_configured":bool(ROUTER_HOST and ROUTER_USER and ROUTER_PASS)}


@app.get("/api")
def api_health():
    return health()


@app.get("/api/pppoe/users")
def list_pppoe_users(x_api_key: str | None = Header(default=None, alias="X-API-Key")):
    authorize(x_api_key)
    rows=router_request("GET", "ppp/secret")
    if not isinstance(rows, list):
        raise HTTPException(502, "Respuesta inesperada de MikroTik al consultar PPP secrets.")
    users=[]
    for row in rows:
        users.append({
            "id":str(row.get(".id", "")),
            "username":str(row.get("name", "")),
            "comment":str(row.get("comment", "")),
            "profile":str(row.get("profile", "")),
            "disabled":str(row.get("disabled", "false")).lower() == "true"
        })
    return {"users":users}


@app.post("/api/pppoe/users/{username}/disable")
def disable_pppoe_user(username: str, x_api_key: str | None = Header(default=None, alias="X-API-Key")):
    authorize(x_api_key)
    safe=quote(username, safe="")
    rows=router_request("GET", "ppp/secret")
    match=next((r for r in rows if r.get("name")==username), None)
    if not match:
        raise HTTPException(404, "No existe ese usuario PPPoE en MikroTik.")
    router_id=match.get(".id")
    router_request("PATCH", f"ppp/secret/{quote(str(router_id), safe='')}", {"disabled":"true"})
    # Desconecta también una sesión ya establecida, para que el corte tenga efecto inmediato.
    active=router_request("GET", "ppp/active")
    for session in active if isinstance(active, list) else []:
        if session.get("name")==username and session.get(".id"):
            router_request("DELETE", f"ppp/active/{quote(str(session['.id']), safe='')}")
    return {"success":True,"message":f"Usuario {username} deshabilitado."}


@app.post("/api/pppoe/users/{username}/enable")
def enable_pppoe_user(username: str, x_api_key: str | None = Header(default=None, alias="X-API-Key")):
    authorize(x_api_key)
    rows=router_request("GET", "ppp/secret")
    match=next((r for r in rows if r.get("name")==username), None)
    if not match:
        raise HTTPException(404, "No existe ese usuario PPPoE en MikroTik.")
    router_id=match.get(".id")
    router_request("PATCH", f"ppp/secret/{quote(str(router_id), safe='')}", {"disabled":"false"})
    return {"success":True,"message":f"Usuario {username} habilitado."}
