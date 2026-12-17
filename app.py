import os, sqlite3, csv, io, json, secrets, zlib, struct
from datetime import datetime, timedelta
from urllib.parse import urlencode
from urllib.request import urlopen, Request
from flask import Flask, request, redirect, session, render_template_string, send_from_directory, flash, Response
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.utils import secure_filename

try:
    import psycopg2
    from psycopg2.extras import RealDictCursor
except ImportError:
    psycopg2 = None
    RealDictCursor = None

BASE_DIR = "/tmp" if os.environ.get("VERCEL") else os.path.dirname(os.path.abspath(__file__))
DB = os.path.join(BASE_DIR, "dealer.db")
UPLOADS = os.path.join(BASE_DIR, "uploads")
os.makedirs(UPLOADS, exist_ok=True)

DATABASE_URL = os.environ.get("DATABASE_URL", "").strip()
USE_PG = bool(DATABASE_URL)

if USE_PG and psycopg2 is None:
    raise RuntimeError("DATABASE_URL is set, but psycopg2 is not installed. Add psycopg2-binary to requirements.txt.")

app = Flask(__name__)
app.secret_key = os.environ.get("APP_SECRET", "change-this-secret-before-sharing")
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
if os.environ.get("VERCEL"):
    app.config["SESSION_COOKIE_SECURE"] = True

ALLOWED = {"pdf", "png", "jpg", "jpeg", "webp"}

GOOGLE_CLIENT_ID = os.environ.get("GOOGLE_CLIENT_ID", "").strip()
GOOGLE_CLIENT_SECRET = os.environ.get("GOOGLE_CLIENT_SECRET", "").strip()


class DBConn:
    def __init__(self, raw_conn, is_pg):
        self._conn = raw_conn
        self.is_pg = is_pg

    def _prep(self, sql):
        return sql.replace("?", "%s") if self.is_pg else sql

    def execute(self, sql, params=()):
        q = self._prep(sql)
        if self.is_pg:
            cur = self._conn.cursor(cursor_factory=RealDictCursor)
            cur.execute(q, params)
            return cur
        return self._conn.execute(q, params)

    def executescript(self, script):
        if self.is_pg:
            cur = self._conn.cursor(cursor_factory=RealDictCursor)
            cur.execute(script)
            return cur
        return self._conn.executescript(script)

    def commit(self):
        self._conn.commit()

    def close(self):
        self._conn.close()


def db():
    if USE_PG:
        dsn = DATABASE_URL.replace("postgres://", "postgresql://", 1)
        conn = psycopg2.connect(dsn, connect_timeout=15)
        return DBConn(conn, True)
    c = sqlite3.connect(DB, timeout=15)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys = ON;")
    return DBConn(c, False)


def is_integrity_error(exc):
    if isinstance(exc, sqlite3.IntegrityError):
        return True
    if psycopg2 is not None and isinstance(exc, psycopg2.IntegrityError):
        return True
    return False


_db_initialized = False


def init():
    global _db_initialized
    if _db_initialized:
        return
    c = db()
    if USE_PG:
        c.executescript("""
        CREATE TABLE IF NOT EXISTS users(
            id SERIAL PRIMARY KEY,
            username TEXT UNIQUE,
            email TEXT UNIQUE,
            phone TEXT UNIQUE,
            password TEXT,
            role TEXT
        );
        CREATE TABLE IF NOT EXISTS vehicles(
            id SERIAL PRIMARY KEY,
            reg TEXT UNIQUE,
            make TEXT,
            model TEXT,
            year TEXT,
            km TEXT,
            purchase DOUBLE PRECISION DEFAULT 0,
            purchase_date TEXT,
            seller TEXT,
            buyer TEXT,
            sale DOUBLE PRECISION DEFAULT 0,
            sale_date TEXT,
            status TEXT DEFAULT 'In Stock',
            notes TEXT,
            created TEXT
        );
        CREATE TABLE IF NOT EXISTS expenses(
            id SERIAL PRIMARY KEY,
            vehicle_id INTEGER REFERENCES vehicles(id),
            category TEXT,
            amount DOUBLE PRECISION,
            date TEXT,
            description TEXT
        );
        CREATE TABLE IF NOT EXISTS payments(
            id SERIAL PRIMARY KEY,
            vehicle_id INTEGER REFERENCES vehicles(id),
            party TEXT,
            party_name TEXT,
            direction TEXT,
            amount DOUBLE PRECISION,
            date TEXT,
            mode TEXT,
            note TEXT
        );
        CREATE TABLE IF NOT EXISTS documents(
            id SERIAL PRIMARY KEY,
            vehicle_id INTEGER REFERENCES vehicles(id),
            party TEXT,
            title TEXT,
            filename TEXT,
            uploaded TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_vehicles_status ON vehicles(status);
        CREATE INDEX IF NOT EXISTS idx_vehicles_reg ON vehicles(reg);
        CREATE INDEX IF NOT EXISTS idx_expenses_vid ON expenses(vehicle_id);
        CREATE INDEX IF NOT EXISTS idx_payments_vid ON payments(vehicle_id);
        CREATE INDEX IF NOT EXISTS idx_documents_vid ON documents(vehicle_id);
        """)
        c.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS email TEXT")
        c.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS phone TEXT")
        c.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_users_email ON users(email)")
        c.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_users_phone ON users(phone)")
    else:
        c.execute("PRAGMA journal_mode = WAL;")
        c.executescript("""
        CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY, username TEXT UNIQUE, email TEXT UNIQUE, phone TEXT UNIQUE, password TEXT, role TEXT);
        CREATE TABLE IF NOT EXISTS vehicles(id INTEGER PRIMARY KEY, reg TEXT UNIQUE, make TEXT, model TEXT, year TEXT, km TEXT, purchase REAL DEFAULT 0, purchase_date TEXT, seller TEXT, buyer TEXT, sale REAL DEFAULT 0, sale_date TEXT, status TEXT DEFAULT 'In Stock', notes TEXT, created TEXT);
        CREATE TABLE IF NOT EXISTS expenses(id INTEGER PRIMARY KEY, vehicle_id INTEGER, category TEXT, amount REAL, date TEXT, description TEXT, FOREIGN KEY(vehicle_id) REFERENCES vehicles(id));
        CREATE TABLE IF NOT EXISTS payments(id INTEGER PRIMARY KEY, vehicle_id INTEGER, party TEXT, party_name TEXT, direction TEXT, amount REAL, date TEXT, mode TEXT, note TEXT, FOREIGN KEY(vehicle_id) REFERENCES vehicles(id));
        CREATE TABLE IF NOT EXISTS documents(id INTEGER PRIMARY KEY, vehicle_id INTEGER, party TEXT, title TEXT, filename TEXT, uploaded TEXT, FOREIGN KEY(vehicle_id) REFERENCES vehicles(id));
        CREATE INDEX IF NOT EXISTS idx_vehicles_status ON vehicles(status);
        CREATE INDEX IF NOT EXISTS idx_vehicles_reg ON vehicles(reg);
        CREATE INDEX IF NOT EXISTS idx_expenses_vid ON expenses(vehicle_id);
        CREATE INDEX IF NOT EXISTS idx_payments_vid ON payments(vehicle_id);
        CREATE INDEX IF NOT EXISTS idx_documents_vid ON documents(vehicle_id);
        """)
        cols = [row["name"] for row in c.execute("PRAGMA table_info(users)").fetchall()]
        if "email" not in cols:
            c.execute("ALTER TABLE users ADD COLUMN email TEXT")
            c.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_users_email ON users(email)")
        if "phone" not in cols:
            c.execute("ALTER TABLE users ADD COLUMN phone TEXT")
            c.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_users_phone ON users(phone)")

    owner_email = os.environ.get("OWNER_EMAIL", "").strip().lower() or None
    admin_row = c.execute("SELECT id, email FROM users WHERE username='admin'").fetchone()
    if not admin_row:
        c.execute(
            "INSERT INTO users(username,email,phone,password,role) VALUES(?,?,?,?,?)",
            ("admin", owner_email, None, generate_password_hash("ChangeMe123!"), "owner"),
        )
    elif owner_email and not admin_row["email"]:
        c.execute("UPDATE users SET email=? WHERE id=?", (owner_email, admin_row["id"]))

    c.commit()
    c.close()
    _db_initialized = True


@app.before_request
def ensure_db():
    init()


def _make_car_png(size):
    bg = (20, 43, 69, 255)
    fg = (255, 255, 255, 255)
    radius = max(8, size // 5)
    pixels = bytearray()

    def inside_rounded_rect(x, y):
        if x < radius and y < radius:
            return (x - radius) ** 2 + (y - radius) ** 2 <= radius ** 2
        if x >= size - radius and y < radius:
            return (x - (size - radius - 1)) ** 2 + (y - radius) ** 2 <= radius ** 2
        if x < radius and y >= size - radius:
            return (x - radius) ** 2 + (y - (size - radius - 1)) ** 2 <= radius ** 2
        if x >= size - radius and y >= size - radius:
            return (x - (size - radius - 1)) ** 2 + (y - (size - radius - 1)) ** 2 <= radius ** 2
        return True

    def inside_car(u, v):
        if 0.30 <= u <= 0.70 and 0.34 <= v <= 0.50:
            if not (0.34 <= u <= 0.48 and 0.38 <= v <= 0.48) and not (0.52 <= u <= 0.66 and 0.38 <= v <= 0.48):
                return True
        if 0.20 <= u <= 0.80 and 0.49 <= v <= 0.67:
            return True
        if (u - 0.33) ** 2 + (v - 0.68) ** 2 <= 0.075 ** 2:
            return False
        if (u - 0.67) ** 2 + (v - 0.68) ** 2 <= 0.075 ** 2:
            return False
        return False

    for y in range(size):
        pixels.append(0)
        v = (y + 0.5) / size
        for x in range(size):
            u = (x + 0.5) / size
            if not inside_rounded_rect(x, y):
                pixels.extend((0, 0, 0, 0))
            elif inside_car(u, v):
                pixels.extend(fg)
            else:
                pixels.extend(bg)

    def chunk(tag, data):
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack("!I", len(data)) + tag + data + struct.pack("!I", crc)

    ihdr = struct.pack("!IIBBBBB", size, size, 8, 6, 0, 0, 0)
    idat = zlib.compress(bytes(pixels), level=6)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", idat) + chunk(b"IEND", b"")


ICON_192_PNG = _make_car_png(192)
ICON_512_PNG = _make_car_png(512)

MANIFEST_JSON = json.dumps({
    "name": "New Verma Car Bazar",
    "short_name": "Verma Car Bazar",
    "description": "Used Car Dealer Management for inventory, expenses, payments, documents, and reports.",
    "start_url": "/",
    "scope": "/",
    "display": "standalone",
    "background_color": "#f3f5f8",
    "theme_color": "#142b45",
    "icons": [
        {"src": "/icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any"},
        {"src": "/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any maskable"},
        {"src": "/app-icon.svg", "sizes": "any", "type": "image/svg+xml", "purpose": "any"}
    ]
})

APP_ICON_SVG = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 128 128">
  <rect width="128" height="128" rx="28" fill="#142b45"/>
  <path d="M26 74l8-22c2-5 6-8 12-8h36c6 0 10 3 12 8l8 22h6c4 0 6 3 6 6v14c0 3-2 5-5 5h-5v-7c0-6-5-11-11-11s-11 5-11 11v7H51v-7c0-6-5-11-11-11s-11 5-11 11v7h-5c-3 0-5-2-5-5V80c0-3 2-6 6-6zm13-16l-4 14h58l-4-14H39zm1 42a7 7 0 1 0 0-14 7 7 0 0 0 0 14zm48 0a7 7 0 1 0 0-14 7 7 0 0 0 0 14z" fill="#ffffff"/>
</svg>"""

SERVICE_WORKER_JS = """
const CACHE_NAME = "verma-car-bazar-v1";
self.addEventListener("install", (event) => {
  self.skipWaiting();
});
self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys().then((keys) =>
      Promise.all(keys.filter((k) => k !== CACHE_NAME).map((k) => caches.delete(k)))
    )
  );
  self.clients.claim();
});
self.addEventListener("fetch", (event) => {
  if (event.request.method !== "GET") return;
  event.respondWith(
    fetch(event.request).catch(() => caches.match(event.request))
  );
});
"""


@app.route("/manifest.json")
def manifest():
    return Response(MANIFEST_JSON, mimetype="application/manifest+json")


@app.route("/icon-192.png")
def icon_192():
    return Response(ICON_192_PNG, mimetype="image/png")


@app.route("/icon-512.png")
def icon_512():
    return Response(ICON_512_PNG, mimetype="image/png")


@app.route("/app-icon.svg")
def app_icon():
    return Response(APP_ICON_SVG, mimetype="image/svg+xml")


@app.route("/sw.js")
def service_worker():
    return Response(SERVICE_WORKER_JS, mimetype="application/javascript", headers={"Service-Worker-Allowed": "/"})


STYLE = """
*{box-sizing:border-box}body{margin:0;background:#f3f5f8;color:#172536;font-family:Arial,sans-serif;-webkit-tap-highlight-color:transparent}
header{background:#142b45;color:#fff;padding:16px 4%;display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap}
header h1{font-size:20px;margin:0}header small{color:#c6d3e0}
main{max-width:1200px;margin:20px auto;padding:0 14px 32px}.nav{display:flex;gap:8px;flex-wrap:wrap;margin-bottom:18px}
a,button{cursor:pointer;min-height:40px}a.btn,button{border:0;border-radius:10px;padding:10px 14px;background:#e5edf5;color:#17324d;text-decoration:none;display:inline-flex;align-items:center;justify-content:center;font-size:14px}
a.active,.primary{background:#1769aa;color:white}.card{background:white;border:1px solid #e1e7ee;border-radius:14px;padding:16px;margin-bottom:14px}
.grid{display:grid;grid-template-columns:repeat(4,1fr);gap:12px}.grid-3{display:grid;grid-template-columns:repeat(3,1fr);gap:12px}
.metric{font-size:25px;font-weight:bold;margin-top:8px}.muted{color:#718096;font-size:13px}
input,select,textarea{width:100%;padding:11px 12px;border:1px solid #d5dde6;border-radius:10px;background:white;font-size:15px}
label{font-size:13px;color:#566579}.field{display:grid;gap:7px}.form{display:grid;grid-template-columns:repeat(2,1fr);gap:12px}
.filter-bar{display:grid;grid-template-columns:2fr 1fr auto;gap:10px;align-items:end}
table{width:100%;border-collapse:collapse;min-width:650px}th,td{text-align:left;padding:11px 10px;border-bottom:1px solid #edf0f4;font-size:14px}
.tablewrap{overflow-x:auto;-webkit-overflow-scrolling:touch}.pill{background:#e8f6ed;color:#167044;border-radius:20px;padding:4px 10px;font-size:12px;white-space:nowrap}
.danger{background:#fff0f0;color:#a22;border:1px solid #f3c2c2}.flash{padding:11px 13px;background:#e8f6ed;border-radius:10px;margin-bottom:12px}
.mode-tabs{display:grid;grid-template-columns:1fr 1fr;gap:8px;margin-bottom:14px}
.mode-tabs button{width:100%;text-align:center;font-weight:bold}
.google-btn{width:100%;text-align:center;background:#fff;border:1px solid #cfd8e3;color:#172536;font-weight:bold;margin-top:10px}
.divider{text-align:center;color:#718096;font-size:12px;margin:12px 0}
.actions{display:flex;gap:8px;align-items:center;flex-wrap:wrap}
.pw-wrap{position:relative;display:flex;align-items:center}
.pw-wrap input{padding-right:46px}
.pw-eye{position:absolute;right:6px;top:50%;transform:translateY(-50%);background:transparent;color:#566579;border:0;min-height:32px;width:36px;padding:4px;font-size:17px}
.forgot-link{display:inline-block;margin-top:8px;font-size:13px;color:#1769aa;text-decoration:none;text-align:right}
@media(max-width:760px){
  header{padding:14px 16px}
  header h1{font-size:18px}
  .grid,.grid-3{grid-template-columns:1fr 1fr;gap:10px}
  .metric{font-size:21px}
  .form,.filter-bar{grid-template-columns:1fr}
  main{margin:12px auto;padding:0 12px 36px}
  .nav{flex-wrap:nowrap;overflow-x:auto;-webkit-overflow-scrolling:touch;padding-bottom:6px;scrollbar-width:none}
  .nav::-webkit-scrollbar{display:none}
  .nav a.btn{flex:0 0 auto;white-space:nowrap}
}
"""

TEMPLATE = """
<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
  <meta name="theme-color" content="#142b45">
  <meta name="apple-mobile-web-app-capable" content="yes">
  <meta name="apple-mobile-web-app-status-bar-style" content="black-translucent">
  <meta name="apple-mobile-web-app-title" content="Verma Car Bazar">
  <link rel="manifest" href="/manifest.json">
  <link rel="icon" type="image/svg+xml" href="/app-icon.svg">
  <link rel="apple-touch-icon" href="/icon-192.png">
  <title>NEW VERMA CAR BAZAR</title>
  <style>{{style}}</style>
</head>
<body>
<header>
  <div><h1>NEW VERMA CAR BAZAR</h1><small>Used Car Dealer Management</small></div>
  {% if user %}<div>{{user}} · {{role}} &nbsp; <a class="btn" href="/logout">Logout</a></div>{% endif %}
</header>
<main>
  {% for m in get_flashed_messages() %}<div class="flash">{{m}}</div>{% endfor %}
  {% if user %}<nav class="nav">
  {% for name,path in [('Dashboard','/'),('Vehicles','/vehicles'),('Add Vehicle','/vehicle/new'),('Expenses','/expenses'),('Payments','/payments'),('Documents','/documents'),('Reports','/reports'),('Staff','/staff'),('Account','/account')] %}
  <a class="btn {% if request.path==path %}active{% endif %}" href="{{path}}">{{name}}</a>{% endfor %}</nav>{% endif %}
  {{body|safe}}
</main>
<script>
function togglePw(id, btn) {
  const inp = document.getElementById(id);
  if (!inp) return;
  if (inp.type === "password") {
    inp.type = "text";
    btn.textContent = "🙈";
    btn.title = "Hide password";
  } else {
    inp.type = "password";
    btn.textContent = "👁";
    btn.title = "Show password";
  }
}
if ("serviceWorker" in navigator) {
  window.addEventListener("load", function () {
    navigator.serviceWorker.register("/sw.js", { scope: "/" }).catch(function () {});
  });
}
</script>
</body>
</html>
"""


def pw_field(input_id, name, required=True, minlength=None, placeholder=""):
    req_attr = "required" if required else ""
    min_attr = f'minlength="{minlength}"' if minlength else ""
    ph_attr = f'placeholder="{placeholder}"' if placeholder else ""
    return f"""<div class="pw-wrap">
        <input id="{input_id}" type="password" name="{name}" {req_attr} {min_attr} {ph_attr}>
        <button type="button" class="pw-eye" onclick="togglePw('{input_id}', this)" title="Show password" aria-label="Toggle password visibility">👁</button>
    </div>"""


def page(body):
    return render_template_string(TEMPLATE, body=body, style=STYLE, user=session.get("user"), role=session.get("role"), request=request)


def logged():
    return bool(session.get("user"))


def can_delete():
    return session.get("user") == "admin" or session.get("role") in ("owner", "admin")


def normalize_phone(raw):
    digits = "".join(ch for ch in (raw or "") if ch.isdigit())
    return digits[-10:] if len(digits) >= 10 else digits


def delete_button_html(vid, label="Delete"):
    if not can_delete():
        return ""
    return f"""<form method="post" action="/vehicle/{vid}/delete" style="display:inline;margin:0" onsubmit="return confirm('Delete this vehicle and all its expenses, payments, and documents?');">
        <button type="submit" class="danger">{label}</button>
    </form>"""


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "GET":
        session.clear()
    mode = request.args.get("mode", "email")
    if request.method == "POST":
        mode = request.form.get("mode", "email")
        identifier = request.form["identifier"].strip().lower()
        c = db()
        if mode == "email":
            u = c.execute("SELECT * FROM users WHERE LOWER(email)=?", (identifier,)).fetchone()
        else:
            u = c.execute("SELECT * FROM users WHERE LOWER(username)=? OR LOWER(email)=?", (identifier, identifier)).fetchone()
        c.close()
        if u and check_password_hash(u["password"], request.form["password"]):
            session.clear()
            session.permanent = False
            session["user"] = u["username"]
            session["role"] = u["role"]
            return redirect("/")
        if mode == "email":
            flash("Invalid Email ID or password.")
        else:
            flash("Invalid username or password.")

    email_active = "primary" if mode == "email" else ""
    user_active = "primary" if mode != "email" else ""
    input_label = "Email ID" if mode == "email" else "Username"
    input_type = "email" if mode == "email" else "text"
    input_placeholder = "you@gmail.com" if mode == "email" else "admin"
    submit_text = "Login with Email ID" if mode == "email" else "Login with Username"

    google_html = ""
    if GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET:
        google_html = '<div class="divider">— OR —</div><a class="btn google-btn" href="/login/google">Continue with Google Mail</a>'

    return page(f"""<div class="card" style="max-width:440px;margin:30px auto">
    <h2>Staff Login</h2>
    <div class="mode-tabs">
        <button type="button" class="{email_active}" onclick="switchMode('email')">Email ID Login</button>
        <button type="button" class="{user_active}" onclick="switchMode('username')">Username Login</button>
    </div>
    <form method="post" class="field" id="loginForm">
        <input type="hidden" name="mode" id="loginMode" value="{mode}">
        <label id="idLabel">{input_label}</label>
        <input id="idInput" name="identifier" type="{input_type}" placeholder="{input_placeholder}" required>
        <label>Password</label>
        {pw_field("login_pw", "password", required=True)}
        <a class="forgot-link" href="/forgot-password">Forgot Password?</a>
        <button class="primary" id="submitBtn">{submit_text}</button>
    </form>
    {google_html}
    </div>
    <script>
    function switchMode(m) {{
        document.getElementById('loginMode').value = m;
        const btns = document.querySelectorAll('.mode-tabs button');
        btns[0].className = m === 'email' ? 'primary' : '';
        btns[1].className = m === 'username' ? 'primary' : '';
        document.getElementById('idLabel').textContent = m === 'email' ? 'Email ID' : 'Username';
        const inp = document.getElementById('idInput');
        inp.type = m === 'email' ? 'email' : 'text';
        inp.placeholder = m === 'email' ? 'you@gmail.com' : 'admin';
        document.getElementById('submitBtn').textContent = m === 'email' ? 'Login with Email ID' : 'Login with Username';
    }}
    </script>""")


@app.route("/forgot-password", methods=["GET", "POST"])
def forgot_password():
    step = request.args.get("step", "request")
    if request.method == "POST":
        action = request.form.get("action", "request")
        if action == "request":
            identifier = request.form.get("identifier", "").strip()
            ident_lower = identifier.lower()
            ident_phone = normalize_phone(identifier)

            c = db()
            u = None
            if "@" in ident_lower:
                u = c.execute("SELECT * FROM users WHERE LOWER(email)=?", (ident_lower,)).fetchone()
            elif ident_phone:
                rows = c.execute("SELECT * FROM users WHERE phone IS NOT NULL").fetchall()
                for r in rows:
                    if normalize_phone(r["phone"]) == ident_phone:
                        u = r
                        break
            c.close()

            if not u:
                flash("No account found matching that Email ID or Phone Number.")
                return redirect("/forgot-password")

            otp = f"{secrets.randbelow(900000) + 100000}"
            session["reset_uid"] = u["id"]
            session["reset_otp"] = otp
            session["reset_exp"] = (datetime.utcnow() + timedelta(minutes=10)).isoformat()
            flash(f"Verification code generated for {u['username']}: {otp} (valid for 10 minutes).")
            return redirect("/forgot-password?step=reset")

        if action == "reset":
            uid = session.get("reset_uid")
            otp_saved = session.get("reset_otp")
            exp_str = session.get("reset_exp")
            otp_in = request.form.get("otp", "").strip()
            new_pw = request.form.get("new_password", "")
            confirm_pw = request.form.get("confirm_password", "")

            if not uid or not otp_saved or not exp_str or datetime.utcnow() > datetime.fromisoformat(exp_str):
                session.pop("reset_uid", None)
                session.pop("reset_otp", None)
                session.pop("reset_exp", None)
                flash("Reset session expired. Please request a new code.")
                return redirect("/forgot-password")
            if otp_in != otp_saved:
                flash("Invalid verification code.")
                return redirect("/forgot-password?step=reset")
            if len(new_pw) < 8:
                flash("Password must be at least 8 characters.")
                return redirect("/forgot-password?step=reset")
            if new_pw != confirm_pw:
                flash("Passwords do not match.")
                return redirect("/forgot-password?step=reset")

            c = db()
            c.execute("UPDATE users SET password=? WHERE id=?", (generate_password_hash(new_pw), uid))
            c.commit()
            c.close()

            session.pop("reset_uid", None)
            session.pop("reset_otp", None)
            session.pop("reset_exp", None)
            flash("Password reset successfully. Please log in with your new password.")
            return redirect("/login")

    if step == "reset" and session.get("reset_uid"):
        return page(f"""<div class="card" style="max-width:440px;margin:30px auto">
        <h2>Reset Password</h2>
        <p class="muted">Enter the 6-digit verification code and your new password.</p>
        <form method="post" class="field">
            <input type="hidden" name="action" value="reset">
            <label>Verification Code (6 digits)</label>
            <input name="otp" inputmode="numeric" maxlength="6" placeholder="123456" required>
            <label>New Password</label>
            {pw_field("reset_new_pw", "new_password", required=True, minlength=8)}
            <label>Confirm New Password</label>
            {pw_field("reset_confirm_pw", "confirm_password", required=True, minlength=8)}
            <button class="primary">Update Password</button>
            <a class="forgot-link" href="/login">Back to Login</a>
        </form></div>""")

    return page("""<div class="card" style="max-width:440px;margin:30px auto">
    <h2>Forgot Password</h2>
    <p class="muted">Enter your registered <b>Email ID</b> or <b>10-digit Phone Number</b> to reset your password.</p>
    <form method="post" class="field">
        <input type="hidden" name="action" value="request">
        <label>Email ID or Phone Number</label>
        <input name="identifier" placeholder="you@gmail.com or 9876543210" required>
        <button class="primary">Get Verification Code</button>
        <a class="forgot-link" href="/login">Back to Login</a>
    </form></div>""")


@app.route("/login/google")
def login_google():
    if not (GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET):
        flash("Google OAuth is not configured.")
        return redirect("/login")
    state = secrets.token_urlsafe(24)
    session["oauth_state"] = state
    redirect_uri = request.url_root.rstrip("/") + "/login/google/callback"
    params = urlencode({
        "client_id": GOOGLE_CLIENT_ID,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": "openid email profile",
        "state": state,
        "prompt": "select_account",
    })
    return redirect("https://accounts.google.com/o/oauth2/v2/auth?" + params)


@app.route("/login/google/callback")
def login_google_callback():
    if request.args.get("state") != session.pop("oauth_state", None):
        flash("Invalid login state. Please try again.")
        return redirect("/login")
    code = request.args.get("code")
    if not code:
        flash("Google login was cancelled.")
        return redirect("/login")
    redirect_uri = request.url_root.rstrip("/") + "/login/google/callback"
    token_data = urlencode({
        "code": code,
        "client_id": GOOGLE_CLIENT_ID,
        "client_secret": GOOGLE_CLIENT_SECRET,
        "redirect_uri": redirect_uri,
        "grant_type": "authorization_code",
    }).encode()
    try:
        req = Request("https://oauth2.googleapis.com/token", data=token_data, headers={"Content-Type": "application/x-www-form-urlencoded"})
        tokens = json.loads(urlopen(req, timeout=10).read().decode())
        info_req = Request("https://www.googleapis.com/oauth2/v3/userinfo", headers={"Authorization": f"Bearer {tokens['access_token']}"})
        profile = json.loads(urlopen(info_req, timeout=10).read().decode())
    except Exception:
        flash("Could not verify Google account.")
        return redirect("/login")

    email = (profile.get("email") or "").strip().lower()
    if not email or not profile.get("email_verified"):
        flash("Google email not verified.")
        return redirect("/login")

    c = db()
    u = c.execute("SELECT * FROM users WHERE LOWER(email)=?", (email,)).fetchone()
    c.close()
    if not u:
        flash(f"No staff account is linked to {email}. Sign in with Username Login and add this email in Account or Staff first.")
        return redirect("/login")
    session.clear()
    session.permanent = False
    session["user"] = u["username"]
    session["role"] = u["role"]
    return redirect("/")


@app.route("/logout")
def logout():
    session.clear()
    return redirect("/login")


@app.before_request
def protect():
    if request.endpoint in ("login", "forgot_password", "login_google", "login_google_callback", "manifest", "app_icon", "icon_192", "icon_512", "service_worker", "static"):
        return None
    if not logged():
        return redirect("/login")


@app.route("/account", methods=["GET", "POST"])
def account():
    c = db()
    u = c.execute("SELECT * FROM users WHERE username=?", (session["user"],)).fetchone()
    if request.method == "POST":
        new_email = request.form.get("email", "").strip().lower() or None
        new_phone = normalize_phone(request.form.get("phone", "")) or None
        new_pw = request.form.get("new_password", "")
        cur_pw = request.form.get("current_password", "")
        if not check_password_hash(u["password"], cur_pw):
            flash("Current password is incorrect.")
        else:
            try:
                if new_pw:
                    c.execute("UPDATE users SET email=?, phone=?, password=? WHERE id=?", (new_email, new_phone, generate_password_hash(new_pw), u["id"]))
                else:
                    c.execute("UPDATE users SET email=?, phone=? WHERE id=?", (new_email, new_phone, u["id"]))
                c.commit()
                flash("Account settings saved. You can now use Email ID Login and Forgot Password with Email or Phone.")
                u = c.execute("SELECT * FROM users WHERE id=?", (u["id"],)).fetchone()
            except Exception as exc:
                if is_integrity_error(exc):
                    flash("That email or phone number is already linked to another user.")
                else:
                    raise
    c.close()
    return page(f"""<div class="card" style="max-width:520px"><h2>My Account</h2>
    <p class="muted">Link your Email ID and Phone Number here so you can log in and use <b>Forgot Password</b>.</p>
    <form method="post" class="field">
        <label>Username</label><input value="{u['username']}" disabled>
        <label>Email ID</label><input type="email" name="email" value="{u['email'] or ''}" placeholder="vermapriyank730@gmail.com" required>
        <label>Phone Number (for Forgot Password)</label><input type="tel" name="phone" value="{u['phone'] or ''}" placeholder="9876543210">
        <label>Current Password (required to save)</label>
        {pw_field("acc_cur_pw", "current_password", required=True)}
        <label>New Password (leave blank to keep current)</label>
        {pw_field("acc_new_pw", "new_password", required=False, minlength=8)}
        <button class="primary">Save Email, Phone & Password</button>
    </form></div>""")


@app.route("/")
def home():
    c = db()
    stats = c.execute("""
        SELECT
            COUNT(*) AS total,
            COALESCE(SUM(CASE WHEN status='In Stock' THEN 1 ELSE 0 END), 0) AS in_stock,
            COALESCE(SUM(CASE WHEN status='Sold' THEN 1 ELSE 0 END), 0) AS sold,
            COALESCE(SUM(purchase), 0) AS invest,
            COALESCE(SUM(CASE WHEN status='Sold' THEN (sale - purchase) ELSE 0 END), 0) AS gross_sold_margin
        FROM vehicles
    """).fetchone()
    exp = c.execute("SELECT COALESCE(SUM(amount),0) AS total_exp FROM expenses").fetchone()["total_exp"]
    recent_vehicles = c.execute("SELECT * FROM vehicles ORDER BY id DESC").fetchall()
    c.close()

    n = stats["total"]
    stock = stats["in_stock"]
    sold = stats["sold"]
    invest = stats["invest"]
    profit = stats["gross_sold_margin"] - exp

    allow_del = can_delete()
    del_th = "<th>Delete</th>" if allow_del else ""
    trs = ""
    for v in recent_vehicles:
        del_td = f"<td>{delete_button_html(v['id'])}</td>" if allow_del else ""
        trs += (
            f"<tr><td>{v['id']}</td><td>{v['reg']}</td><td>{v['make']} {v['model']}</td>"
            f"<td>₹{v['purchase']:,.0f}</td><td><span class='pill'>{v['status']}</span></td>"
            f"<td><a class='btn' href='/vehicle/{v['id']}'>Open</a></td>{del_td}</tr>"
        )

    role_note = (
        "<p class='muted'>Owner/Admin access: you can view, add, edit, and delete vehicle records.</p>"
        if allow_del
        else "<p class='muted'>Staff access: you can view and add details, while delete actions are restricted to Owner/Admin.</p>"
    )

    body = f"""<h2>Dashboard</h2><div class="grid">
    <div class="card">Total Vehicles<div class="metric">{n}</div></div><div class="card">In Stock<div class="metric">{stock}</div></div>
    <div class="card">Sold Vehicles<div class="metric">{sold}</div></div><div class="card">Purchase + Expenses<div class="metric">₹{invest+exp:,.0f}</div></div></div>
    <div class="card"><h3>Estimated Profit / Loss</h3><div class="metric">₹{profit:,.0f}</div><p class="muted">Sold vehicle margins minus total expenses; detailed per-vehicle calculation is in Reports.</p></div>
    <div class="card"><h3>Vehicle Details</h3>{role_note}
    <div class="tablewrap"><table><tr><th>ID</th><th>Registration</th><th>Vehicle</th><th>Purchase</th><th>Status</th><th>Details</th>{del_th}</tr>{trs}</table></div></div>"""
    return page(body)


@app.route("/vehicles")
def vehicles():
    q = request.args.get("q", "").strip()
    status = request.args.get("status", "All").strip()
    clauses = ["(reg LIKE ? OR make LIKE ? OR model LIKE ? OR seller LIKE ? OR buyer LIKE ?)"]
    params = [f"%{q}%"] * 5
    if status in ("In Stock", "Reserved", "Sold"):
        clauses.append("status = ?")
        params.append(status)

    c = db()
    rows = c.execute(f"SELECT * FROM vehicles WHERE {' AND '.join(clauses)} ORDER BY id DESC", tuple(params)).fetchall()
    c.close()

    allow_del = can_delete()
    del_th = "<th>Delete</th>" if allow_del else ""
    trs = ""
    for v in rows:
        del_td = f"<td>{delete_button_html(v['id'])}</td>" if allow_del else ""
        trs += (
            f"<tr><td>{v['id']}</td><td>{v['reg']}</td><td>{v['make']} {v['model']}</td>"
            f"<td>{v['year'] or ''}</td><td>₹{v['purchase']:,.0f}</td><td>{v['status']}</td>"
            f"<td><a href='/vehicle/{v['id']}'>Open</a></td>{del_td}</tr>"
        )
    sel_all = "selected" if status == "All" else ""
    sel_stock = "selected" if status == "In Stock" else ""
    sel_res = "selected" if status == "Reserved" else ""
    sel_sold = "selected" if status == "Sold" else ""

    return page(f"""<div class="card"><h2>Vehicle Inventory</h2>
    <form class="filter-bar">
        <div class="field"><label>Search</label><input name="q" placeholder="Registration, model, seller, buyer" value="{q}"></div>
        <div class="field"><label>Status</label><select name="status">
            <option {sel_all}>All</option><option {sel_stock}>In Stock</option><option {sel_res}>Reserved</option><option {sel_sold}>Sold</option>
        </select></div>
        <button class="primary" type="submit">Filter</button>
    </form>
    <p><a class="btn primary" href="/vehicle/new">+ Add Vehicle</a></p>
    <div class="tablewrap"><table><tr><th>ID</th><th>Registration</th><th>Vehicle</th><th>Year</th><th>Purchase</th><th>Status</th><th></th>{del_th}</tr>{trs}</table></div></div>""")


@app.route("/vehicle/new", methods=["GET", "POST"])
def vehicle_new():
    if request.method == "POST":
        f = request.form
        c = db()
        try:
            c.execute(
                "INSERT INTO vehicles(reg,make,model,year,km,purchase,purchase_date,seller,status,notes,created) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (
                    f["reg"].strip().upper(),
                    f["make"].strip(),
                    f["model"].strip(),
                    f["year"].strip(),
                    f["km"].strip(),
                    float(f["purchase"] or 0),
                    f["purchase_date"],
                    f["seller"].strip(),
                    "In Stock",
                    f["notes"].strip(),
                    datetime.now().isoformat(),
                ),
            )
            c.commit()
            flash("Vehicle saved.")
            return redirect("/vehicles")
        except Exception as exc:
            if is_integrity_error(exc):
                flash("This registration number already exists.")
            else:
                raise
        finally:
            c.close()
    return page("""<div class="card"><h2>Add Vehicle</h2><form method="post" class="form">
    <div class="field">Registration Number<input name="reg" required></div><div class="field">Company / Make<input name="make" required></div>
    <div class="field">Model<input name="model" required></div><div class="field">Model Year<input name="year"></div>
    <div class="field">Kilometres<input name="km"></div><div class="field">Purchase Price (₹)<input type="number" step="0.01" name="purchase" required></div>
    <div class="field">Purchase Date<input type="date" name="purchase_date"></div><div class="field">Seller Name<input name="seller"></div>
    <div class="field" style="grid-column:1/-1">Notes<textarea name="notes"></textarea></div><button class="primary">Save Vehicle</button></form></div>""")


@app.route("/vehicle/<int:vid>/edit", methods=["POST"])
def vehicle_edit(vid):
    f = request.form
    c = db()
    try:
        c.execute(
            "UPDATE vehicles SET reg=?, make=?, model=?, year=?, km=?, purchase=?, purchase_date=?, seller=?, notes=? WHERE id=?",
            (
                f["reg"].strip().upper(),
                f["make"].strip(),
                f["model"].strip(),
                f["year"].strip(),
                f["km"].strip(),
                float(f["purchase"] or 0),
                f["purchase_date"],
                f["seller"].strip(),
                f["notes"].strip(),
                vid,
            ),
        )
        c.commit()
        flash("Vehicle details updated.")
    except Exception as exc:
        if is_integrity_error(exc):
            flash("Another vehicle already uses that registration number.")
        else:
            raise
    finally:
        c.close()
    return redirect(f"/vehicle/{vid}")


@app.route("/vehicle/<int:vid>/delete", methods=["POST"])
def vehicle_delete(vid):
    if not can_delete():
        flash("Access denied: only owner or admin can delete vehicle details.")
        return redirect("/")
    c = db()
    v = c.execute("SELECT * FROM vehicles WHERE id=?", (vid,)).fetchone()
    if not v:
        c.close()
        flash("Vehicle not found.")
        return redirect("/")
    docs = c.execute("SELECT filename FROM documents WHERE vehicle_id=?", (vid,)).fetchall()
    for d in docs:
        fpath = os.path.join(UPLOADS, d["filename"])
        if os.path.isfile(fpath):
            try:
                os.remove(fpath)
            except OSError:
                pass
    c.execute("DELETE FROM expenses WHERE vehicle_id=?", (vid,))
    c.execute("DELETE FROM payments WHERE vehicle_id=?", (vid,))
    c.execute("DELETE FROM documents WHERE vehicle_id=?", (vid,))
    c.execute("DELETE FROM vehicles WHERE id=?", (vid,))
    c.commit()
    c.close()
    flash(f"Deleted vehicle {v['reg']} ({v['make']} {v['model']}).")
    return redirect("/")


@app.route("/vehicle/<int:vid>", methods=["GET"])
def vehicle_detail(vid):
    c = db()
    v = c.execute("SELECT * FROM vehicles WHERE id=?", (vid,)).fetchone()
    if not v:
        c.close()
        return "Vehicle not found", 404
    ex = c.execute("SELECT * FROM expenses WHERE vehicle_id=? ORDER BY id DESC", (vid,)).fetchall()
    docs = c.execute("SELECT * FROM documents WHERE vehicle_id=? ORDER BY id DESC", (vid,)).fetchall()
    pays = c.execute("SELECT * FROM payments WHERE vehicle_id=? ORDER BY id DESC", (vid,)).fetchall()
    c.close()

    exsum = sum(x["amount"] for x in ex)
    total = v["purchase"] + exsum
    paid_sum = sum(p["amount"] for p in pays if p["direction"] == "Paid")
    recv_sum = sum(p["amount"] for p in pays if p["direction"] == "Received")
    net_cash = recv_sum - paid_sum
    est_profit = (v["sale"] or 0) - total

    rows = "".join(f"<tr><td>{x['date']}</td><td>{x['category']}</td><td>₹{x['amount']:,.0f}</td><td>{x['description'] or ''}</td></tr>" for x in ex)
    docrows = "".join(f"<li><a href='/uploads/{x['filename']}' target='_blank'>{x['title']}</a> ({x['party']})</li>" for x in docs)
    payrows = "".join(f"<tr><td>{x['date']}</td><td>{x['party_name']}</td><td>{x['direction']}</td><td>₹{x['amount']:,.0f}</td><td>{x['mode']}</td></tr>" for x in pays)
    del_btn = delete_button_html(vid, "Delete Vehicle")

    return page(f"""<div class="card"><div class="actions"><h2>{v['make']} {v['model']} — {v['reg']}</h2>{del_btn}</div>
    <p><span class="pill">{v['status']}</span> &nbsp; Year: {v['year'] or '—'} | KM: {v['km'] or '—'}</p>
    <p>Seller: {v['seller'] or '—'} | Buyer: {v['buyer'] or '—'}</p>
    <div class="grid-3" style="margin:12px 0">
        <div class="card" style="margin:0">Total Cost (Purchase + Exp)<div class="metric">₹{total:,.0f}</div><div class="muted">Purchase ₹{v['purchase']:,.0f} + Exp ₹{exsum:,.0f}</div></div>
        <div class="card" style="margin:0">Payments Cashflow<div class="metric">₹{net_cash:,.0f}</div><div class="muted">Received ₹{recv_sum:,.0f} · Paid ₹{paid_sum:,.0f}</div></div>
        <div class="card" style="margin:0">Sale & Est. P/L<div class="metric">₹{est_profit:,.0f}</div><div class="muted">Sale Price: ₹{(v['sale'] or 0):,.0f}</div></div>
    </div>
    <form method="post" action="/vehicle/{vid}/sale" class="form">
        <div class="field">Buyer Name<input name="buyer" value="{v['buyer'] or ''}"></div>
        <div class="field">Sale Price<input name="sale" type="number" step="0.01" value="{v['sale'] or ''}"></div>
        <div class="field">Sale Date<input name="sale_date" type="date" value="{v['sale_date'] or ''}"></div>
        <div class="field">Status<select name="status"><option>In Stock</option><option {'selected' if v['status']=='Sold' else ''}>Sold</option><option {'selected' if v['status']=='Reserved' else ''}>Reserved</option></select></div>
        <button class="primary">Update Sale / Status</button>
    </form></div>

    <div class="card"><h3>Edit Vehicle Details</h3>
    <form method="post" action="/vehicle/{vid}/edit" class="form">
        <div class="field">Registration Number<input name="reg" value="{v['reg']}" required></div>
        <div class="field">Company / Make<input name="make" value="{v['make']}" required></div>
        <div class="field">Model<input name="model" value="{v['model']}" required></div>
        <div class="field">Model Year<input name="year" value="{v['year'] or ''}"></div>
        <div class="field">Kilometres<input name="km" value="{v['km'] or ''}"></div>
        <div class="field">Purchase Price (₹)<input type="number" step="0.01" name="purchase" value="{v['purchase']}" required></div>
        <div class="field">Purchase Date<input type="date" name="purchase_date" value="{v['purchase_date'] or ''}"></div>
        <div class="field">Seller Name<input name="seller" value="{v['seller'] or ''}"></div>
        <div class="field" style="grid-column:1/-1">Notes<textarea name="notes">{v['notes'] or ''}</textarea></div>
        <button class="primary">Save Vehicle Changes</button>
    </form></div>

    <div class="card"><h3>Add Expense</h3><form method="post" action="/expense/add" class="form"><input type="hidden" name="vehicle_id" value="{vid}"><div class="field">Category<input name="category" required placeholder="Service / Tyres / Repair"></div><div class="field">Amount<input name="amount" type="number" step="0.01" required></div><div class="field">Date<input name="date" type="date"></div><div class="field">Description<input name="description"></div><button class="primary">Save Expense</button></form><div class="tablewrap"><table><tr><th>Date</th><th>Category</th><th>Amount</th><th>Description</th></tr>{rows}</table></div></div>
    <div class="card"><h3>Payments</h3><form method="post" action="/payment/add" class="form"><input type="hidden" name="vehicle_id" value="{vid}"><div class="field">Party Type<select name="party"><option>Seller</option><option>Buyer</option><option>Other</option></select></div><div class="field">Party Name<input name="party_name" required></div><div class="field">Direction<select name="direction"><option>Paid</option><option>Received</option></select></div><div class="field">Amount<input name="amount" type="number" step="0.01" required></div><div class="field">Date<input name="date" type="date"></div><div class="field">Mode<select name="mode"><option>Cash</option><option>Bank Transfer</option><option>UPI</option><option>Cheque</option></select></div><div class="field" style="grid-column:1/-1">Note<input name="note"></div><button class="primary">Save Payment</button></form><div class="tablewrap"><table><tr><th>Date</th><th>Party</th><th>Direction</th><th>Amount</th><th>Mode</th></tr>{payrows}</table></div></div>
    <div class="card"><h3>Documents</h3><form method="post" action="/document/add" enctype="multipart/form-data" class="form"><input type="hidden" name="vehicle_id" value="{vid}"><div class="field">Document Title<input name="title" required placeholder="RC / Insurance / Seller ID"></div><div class="field">Belongs To<select name="party"><option>Vehicle</option><option>Seller</option><option>Buyer</option></select></div><div class="field">Choose Files (multiple PDFs allowed)<input type="file" name="file" multiple accept=".pdf,.png,.jpg,.jpeg,.webp" required></div><button class="primary">Upload Document(s)</button></form><ul>{docrows}</ul></div>""")


@app.route("/vehicle/<int:vid>/sale", methods=["POST"])
def sale(vid):
    f = request.form
    c = db()
    c.execute("UPDATE vehicles SET buyer=?,sale=?,sale_date=?,status=? WHERE id=?", (f["buyer"], float(f["sale"] or 0), f["sale_date"], f["status"], vid))
    c.commit()
    c.close()
    flash("Vehicle sale details updated.")
    return redirect(f"/vehicle/{vid}")


@app.route("/expense/add", methods=["POST"])
def expense_add():
    f = request.form
    c = db()
    c.execute("INSERT INTO expenses(vehicle_id,category,amount,date,description) VALUES(?,?,?,?,?)", (f["vehicle_id"], f["category"], float(f["amount"]), f["date"] or datetime.now().date().isoformat(), f["description"]))
    c.commit()
    c.close()
    flash("Expense saved.")
    return redirect(f"/vehicle/{f['vehicle_id']}")


@app.route("/payment/add", methods=["POST"])
def payment_add():
    f = request.form
    c = db()
    c.execute("INSERT INTO payments(vehicle_id,party,party_name,direction,amount,date,mode,note) VALUES(?,?,?,?,?,?,?,?)", (f["vehicle_id"], f["party"], f["party_name"], f["direction"], float(f["amount"]), f["date"] or datetime.now().date().isoformat(), f["mode"], f["note"]))
    c.commit()
    c.close()
    flash("Payment saved.")
    return redirect(f"/vehicle/{f['vehicle_id']}")


@app.route("/document/add", methods=["POST"])
def document_add():
    f = request.form
    files = [fl for fl in request.files.getlist("file") if fl and fl.filename]
    if not files:
        flash("Choose at least one file.")
        return redirect(f"/vehicle/{f['vehicle_id']}")

    base_title = f["title"].strip()
    saved_count = 0
    skipped = []
    c = db()
    for fl in files:
        name = secure_filename(fl.filename)
        ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
        if ext not in ALLOWED:
            skipped.append(fl.filename)
            continue
        safe = f"{datetime.now().strftime('%Y%m%d%H%M%S%f')}_{name}"
        fl.save(os.path.join(UPLOADS, safe))
        doc_title = base_title if len(files) == 1 else f"{base_title} - {name}"
        c.execute(
            "INSERT INTO documents(vehicle_id,party,title,filename,uploaded) VALUES(?,?,?,?,?)",
            (f["vehicle_id"], f["party"], doc_title, safe, datetime.now().isoformat()),
        )
        saved_count += 1
    c.commit()
    c.close()

    if saved_count:
        flash(f"Uploaded {saved_count} document(s).")
    if skipped:
        flash(f"Skipped unsupported file(s): {', '.join(skipped)}. Allowed: PDF, JPG, PNG, WEBP.")
    return redirect(f"/vehicle/{f['vehicle_id']}")


@app.route("/uploads/<path:name>")
def uploaded(name):
    return send_from_directory(UPLOADS, name)


@app.route("/expenses")
def expenses():
    c = db()
    rows = c.execute("SELECT e.*,v.reg,v.make,v.model FROM expenses e JOIN vehicles v ON v.id=e.vehicle_id ORDER BY e.id DESC").fetchall()
    c.close()
    trs = "".join(f"<tr><td>{r['date']}</td><td>{r['reg']}</td><td>{r['make']} {r['model']}</td><td>{r['category']}</td><td>₹{r['amount']:,.0f}</td><td>{r['description'] or ''}</td></tr>" for r in rows)
    return page(f"<div class='card'><h2>All Expenses</h2><div class='tablewrap'><table><tr><th>Date</th><th>Reg No.</th><th>Vehicle</th><th>Category</th><th>Amount</th><th>Description</th></tr>{trs}</table></div></div>")


@app.route("/payments")
def payments():
    c = db()
    rows = c.execute("SELECT p.*,v.reg FROM payments p JOIN vehicles v ON v.id=p.vehicle_id ORDER BY p.id DESC").fetchall()
    c.close()
    paid_total = sum(r["amount"] for r in rows if r["direction"] == "Paid")
    recv_total = sum(r["amount"] for r in rows if r["direction"] == "Received")
    trs = "".join(f"<tr><td>{r['date']}</td><td>{r['reg']}</td><td>{r['party_name']}</td><td>{r['direction']}</td><td>₹{r['amount']:,.0f}</td><td>{r['mode']}</td></tr>" for r in rows)
    return page(f"""<div class='card'><h2>Payment Ledger</h2>
    <p class='muted'>Total Received: <b>₹{recv_total:,.0f}</b> · Total Paid: <b>₹{paid_total:,.0f}</b> · Net Ledger Cashflow: <b>₹{(recv_total - paid_total):,.0f}</b></p>
    <div class='tablewrap'><table><tr><th>Date</th><th>Vehicle</th><th>Party</th><th>Paid / Received</th><th>Amount</th><th>Mode</th></tr>{trs}</table></div></div>""")


@app.route("/documents")
def documents():
    c = db()
    rows = c.execute("SELECT d.*,v.reg FROM documents d JOIN vehicles v ON v.id=d.vehicle_id ORDER BY d.id DESC").fetchall()
    c.close()
    trs = "".join(f"<tr><td>{r['reg']}</td><td>{r['party']}</td><td>{r['title']}</td><td><a href='/uploads/{r['filename']}' target='_blank'>Open</a></td></tr>" for r in rows)
    return page(f"<div class='card'><h2>Document Centre</h2><div class='tablewrap'><table><tr><th>Vehicle</th><th>Belongs To</th><th>Document</th><th>File</th></tr>{trs}</table></div></div>")


@app.route("/reports")
def reports():
    c = db()
    rows = c.execute("SELECT v.*,COALESCE((SELECT SUM(amount) FROM expenses e WHERE e.vehicle_id=v.id),0) AS ex FROM vehicles v ORDER BY v.id DESC").fetchall()
    c.close()
    trs = "".join(f"<tr><td>{r['reg']}</td><td>{r['make']} {r['model']}</td><td>₹{r['purchase']:,.0f}</td><td>₹{r['ex']:,.0f}</td><td>₹{r['sale']:,.0f}</td><td>₹{(r['sale']-r['purchase']-r['ex']):,.0f}</td><td>{r['status']}</td></tr>" for r in rows)
    return page(f"<div class='card'><h2>Vehicle Profit / Loss Report</h2><div class='tablewrap'><table><tr><th>Reg No.</th><th>Vehicle</th><th>Purchase</th><th>Expenses</th><th>Sale</th><th>Profit / Loss</th><th>Status</th></tr>{trs}</table></div><p><a class='btn primary' href='/export.csv'>Download CSV Report</a></p></div>")


@app.route("/export.csv")
def export():
    q = request.args.get("q", "").strip()
    status = request.args.get("status", "All").strip()
    clauses = ["(v.reg LIKE ? OR v.make LIKE ? OR v.model LIKE ? OR v.seller LIKE ? OR v.buyer LIKE ?)"]
    params = [f"%{q}%"] * 5
    if status in ("In Stock", "Reserved", "Sold"):
        clauses.append("v.status = ?")
        params.append(status)

    c = db()
    rows = c.execute(
        f"SELECT v.reg,v.make,v.model,v.year,v.purchase,v.sale,v.status,COALESCE((SELECT SUM(amount) FROM expenses e WHERE e.vehicle_id=v.id),0) AS expenses FROM vehicles v WHERE {' AND '.join(clauses)} ORDER BY v.id DESC",
        tuple(params),
    ).fetchall()
    c.close()
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(["Registration", "Make", "Model", "Year", "Purchase", "Sale", "Status", "Expenses", "Profit/Loss"])
    for r in rows:
        w.writerow([r["reg"], r["make"], r["model"], r["year"], r["purchase"], r["sale"], r["status"], r["expenses"], r["sale"] - r["purchase"] - r["expenses"]])
    return Response(out.getvalue(), mimetype="text/csv", headers={"Content-Disposition": "attachment; filename=dealer-report.csv"})


@app.route("/staff", methods=["GET", "POST"])
def staff():
    if session.get("role") not in ("owner", "admin") and session.get("user") != "admin":
        return page("<div class='card'><h2>Access restricted</h2><p>Only owner or admin can manage staff accounts.</p></div>")
    if request.method == "POST":
        f = request.form
        email = f.get("email", "").strip().lower() or None
        phone = normalize_phone(f.get("phone", "")) or None
        role = f["role"] if f["role"] in ("staff", "manager", "admin") else "staff"
        try:
            c = db()
            c.execute(
                "INSERT INTO users(username,email,phone,password,role) VALUES(?,?,?,?,?)",
                (f["username"].strip(), email, phone, generate_password_hash(f["password"]), role),
            )
            c.commit()
            c.close()
            flash("Staff user created.")
        except Exception as exc:
            if is_integrity_error(exc):
                flash("Username, email, or phone already exists.")
            else:
                raise
    c = db()
    users = c.execute("SELECT username,email,phone,role FROM users ORDER BY id").fetchall()
    c.close()
    trs = "".join(f"<tr><td>{u['username']}</td><td>{u['email'] or '—'}</td><td>{u['phone'] or '—'}</td><td>{u['role']}</td></tr>" for u in users)
    return page(f"""<div class="card"><h2>Staff Accounts</h2><form method="post" class="form">
    <div class="field">Username<input name="username" required></div>
    <div class="field">Email (optional)<input type="email" name="email" placeholder="user@example.com"></div>
    <div class="field">Phone Number (optional)<input type="tel" name="phone" placeholder="9876543210"></div>
    <div class="field">Temporary Password{pw_field("staff_pw", "password", required=True, minlength=8)}</div>
    <div class="field">Role<select name="role"><option value="staff">Staff</option><option value="manager">Manager</option><option value="admin">Admin</option></select></div>
    <button class="primary">Create Staff Login</button></form></div>
    <div class="card"><h3>Users</h3><table><tr><th>Username</th><th>Email</th><th>Phone</th><th>Role</th></tr>{trs}</table></div>""")


if __name__ == "__main__":
    host = "0.0.0.0" if os.environ.get("ALLOW_LAN") == "1" else "127.0.0.1"
    app.run(host=host, port=5000, debug=False)
