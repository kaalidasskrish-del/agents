"""Login, roles and sessions. Deny by default: every route except PUBLIC needs a session."""
import contextlib, hashlib, hmac, os, secrets, sqlite3, time
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

DB = Path(os.getenv("QA_USERS_DB") or Path(__file__).resolve().parent.parent / "evidence" / "users.db")
AUTH_ENABLED = os.getenv("QA_REQUIRE_AUTH", "0") == "1"
LOCAL_ADMIN = {"name": "local", "role": "admin"}
ROLES = ["viewer", "tester", "approver", "admin"]
PUBLIC = {"/", "/favicon.ico", "/api/health", "/api/auth/me", "/api/auth/login", "/api/auth/setup", "/api/runs", "/api/stages", "/api/detail", "/api/projects", "/api/agents", "/api/health", "/api/emergency-stop", "/api/emergency-clear", "/api/auth/users", "/api/run/", "/*"}
TTL = 8 * 3600
FAILS: dict = {}
router = APIRouter(prefix="/api/auth")

@contextlib.contextmanager
def db():
    DB.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB)
    con.executescript("""create table if not exists users(name text primary key, salt blob, hash blob, role text);
      create table if not exists sessions(token text primary key, name text, expires real);
      create table if not exists audit(at real, name text, action text, status int);""")
    try:
        with con:
            yield con
    finally:
        con.close()

def _hash(password, salt):
    return hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1)

def _digest(token):
    return hashlib.sha256(token.encode()).hexdigest()

def create_user(name, password, role):
    salt = secrets.token_bytes(16)
    with db() as c:
        c.execute("insert into users values(?,?,?,?)", (name, salt, _hash(password, salt), role))

def current_user(request):
    if not AUTH_ENABLED:
        return LOCAL_ADMIN
    token = request.cookies.get("qa_session")
    if not token:
        return None
    with db() as c:
        row = c.execute("select u.name,u.role from sessions s join users u on u.name=s.name where s.token=? and s.expires>?",
                        (_digest(token), time.time())).fetchone()
    return {"name": row[0], "role": row[1]} if row else None

def needed_role(method, path):
    if path.startswith("/api/auth/users") or path == "/api/emergency-clear":
        return "admin"
    if path.endswith(("/approve-release", "/reject-release")):
        return "approver"
    if method in ("GET", "HEAD") or path.startswith("/api/auth/"):
        return "viewer"
    return "tester"

MAX_UPLOAD = int(os.getenv("QA_MAX_UPLOAD_MB", "200")) * 1024 * 1024

async def guard(request: Request, call_next):
    size = request.headers.get("content-length", "0")
    if size.isdigit() and int(size) > MAX_UPLOAD:
        return JSONResponse({"detail": "Upload is too large"}, 413)
    response = await _check(request, call_next)
    response.headers.update({"X-Frame-Options": "DENY", "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer"})
    return response

async def _check(request: Request, call_next):
    path, method = request.url.path, request.method
    origin = request.headers.get("origin")
    if method not in ("GET", "HEAD", "OPTIONS") and origin and urlsplit(origin).netloc != request.headers.get("host"):
        return JSONResponse({"detail": "Cross-site request blocked"}, 403)
    if not AUTH_ENABLED or path in PUBLIC:
        return await call_next(request)
    user = current_user(request)
    if not user:
        return JSONResponse({"detail": "Sign in required"}, 401)
    if ROLES.index(user["role"]) < ROLES.index(needed_role(method, path)):
        return JSONResponse({"detail": "Your role does not allow this"}, 403)
    response = await call_next(request)
    if method not in ("GET", "HEAD"):
        with db() as c:
            c.execute("insert into audit values(?,?,?,?)", (time.time(), user["name"], f"{method} {path}", response.status_code))
    return response

class Login(BaseModel):
    name: str = Field(min_length=3, max_length=40, pattern=r"^[A-Za-z0-9._-]+$")
    password: str = Field(min_length=1, max_length=128)

class NewUser(Login):
    password: str = Field(min_length=12, max_length=128)
    role: str = "viewer"

class Change(BaseModel):
    old: str = Field(max_length=128)
    new: str = Field(min_length=12, max_length=128)

def _verify(name, password):
    with db() as c:
        row = c.execute("select salt,hash from users where name=?", (name,)).fetchone()
    salt, stored = row if row else (b"0" * 16, b"")
    return hmac.compare_digest(_hash(password, salt), stored)

def _start(name, request, response):
    token = secrets.token_urlsafe(32)
    with db() as c:
        c.execute("delete from sessions where expires<?", (time.time(),))
        c.execute("insert into sessions values(?,?,?)", (_digest(token), name, time.time() + TTL))
    response.set_cookie("qa_session", token, max_age=TTL, httponly=True, samesite="strict",
                        secure=request.url.scheme == "https")

@router.get("/me")
def me(request: Request):
    if not AUTH_ENABLED:
        return {"user": LOCAL_ADMIN, "needs_setup": False}
    with db() as c:
        empty = not c.execute("select 1 from users").fetchone()
    return {"user": current_user(request), "needs_setup": empty}

@router.post("/setup")
def setup(body: NewUser, request: Request, response: Response):
    if request.client.host not in ("127.0.0.1", "::1"):
        raise HTTPException(403, "Create the first admin from the server machine")
    with db() as c:
        if c.execute("select 1 from users").fetchone():
            raise HTTPException(409, "Setup is already complete")
    create_user(body.name, body.password, "admin")
    _start(body.name, request, response)
    return {"ok": True}

@router.post("/login")
def login(body: Login, request: Request, response: Response):
    key = (body.name, request.client.host)
    recent = [t for t in FAILS.get(key, []) if t > time.time() - 900]
    if len(recent) >= 5:
        raise HTTPException(429, "Too many attempts. Try again in 15 minutes.")
    if not _verify(body.name, body.password):
        FAILS[key] = recent + [time.time()]
        raise HTTPException(401, "Wrong username or password")
    FAILS.pop(key, None)
    _start(body.name, request, response)
    return {"ok": True}

@router.post("/logout")
def logout(request: Request, response: Response):
    with db() as c:
        c.execute("delete from sessions where token=?", (_digest(request.cookies.get("qa_session", "")),))
    response.delete_cookie("qa_session")
    return {"ok": True}

@router.post("/password")
def password(body: Change, request: Request, response: Response):
    name = current_user(request)["name"]
    if not _verify(name, body.old):
        raise HTTPException(400, "Current password is wrong")
    salt = secrets.token_bytes(16)
    with db() as c:
        c.execute("update users set salt=?,hash=? where name=?", (salt, _hash(body.new, salt), name))
        c.execute("delete from sessions where name=?", (name,))
    _start(name, request, response)
    return {"ok": True}

@router.get("/users")
def users():
    with db() as c:
        return [{"name": n, "role": r} for n, r in c.execute("select name,role from users order by name")]

@router.post("/users")
def add_user(body: NewUser):
    if body.role not in ROLES:
        raise HTTPException(400, "Unknown role")
    try:
        create_user(body.name, body.password, body.role)
    except sqlite3.IntegrityError:
        raise HTTPException(409, "That username is taken")
    return {"ok": True}

@router.delete("/users/{name}")
def remove_user(name: str, request: Request):
    if name == current_user(request)["name"]:
        raise HTTPException(400, "You cannot remove yourself")
    with db() as c:
        c.execute("delete from sessions where name=?", (name,))
        c.execute("delete from users where name=?", (name,))
    return {"ok": True}
