import os, sqlite3, csv, io
from datetime import datetime
from flask import Flask, request, redirect, session, render_template_string, send_from_directory, flash, Response
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.utils import secure_filename

BASE_DIR = "/tmp" if os.environ.get("VERCEL") else os.path.dirname(os.path.abspath(__file__))
DB = os.path.join(BASE_DIR, "dealer.db")
UPLOADS = os.path.join(BASE_DIR, "uploads")
os.makedirs(UPLOADS, exist_ok=True)

app = Flask(__name__)
app.secret_key = os.environ.get("APP_SECRET", "change-this-secret-before-sharing")
ALLOWED = {"pdf", "png", "jpg", "jpeg", "webp"}

def db():
    c = sqlite3.connect(DB)
    c.row_factory = sqlite3.Row
    return c

_db_initialized = False

def init():
    global _db_initialized
    if _db_initialized:
        return
    c = db()
    c.executescript("""
    CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY, username TEXT UNIQUE, password TEXT, role TEXT);
    CREATE TABLE IF NOT EXISTS vehicles(id INTEGER PRIMARY KEY, reg TEXT UNIQUE, make TEXT, model TEXT, year TEXT, km TEXT, purchase REAL DEFAULT 0, purchase_date TEXT, seller TEXT, buyer TEXT, sale REAL DEFAULT 0, sale_date TEXT, status TEXT DEFAULT 'In Stock', notes TEXT, created TEXT);
    CREATE TABLE IF NOT EXISTS expenses(id INTEGER PRIMARY KEY, vehicle_id INTEGER, category TEXT, amount REAL, date TEXT, description TEXT, FOREIGN KEY(vehicle_id) REFERENCES vehicles(id));
    CREATE TABLE IF NOT EXISTS payments(id INTEGER PRIMARY KEY, vehicle_id INTEGER, party TEXT, party_name TEXT, direction TEXT, amount REAL, date TEXT, mode TEXT, note TEXT);
    CREATE TABLE IF NOT EXISTS documents(id INTEGER PRIMARY KEY, vehicle_id INTEGER, party TEXT, title TEXT, filename TEXT, uploaded TEXT);
    """)
    if not c.execute("SELECT 1 FROM users WHERE username='admin'").fetchone():
        c.execute("INSERT INTO users(username,password,role) VALUES(?,?,?)", ("admin", generate_password_hash("ChangeMe123!"), "owner"))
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
a,button{cursor:pointer}a.btn,button{border:0;border-radius:8px;padding:10px 13px;background:#e5edf5;color:#17324d;text-decoration:none;display:inline-block}
a.active,.primary{background:#1769aa;color:white}.card{background:white;border:1px solid #e1e7ee;border-radius:13px;padding:17px;margin-bottom:15px}
.grid{display:grid;grid-template-columns:repeat(4,1fr);gap:12px}.metric{font-size:26px;font-weight:bold;margin-top:8px}.muted{color:#718096;font-size:13px}
input,select,textarea{width:100%;padding:10px;border:1px solid #d5dde6;border-radius:8px;background:white}
label{font-size:13px;color:#566579}.field{display:grid;gap:6px}.form{display:grid;grid-template-columns:repeat(2,1fr);gap:12px}
table{width:100%;border-collapse:collapse;min-width:650px}th,td{text-align:left;padding:10px;border-bottom:1px solid #edf0f4;font-size:14px}
.tablewrap{overflow:auto}.pill{background:#e8f6ed;color:#167044;border-radius:20px;padding:4px 9px;font-size:12px}
.danger{background:#fff0f0;color:#a22}.flash{padding:10px;background:#e8f6ed;border-radius:8px;margin-bottom:12px}
@media(max-width:760px){.grid{grid-template-columns:repeat(2,1fr)}.form{grid-template-columns:1fr}main{margin:14px auto}}
"""

TEMPLATE = """
<!doctype html><html><head><meta name="viewport" content="width=device-width,initial-scale=1"><title>NEW VERMA CAR BAZAR</title><style>{{style}}</style></head><body>
<header><div><h1>NEW VERMA CAR BAZAR</h1><small>Used Car Dealer Management</small></div>{% if user %}<div>{{user}} · {{role}} &nbsp; <a class="btn" href="/logout">Logout</a></div>{% endif %}</header>
<main>{% for m in get_flashed_messages() %}<div class="flash">{{m}}</div>{% endfor %}{% if user %}<nav class="nav">
{% for name,path in [('Dashboard','/'),('Vehicles','/vehicles'),('Add Vehicle','/vehicle/new'),('Expenses','/expenses'),('Payments','/payments'),('Documents','/documents'),('Reports','/reports'),('Staff','/staff')] %}
<a class="btn {% if request.path==path %}active{% endif %}" href="{{path}}">{{name}}</a>{% endfor %}</nav>{% endif %}{{body|safe}}</main></body></html>
"""

def page(body):
    return render_template_string(TEMPLATE, body=body, style=STYLE, user=session.get("user"), role=session.get("role"), request=request)

def logged():
    return bool(session.get("user"))

@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        c = db()
        u = c.execute("SELECT * FROM users WHERE username=?", (request.form["username"],)).fetchone()
        c.close()
        if u and check_password_hash(u["password"], request.form["password"]):
            session["user"] = u["username"]
            session["role"] = u["role"]
            return redirect("/")
        flash("Invalid username or password.")
    return page("""<div class="card" style="max-width:420px;margin:45px auto"><h2>Staff Login</h2><form method="post" class="field"><label>Username</label><input name="username" required><label>Password</label><input type="password" name="password" required><button class="primary">Login</button></form><p class="muted">Default owner login: admin / ChangeMe123! — change this immediately.</p></div>""")

@app.route("/logout")
def logout():
    session.clear()
    return redirect("/login")

@app.before_request
def protect():
    if request.endpoint not in ("login", "static") and not logged():
        return redirect("/login")

@app.route("/")
def home():
    c = db()
    n = c.execute("SELECT COUNT(*) FROM vehicles").fetchone()[0]
    stock = c.execute("SELECT COUNT(*) FROM vehicles WHERE status='In Stock'").fetchone()[0]
    sold = c.execute("SELECT COUNT(*) FROM vehicles WHERE status='Sold'").fetchone()[0]
    invest = c.execute("SELECT COALESCE(SUM(purchase),0) FROM vehicles").fetchone()[0]
    exp = c.execute("SELECT COALESCE(SUM(amount),0) FROM expenses").fetchone()[0]
    profit = c.execute("SELECT COALESCE(SUM(sale-purchase),0) FROM vehicles WHERE status='Sold'").fetchone()[0] - exp
    c.close()
    body = f"""<h2>Dashboard</h2><div class="grid">
    <div class="card">Total Vehicles<div class="metric">{n}</div></div><div class="card">In Stock<div class="metric">{stock}</div></div>
    <div class="card">Sold Vehicles<div class="metric">{sold}</div></div><div class="card">Purchase + Expenses<div class="metric">₹{invest+exp:,.0f}</div></div></div>
    <div class="card"><h3>Estimated Profit / Loss</h3><div class="metric">₹{profit:,.0f}</div><p class="muted">Basic estimate; detailed per-vehicle calculation is available in Reports.</p></div>"""
    return page(body)

@app.route("/vehicles")
def vehicles():
    q = request.args.get("q", "")
    c = db()
    rows = c.execute(
        "SELECT * FROM vehicles WHERE reg LIKE ? OR make LIKE ? OR model LIKE ? OR seller LIKE ? OR buyer LIKE ? ORDER BY id DESC",
        tuple([f"%{q}%"] * 5),
    ).fetchall()
    c.close()
    trs = "".join(
        f"<tr><td>{v['id']}</td><td>{v['reg']}</td><td>{v['make']} {v['model']}</td><td>{v['year'] or ''}</td><td>₹{v['purchase']:,.0f}</td><td>{v['status']}</td><td><a href='/vehicle/{v['id']}'>Open</a></td></tr>"
        for v in rows
    )
    return page(f"""<div class="card"><h2>Vehicle Inventory</h2><form><input name="q" placeholder="Search registration, model, seller, buyer" value="{q}"></form><p><a class="btn primary" href="/vehicle/new">+ Add Vehicle</a></p><div class="tablewrap"><table><tr><th>ID</th><th>Registration</th><th>Vehicle</th><th>Year</th><th>Purchase</th><th>Status</th><th></th></tr>{trs}</table></div></div>""")

@app.route("/vehicle/new", methods=["GET", "POST"])
def vehicle_new():
    if request.method == "POST":
        f = request.form
        c = db()
        try:
            c.execute(
                "INSERT INTO vehicles(reg,make,model,year,km,purchase,purchase_date,seller,status,notes,created) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (
                    f["reg"].upper(),
                    f["make"],
                    f["model"],
                    f["year"],
                    f["km"],
                    float(f["purchase"] or 0),
                    f["purchase_date"],
                    f["seller"],
                    "In Stock",
                    f["notes"],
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

@app.route("/vehicle/<int:vid>", methods=["GET", "POST"])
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
    rows = "".join(f"<tr><td>{x['date']}</td><td>{x['category']}</td><td>₹{x['amount']:,.0f}</td><td>{x['description'] or ''}</td></tr>" for x in ex)
    docrows = "".join(f"<li><a href='/uploads/{x['filename']}' target='_blank'>{x['title']}</a> ({x['party']})</li>" for x in docs)
    payrows = "".join(f"<tr><td>{x['date']}</td><td>{x['party_name']}</td><td>{x['direction']}</td><td>₹{x['amount']:,.0f}</td><td>{x['mode']}</td></tr>" for x in pays)
    return page(f"""<div class="card"><h2>{v['make']} {v['model']} — {v['reg']}</h2><p><span class="pill">{v['status']}</span></p><p>Seller: {v['seller'] or '—'} | Buyer: {v['buyer'] or '—'}</p><p>Purchase: ₹{v['purchase']:,.0f} | Expenses: ₹{exsum:,.0f} | Total Cost: <b>₹{total:,.0f}</b></p>
    <form method="post" action="/vehicle/{vid}/sale" class="form"><div class="field">Buyer Name<input name="buyer" value="{v['buyer'] or ''}"></div><div class="field">Sale Price<input name="sale" type="number" step="0.01" value="{v['sale'] or ''}"></div><div class="field">Sale Date<input name="sale_date" type="date" value="{v['sale_date'] or ''}"></div><div class="field">Status<select name="status"><option>In Stock</option><option {'selected' if v['status']=='Sold' else ''}>Sold</option><option>Reserved</option></select></div><button class="primary">Update Sale / Status</button></form></div>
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
    trs = "".join(f"<tr><td>{r['date']}</td><td>{r['reg']}</td><td>{r['party_name']}</td><td>{r['direction']}</td><td>₹{r['amount']:,.0f}</td><td>{r['mode']}</td></tr>" for r in rows)
    return page(f"<div class='card'><h2>Payment Ledger</h2><p class='muted'>Payments are recorded against a vehicle from its detail page.</p><div class='tablewrap'><table><tr><th>Date</th><th>Vehicle</th><th>Party</th><th>Paid / Received</th><th>Amount</th><th>Mode</th></tr>{trs}</table></div></div>")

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
    c = db()
    rows = c.execute("SELECT v.reg,v.make,v.model,v.year,v.purchase,v.sale,v.status,COALESCE((SELECT SUM(amount) FROM expenses e WHERE e.vehicle_id=v.id),0) expenses FROM vehicles v").fetchall()
    c.close()
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(["Registration", "Make", "Model", "Year", "Purchase", "Sale", "Status", "Expenses", "Profit/Loss"])
    for r in rows:
        w.writerow([r["reg"], r["make"], r["model"], r["year"], r["purchase"], r["sale"], r["status"], r["expenses"], r["sale"] - r["purchase"] - r["expenses"]])
    return Response(out.getvalue(), mimetype="text/csv", headers={"Content-Disposition": "attachment; filename=dealer-report.csv"})

@app.route("/staff", methods=["GET", "POST"])
def staff():
    if session.get("role") != "owner":
        return page("<div class='card'><h2>Access restricted</h2><p>Only owner can manage staff accounts.</p></div>")
    if request.method == "POST":
        f = request.form
        try:
            c = db()
            c.execute("INSERT INTO users(username,password,role) VALUES(?,?,?)", (f["username"], generate_password_hash(f["password"]), f["role"]))
            c.commit()
            c.close()
            flash("Staff user created.")
        except sqlite3.IntegrityError:
            flash("Username already exists.")
    c = db()
    users = c.execute("SELECT username,role FROM users ORDER BY id").fetchall()
    c.close()
    trs = "".join(f"<tr><td>{u['username']}</td><td>{u['role']}</td></tr>" for u in users)
    return page(f"""<div class="card"><h2>Staff Accounts</h2><form method="post" class="form"><div class="field">Username<input name="username" required></div><div class="field">Temporary Password<input name="password" required minlength="8"></div><div class="field">Role<select name="role"><option value="staff">Staff</option><option value="manager">Manager</option></select></div><button class="primary">Create Staff Login</button></form></div><div class="card"><h3>Users</h3><table><tr><th>Username</th><th>Role</th></tr>{trs}</table></div>""")

if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5000, debug=False)
