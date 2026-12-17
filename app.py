import os, sqlite3, csv, io, json, secrets
from datetime import datetime
from urllib.parse import urlencode
from urllib.request import urlopen, Request
from flask import Flask, request, redirect, session, render_template_string, send_from_directory, flash, Response
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.utils import secure_filename

BASE_DIR = "/tmp" if os.environ.get("VERCEL") else os.path.dirname(os.path.abspath(__file__))
DB = os.path.join(BASE_DIR, "dealer.db")
UPLOADS = os.path.join(BASE_DIR, "uploads")
os.makedirs(UPLOADS, exist_ok=True)

app = Flask(__name__)
app.secret_key = os.environ.get("APP_SECRET", "change-this-secret-before-sharing")
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
if os.environ.get("VERCEL"):
    app.config["SESSION_COOKIE_SECURE"] = True

ALLOWED = {"pdf", "png", "jpg", "jpeg", "webp"}

GOOGLE_CLIENT_ID = os.environ.get("GOOGLE_CLIENT_ID", "").strip()
GOOGLE_CLIENT_SECRET = os.environ.get("GOOGLE_CLIENT_SECRET", "").strip()

def db():
    c = sqlite3.connect(DB, timeout=15)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys = ON;")
    return c

_db_initialized = False

def init():
    global _db_initialized
    if _db_initialized:
        return
    c = db()
    c.execute("PRAGMA journal_mode = WAL;")
    c.executescript("""
    CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY, username TEXT UNIQUE, email TEXT UNIQUE, password TEXT, role TEXT);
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

    owner_email = os.environ.get("OWNER_EMAIL", "").strip().lower() or None
    admin_row = c.execute("SELECT id, email FROM users WHERE username='admin'").fetchone()
    if not admin_row:
        c.execute(
            "INSERT INTO users(username,email,password,role) VALUES(?,?,?,?)",
            ("admin", owner_email, generate_password_hash("ChangeMe123!"), "owner"),
        )
    elif owner_email and not admin_row["email"]:
        c.execute("UPDATE users SET email=? WHERE id=?", (owner_email, admin_row["id"]))

    c.commit()
    c.close()
    _db_initialized = True

@app.before_request
def ensure_db():
    init()

STYLE = """
*{box-sizing:border-box}body{margin:0;background:#f3f5f8;color:#172536;font-family:Arial,sans-serif}
header{background:#142b45;color:#fff;padding:20px 4%;display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap}
header h1{font-size:21px;margin:0}header small{color:#c6d3e0}
main{max-width:1200px;margin:22px auto;padding:0 16px}.nav{display:flex;gap:8px;flex-wrap:wrap;margin-bottom:18px}
a,button{cursor:pointer}a.btn,button{border:0;border-radius:8px;padding:10px 13px;background:#e5edf5;color:#17324d;text-decoration:none;display:inline-block;font-size:14px}
a.active,.primary{background:#1769aa;color:white}.card{background:white;border:1px solid #e1e7ee;border-radius:13px;padding:17px;margin-bottom:15px}
.grid{display:grid;grid-template-columns:repeat(4,1fr);gap:12px}.grid-3{display:grid;grid-template-columns:repeat(3,1fr);gap:12px}
.metric{font-size:26px;font-weight:bold;margin-top:8px}.muted{color:#718096;font-size:13px}
input,select,textarea{width:100%;padding:10px;border:1px solid #d5dde6;border-radius:8px;background:white}
label{font-size:13px;color:#566579}.field{display:grid;gap:8px}.form{display:grid;grid-template-columns:repeat(2,1fr);gap:12px}
.filter-bar{display:grid;grid-template-columns:2fr 1fr auto;gap:10px;align-items:end}
table{width:100%;border-collapse:collapse;min-width:650px}th,td{text-align:left;padding:10px;border-bottom:1px solid #edf0f4;font-size:14px}
.tablewrap{overflow:auto}.pill{background:#e8f6ed;color:#167044;border-radius:20px;padding:4px 9px;font-size:12px}
.danger{background:#fff0f0;color:#a22;border:1px solid #f3c2c2}.flash{padding:10px;background:#e8f6ed;border-radius:8px;margin-bottom:12px}
.mode-tabs{display:grid;grid-template-columns:1fr 1fr;gap:8px;margin-bottom:14px}
.mode-tabs button{width:100%;text-align:center;font-weight:bold}
.google-btn{width:100%;text-align:center;background:#fff;border:1px solid #cfd8e3;color:#172536;font-weight:bold;margin-top:10px}
.divider{text-align:center;color:#718096;font-size:12px;margin:12px 0}
.actions{display:flex;gap:8px;align-items:center;flex-wrap:wrap}
@media(max-width:760px){.grid,.grid-3{grid-template-columns:repeat(2,1fr)}.form,.filter-bar{grid-template-columns:1fr}main{margin:14px auto}}
"""

TEMPLATE = """
<!doctype html><html><head><meta name="viewport" content="width=device-width,initial-scale=1"><title>NEW VERMA CAR SALES</title><style>{{style}}</style></head><body>
<header><div><h1>NEW VERMA CAR SALES</h1><small>Used Car Dealer Management</small></div>{% if user %}<div>{{user}} · {{role}} &nbsp; <a class="btn" href="/logout">Logout</a></div>{% endif %}</header>
<main>{% for m in get_flashed_messages() %}<div class="flash">{{m}}</div>{% endfor %}{% if user %}<nav class="nav">
{% for name,path in [('Dashboard','/'),('Vehicles','/vehicles'),('Add Vehicle','/vehicle/new'),('Expenses','/expenses'),('Payments','/payments'),('Documents','/documents'),('Reports','/reports'),('Staff','/staff'),('Account','/account')] %}
<a class="btn {% if request.path==path %}active{% endif %}" href="{{path}}">{{name}}</a>{% endfor %}</nav>{% endif %}{{body|safe}}</main></body></html>
"""

def page(body):
    return render_template_string(TEMPLATE, body=body, style=STYLE, user=session.get("user"), role=session.get("role"), request=request)

def logged():
    return bool(session.get("user"))

def can_delete():
    return session.get("user") == "admin" or session.get("role") in ("owner", "admin")

def delete_button_html(vid, label="Delete"):
    if not can_delete():
        return ""
    return f"""<form method="post" action="/vehicle/{vid}/delete" style="display:inline;margin:0" onsubmit="return confirm('Delete this vehicle and all its expenses, payments, and documents?');">
        <button type="submit" class="danger">{label}</button>
    </form>"""

@app.route("/login", methods=["GET", "POST"])
def login():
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

    return page(f"""<div class="card" style="max-width:440px;margin:45px auto">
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
        <input type="password" name="password" required>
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
    session["user"] = u["username"]
    session["role"] = u["role"]
    return redirect("/")

@app.route("/logout")
def logout():
    session.clear()
    return redirect("/login")

@app.before_request
def protect():
    if request.endpoint not in ("login", "login_google", "login_google_callback", "static") and not logged():
        return redirect("/login")

@app.route("/account", methods=["GET", "POST"])
def account():
    c = db()
    u = c.execute("SELECT * FROM users WHERE username=?", (session["user"],)).fetchone()
    if request.method == "POST":
        new_email = request.form.get("email", "").strip().lower() or None
        new_pw = request.form.get("new_password", "")
        cur_pw = request.form.get("current_password", "")
        if not check_password_hash(u["password"], cur_pw):
            flash("Current password is incorrect.")
        else:
            try:
                if new_pw:
                    c.execute("UPDATE users SET email=?, password=? WHERE id=?", (new_email, generate_password_hash(new_pw), u["id"]))
                else:
                    c.execute("UPDATE users SET email=? WHERE id=?", (new_email, u["id"]))
                c.commit()
                flash("Account settings saved. You can now use Email ID Login.")
                u = c.execute("SELECT * FROM users WHERE id=?", (u["id"],)).fetchone()
            except sqlite3.IntegrityError:
                flash("That email is already linked to another user.")
    c.close()
    return page(f"""<div class="card" style="max-width:520px"><h2>My Account</h2>
    <p class="muted">Link your actual Email ID here so you can log in using the <b>Email ID Login</b> button.</p>
    <form method="post" class="field">
        <label>Username</label><input value="{u['username']}" disabled>
        <label>Email ID</label><input type="email" name="email" value="{u['email'] or ''}" placeholder="vermapriyank730@gmail.com" required>
        <label>Current Password (required to save)</label><input type="password" name="current_password" required>
        <label>New Password (leave blank to keep current)</label><input type="password" name="new_password" minlength="8">
        <button class="primary">Save Email & Password</button>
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
    exp = c.execute("SELECT COALESCE(SUM(amount),0) FROM expenses").fetchone()[0]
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
        except sqlite3.IntegrityError:
            flash("This registration number already exists.")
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
    except sqlite3.IntegrityError:
        flash("Another vehicle already uses that registration number.")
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
    <div class="card"><h3>Documents</h3><form method="post" action="/document/add" enctype="multipart/form-data" class="form"><input type="hidden" name="vehicle_id" value="{vid}"><div class="field">Document Title<input name="title" required placeholder="RC / Insurance / Seller ID"></div><div class="field">Belongs To<select name="party"><option>Vehicle</option><option>Seller</option><option>Buyer</option></select></div><div class="field">Choose File<input type="file" name="file" required></div><button class="primary">Upload Document</button></form><ul>{docrows}</ul></div>""")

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
    file = request.files.get("file")
    if not file or not file.filename:
        flash("Choose a file.")
        return redirect(f"/vehicle/{f['vehicle_id']}")
    name = secure_filename(file.filename)
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    if ext not in ALLOWED:
        flash("Allowed formats: PDF, JPG, PNG, WEBP.")
        return redirect(f"/vehicle/{f['vehicle_id']}")
    safe = f"{datetime.now().strftime('%Y%m%d%H%M%S%f')}_{name}"
    file.save(os.path.join(UPLOADS, safe))
    c = db()
    c.execute("INSERT INTO documents(vehicle_id,party,title,filename,uploaded) VALUES(?,?,?,?,?)", (f["vehicle_id"], f["party"], f["title"], safe, datetime.now().isoformat()))
    c.commit()
    c.close()
    flash("Document uploaded.")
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
    rows = c.execute("SELECT v.*,COALESCE((SELECT SUM(amount) FROM expenses e WHERE e.vehicle_id=v.id),0) ex FROM vehicles v ORDER BY id DESC").fetchall()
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
        f"SELECT v.reg,v.make,v.model,v.year,v.purchase,v.sale,v.status,COALESCE((SELECT SUM(amount) FROM expenses e WHERE e.vehicle_id=v.id),0) expenses FROM vehicles v WHERE {' AND '.join(clauses)} ORDER BY v.id DESC",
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
        role = f["role"] if f["role"] in ("staff", "manager", "admin") else "staff"
        try:
            c = db()
            c.execute(
                "INSERT INTO users(username,email,password,role) VALUES(?,?,?,?)",
                (f["username"].strip(), email, generate_password_hash(f["password"]), role),
            )
            c.commit()
            c.close()
            flash("Staff user created.")
        except sqlite3.IntegrityError:
            flash("Username or email already exists.")
    c = db()
    users = c.execute("SELECT username,email,role FROM users ORDER BY id").fetchall()
    c.close()
    trs = "".join(f"<tr><td>{u['username']}</td><td>{u['email'] or '—'}</td><td>{u['role']}</td></tr>" for u in users)
    return page(f"""<div class="card"><h2>Staff Accounts</h2><form method="post" class="form"><div class="field">Username<input name="username" required></div><div class="field">Email (optional)<input type="email" name="email" placeholder="user@example.com"></div><div class="field">Temporary Password<input name="password" required minlength="8"></div><div class="field">Role<select name="role"><option value="staff">Staff</option><option value="manager">Manager</option><option value="admin">Admin</option></select></div><button class="primary">Create Staff Login</button></form></div><div class="card"><h3>Users</h3><table><tr><th>Username</th><th>Email</th><th>Role</th></tr>{trs}</table></div>""")

if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5000, debug=False)
