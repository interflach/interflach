import hmac
import os
import sqlite3
import time
import uuid
from pathlib import Path
from typing import Optional
from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel

app = FastAPI(title="INTER FLACH INTER - CGNAT Agent Bridge", version="2.0.0")
DB = Path(os.getenv("DATA_DIR", ".")) / "interflach_queue.sqlite3"
API_KEY = os.getenv("API_KEY", "").strip()
AGENT_KEY = os.getenv("AGENT_KEY", "").strip()


def db():
    con = sqlite3.connect(DB, timeout=20)
    con.row_factory = sqlite3.Row
    return con


def init():
    DB.parent.mkdir(parents=True, exist_ok=True)
    with db() as c:
        c.execute("CREATE TABLE IF NOT EXISTS commands (id TEXT PRIMARY KEY, action TEXT NOT NULL, username TEXT NOT NULL DEFAULT '', status TEXT NOT NULL, created REAL NOT NULL, updated REAL NOT NULL, result TEXT NOT NULL DEFAULT '')")


@app.on_event("startup")
def startup():
    init()


def check(key: Optional[str], expected: str, label: str):
    if not expected:
        raise HTTPException(503, f"Falta configurar {label} en Render.")
    if not key or not hmac.compare_digest(key, expected):
        raise HTTPException(401, "Clave no válida.")


class NewCommand(BaseModel):
    action: str
    username: str = ""


@app.get("/")
def health():
    return {"service": "INTER FLACH INTER", "status": "online", "mode": "mikrotik-polling-cgnat", "router_configured": bool(AGENT_KEY)}


@app.post("/api/commands")
def create_command(body: NewCommand, x_api_key: Optional[str] = Header(default=None, alias="X-API-Key")):
    check(x_api_key, API_KEY, "API_KEY")
    action = body.action.strip().lower()
    if action not in ("list", "enable", "disable"):
        raise HTTPException(400, "Acción no permitida.")
    username = body.username.strip()
    if action in ("enable", "disable") and (not username or any(ch in username for ch in "|~\r\n")):
        raise HTTPException(400, "Usuario PPPoE vacío o contiene caracteres no admitidos (| ~ o salto de línea).")
    cid = uuid.uuid4().hex
    now = time.time()
    with db() as c:
        c.execute("INSERT INTO commands(id,action,username,status,created,updated) VALUES(?,?,?,?,?,?)", (cid, action, username, "pending", now, now))
    return {"command_id": cid, "status": "pending"}


@app.get("/api/commands/{cid}")
def get_command(cid: str, x_api_key: Optional[str] = Header(default=None, alias="X-API-Key")):
    check(x_api_key, API_KEY, "API_KEY")
    with db() as c:
        row = c.execute("SELECT * FROM commands WHERE id=?", (cid,)).fetchone()
    if not row:
        raise HTTPException(404, "Orden no encontrada.")
    import json
    return {"command_id": cid, "status": row["status"], "result": json.loads(row["result"]) if row["result"] else None, "message": row["result"] if row["status"] == "error" else None}


@app.get("/api/agent/poll", response_class=PlainTextResponse)
def agent_poll(x_agent_key: Optional[str] = Header(default=None, alias="X-Agent-Key")):
    check(x_agent_key, AGENT_KEY, "AGENT_KEY")
    with db() as c:
        row = c.execute("SELECT * FROM commands WHERE status='pending' ORDER BY created LIMIT 1").fetchone()
        if not row:
            return "NONE"
        c.execute("UPDATE commands SET status='running',updated=? WHERE id=? AND status='pending'", (time.time(), row["id"]))
    # Protocol simple de texto para que RouterOS 6 no necesite un parser JSON.
    return f"{row['id']}|{row['action'].upper()}|{row['username']}"


@app.post("/api/agent/result")
async def agent_result(request: Request, x_agent_key: Optional[str] = Header(default=None, alias="X-Agent-Key")):
    check(x_agent_key, AGENT_KEY, "AGENT_KEY")
    payload = (await request.body()).decode("utf-8", errors="replace")
    lines = payload.splitlines()
    if not lines:
        raise HTTPException(400, "Resultado vacío.")
    parts = lines[0].split("|", 2)
    if len(parts) < 2:
        raise HTTPException(400, "Formato de resultado inválido.")
    cid, status = parts[0], parts[1]
    if status == "ERR":
        result = {"success": False, "message": parts[2] if len(parts) > 2 else "Error en MikroTik."}
        final_status = "error"
    elif status == "OK":
        result = {"success": True, "message": parts[2] if len(parts) > 2 else "Operación confirmada."}
        if len(lines) > 1:
            users = []
            for line in lines[1:]:
                p = line.split("~", 3)
                if len(p) == 4:
                    users.append({"username": p[0], "profile": p[1], "comment": p[2], "disabled": p[3].lower() == "true"})
            result["users"] = users
        final_status = "done"
    else:
        raise HTTPException(400, "Estado desconocido.")
    import json
    with db() as c:
        cur = c.execute("UPDATE commands SET status=?,result=?,updated=? WHERE id=?", (final_status, json.dumps(result, ensure_ascii=False), time.time(), cid))
        if cur.rowcount == 0:
            raise HTTPException(404, "Orden no encontrada.")
    return {"success": True}
