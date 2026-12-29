#!/usr/bin/env python3
"""
BloodBridge - a complete donor/recipient blood-donation website.

Stack (chosen so the project runs anywhere with zero installs):
  Python 3 standard library (WSGI) + SQLite database + HTML/CSS.
Run:  python3 app.py --seed        then open http://127.0.0.1:8000
"""
import argparse
import hashlib
import hmac
import html
import json
import os
import re
import secrets
import sqlite3
from datetime import date, datetime, timedelta, timezone
from http.cookies import SimpleCookie
from pathlib import Path
from urllib.parse import parse_qs, quote, urlparse
from wsgiref.simple_server import make_server

BASE = Path(__file__).resolve().parent
DB_PATH = Path(os.environ.get("BLOODBRIDGE_DB", BASE / "bloodbridge.db"))
BLOOD_GROUPS = ["A+", "A-", "B+", "B-", "AB+", "AB-", "O+", "O-"]
# Red-cell compatibility: donor group -> recipient groups it can give to.
CAN_GIVE_TO = {
    "O-": BLOOD_GROUPS,
    "O+": ["O+", "A+", "B+", "AB+"],
    "A-": ["A-", "A+", "AB-", "AB+"],
    "A+": ["A+", "AB+"],
    "B-": ["B-", "B+", "AB-", "AB+"],
    "B+": ["B+", "AB+"],
    "AB-": ["AB-", "AB+"],
    "AB+": ["AB+"],
}
DONATION_INTERVAL_DAYS = 90  # common whole-blood interval; hospitals make the final call


def can_donate(donor_group, recipient_group):
    return recipient_group in CAN_GIVE_TO.get(donor_group, [])


def compatible_donor_groups(recipient_group):
    return [g for g in BLOOD_GROUPS if can_donate(g, recipient_group)]


def next_eligible_date(last_donation):
    if not last_donation:
        return None
    try:
        return date.fromisoformat(last_donation) + timedelta(days=DONATION_INTERVAL_DAYS)
    except ValueError:
        return None


def is_eligible_today(user):
    nxt = next_eligible_date(user["last_donation_date"])
    return bool(user["is_available"]) and (nxt is None or nxt <= date.today())


# ---------------------------------------------------------------- database
def db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db(path=None):
    global DB_PATH
    if path:
        DB_PATH = Path(path)
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    with db() as conn:
        conn.executescript((BASE / "schema.sql").read_text(encoding="utf-8"))
        # Migration for databases created before account verification existed:
        # existing users stay verified (DEFAULT 1), new registrations must verify.
        cols = {r[1] for r in conn.execute("PRAGMA table_info(users)")}
        if "is_verified" not in cols:
            conn.execute("ALTER TABLE users ADD COLUMN is_verified INTEGER NOT NULL DEFAULT 1")
        if "verification_code_hash" not in cols:
            conn.execute("ALTER TABLE users ADD COLUMN verification_code_hash TEXT")
        if "verification_expires_at" not in cols:
            conn.execute("ALTER TABLE users ADD COLUMN verification_expires_at TEXT")
        if "reset_code_hash" not in cols:
            conn.execute("ALTER TABLE users ADD COLUMN reset_code_hash TEXT")
        if "reset_expires_at" not in cols:
            conn.execute("ALTER TABLE users ADD COLUMN reset_expires_at TEXT")
    admin_email = os.environ.get("BLOODBRIDGE_ADMIN_EMAIL")
    admin_password = os.environ.get("BLOODBRIDGE_ADMIN_PASSWORD")
    if admin_email and admin_password:
        create_user("Administrator", admin_email, admin_password, "admin", "", "", None, ignore_existing=True)


def hash_password(password, salt=None):
    salt = salt or secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), 200_000).hex()
    return f"pbkdf2_sha256$200000${salt}${digest}"


def verify_password(password, stored):
    try:
        _, iterations, salt, digest = stored.split("$")
        candidate = hashlib.pbkdf2_hmac(
            "sha256", password.encode(), bytes.fromhex(salt), int(iterations)).hex()
        return hmac.compare_digest(candidate, digest)
    except (ValueError, AttributeError):
        return False


def create_user(name, email, password, role, phone, city, blood_group, ignore_existing=False, verified=True):
    with db() as conn:
        try:
            cur = conn.execute(
                "INSERT INTO users(name,email,password_hash,role,phone,city,blood_group,is_verified) VALUES(?,?,?,?,?,?,?,?)",
                (name.strip(), email.strip().lower(), hash_password(password), role,
                 phone.strip(), city.strip(), blood_group, 1 if verified else 0))
            return cur.lastrowid
        except sqlite3.IntegrityError:
            if ignore_existing:
                return None
            raise


def make_verification_code(user_id, email):
    """Create a 6-digit verification code (valid 15 minutes).

    If SMTP settings are configured via environment variables
    (BLOODBRIDGE_SMTP_HOST / _USER / _PASSWORD / _FROM), the code is emailed.
    Otherwise (classroom/demo mode) the code is returned so the page can show it.
    Returns (code, emailed_bool).
    """
    code = f"{secrets.randbelow(900000) + 100000}"
    expires = (datetime.now(timezone.utc) + timedelta(minutes=15)).isoformat()
    with db() as conn:
        conn.execute(
            "UPDATE users SET verification_code_hash=?, verification_expires_at=? WHERE id=?",
            (hashlib.sha256(code.encode()).hexdigest(), expires, user_id))
    host = os.environ.get("BLOODBRIDGE_SMTP_HOST")
    if host:
        try:
            import smtplib
            from email.message import EmailMessage
            msg = EmailMessage()
            msg["Subject"] = "Your BloodBridge verification code"
            msg["From"] = os.environ.get("BLOODBRIDGE_SMTP_FROM", os.environ.get("BLOODBRIDGE_SMTP_USER", ""))
            msg["To"] = email
            msg.set_content(f"Welcome to BloodBridge! Your verification code is {code}. It expires in 15 minutes.")
            with smtplib.SMTP(host, int(os.environ.get("BLOODBRIDGE_SMTP_PORT", "587")), timeout=10) as smtp:
                smtp.starttls()
                smtp.login(os.environ["BLOODBRIDGE_SMTP_USER"], os.environ["BLOODBRIDGE_SMTP_PASSWORD"])
                smtp.send_message(msg)
            return code, True
        except Exception as exc:
            print(f"Verification email failed: {exc!r}")
    return code, False


def _digits(text):
    return re.sub(r"\D", "", text or "")


def email_taken(email, exclude_id=None):
    with db() as conn:
        row = conn.execute("SELECT id FROM users WHERE email=?", (email.strip().lower(),)).fetchone()
    return bool(row and row["id"] != exclude_id)


def phone_taken(phone, exclude_id=None):
    digits = _digits(phone)
    if len(digits) < 10:
        return False
    with db() as conn:
        rows = conn.execute("SELECT id, phone FROM users").fetchall()
    return any(r["id"] != exclude_id and _digits(r["phone"]) == digits for r in rows)


def password_taken(password, exclude_id=None):
    """Every account must use a unique password (project requirement)."""
    with db() as conn:
        rows = conn.execute("SELECT id, password_hash FROM users").fetchall()
    return any(r["id"] != exclude_id and verify_password(password, r["password_hash"])
               for r in rows)


def send_code_email(email, code, purpose):
    host = os.environ.get("BLOODBRIDGE_SMTP_HOST")
    if not host:
        return False
    try:
        import smtplib
        from email.message import EmailMessage
        msg = EmailMessage()
        msg["Subject"] = "Your BloodBridge %s code" % purpose
        msg["From"] = os.environ.get("BLOODBRIDGE_SMTP_FROM",
                                     os.environ.get("BLOODBRIDGE_SMTP_USER", ""))
        msg["To"] = email
        msg.set_content("Your BloodBridge %s code is %s. It expires in 15 minutes."
                        % (purpose, code))
        with smtplib.SMTP(host, int(os.environ.get("BLOODBRIDGE_SMTP_PORT", "587")),
                          timeout=10) as smtp:
            smtp.starttls()
            smtp.login(os.environ["BLOODBRIDGE_SMTP_USER"],
                       os.environ["BLOODBRIDGE_SMTP_PASSWORD"])
            smtp.send_message(msg)
        return True
    except Exception as exc:
        print("Code email failed: %r" % (exc,))
        return False


def make_reset_code(user_id, email):
    code = "%06d" % secrets.randbelow(1000000)
    expires = (datetime.now(timezone.utc) + timedelta(minutes=15)).isoformat()
    with db() as conn:
        conn.execute("UPDATE users SET reset_code_hash=?, reset_expires_at=? WHERE id=?",
                     (hashlib.sha256(code.encode()).hexdigest(), expires, user_id))
    return code, send_code_email(email, code, "password reset")


DEMO_USERS = [
    # name, email, unique password, role, phone, city, blood group
    ("Ahmed Habib", "ahmed.requester@bloodbridge.local", "AhmedReq@2026", "recipient",
     "0300-1234567", "Karachi", "B+"),
    ("Ayesha Khan", "donor@bloodbridge.local", "Ayesha@2026", "donor",
     "0300-1111111", "Karachi", "O-"),
    ("Bilal Ahmed", "donor2@bloodbridge.local", "Bilal@2026", "donor",
     "0300-2222222", "Lahore", "A+"),
    ("Fatima Noor", "recipient@bloodbridge.local", "Fatima@2026", "recipient",
     "0300-3333333", "Karachi", None),
    ("BloodBridge Admin", "admin@bloodbridge.local", "Admin@2026", "admin",
     "", "Karachi", None),
    ("Ali Raza", "ali.raza@gmail.com", "AliRaza@2026", "donor",
     "0301-2345678", "Karachi", "B+"),
    ("Sara Khan", "sara.khan@gmail.com", "SaraKhan@2026", "donor",
     "0321-8765432", "Lahore", "O+"),
    ("Usman Tariq", "usman.tariq@gmail.com", "Usman@2026", "donor",
     "0333-1122334", "Islamabad", "A-"),
    ("Maryam Aslam", "maryam.aslam@gmail.com", "Maryam@2026", "donor",
     "0345-9988776", "Karachi", "AB+"),
    ("Hassan Sheikh", "hassan.sheikh@gmail.com", "Hassan@2026", "donor",
     "0300-5566778", "Faisalabad", "O-"),
    ("Imran Malik", "imran.malik@gmail.com", "Imran@2026", "recipient",
     "0312-4455667", "Karachi", None),
    ("Nadia Hussain", "nadia.hussain@gmail.com", "Nadia@2026", "recipient",
     "0322-3344556", "Lahore", None),
]


def seed_demo():
    """Demo accounts + sample data so the site can be presented immediately.

    The first run after this update also rotates every already-created demo
    account to its own unique password. A marker in app_settings makes that
    rotation happen only once, so later password changes are not overwritten
    every time PythonAnywhere reloads the app.
    """
    init_db()
    ids = {}
    with db() as conn:
        marker = conn.execute(
            "SELECT value FROM app_settings WHERE key='unique_demo_credentials_v1'"
        ).fetchone()
        rotate_credentials = marker is None

    for name, email, pw, role, phone, city, group in DEMO_USERS:
        with db() as conn:
            existing = conn.execute("SELECT id FROM users WHERE email=?", (email,)).fetchone()
            if existing and rotate_credentials:
                conn.execute(
                    """UPDATE users
                       SET name=?, password_hash=?, role=?, phone=?, city=?,
                           blood_group=?, is_active=1, is_verified=1,
                           verification_code_hash=NULL, verification_expires_at=NULL,
                           reset_code_hash=NULL, reset_expires_at=NULL
                       WHERE id=?""",
                    (name, hash_password(pw), role, phone, city, group, existing["id"]))
                ids[email] = existing["id"]
            elif existing:
                ids[email] = existing["id"]
            else:
                cur = conn.execute(
                    """INSERT INTO users(name,email,password_hash,role,phone,city,
                           blood_group,is_verified)
                       VALUES(?,?,?,?,?,?,?,1)""",
                    (name, email, hash_password(pw), role, phone, city, group))
                ids[email] = cur.lastrowid

    with db() as conn:
        if rotate_credentials:
            conn.execute(
                """INSERT INTO app_settings(key,value)
                   VALUES('unique_demo_credentials_v1','done')
                   ON CONFLICT(key) DO UPDATE SET value='done',
                       updated_at=datetime('now')""")
        if conn.execute("SELECT COUNT(*) c FROM blood_requests").fetchone()["c"] == 0:
            def in_days(days):
                return (date.today() + timedelta(days=days)).isoformat()

            requests = [
                (ids["recipient@bloodbridge.local"], "Demo patient", "O-", 2,
                 "City Hospital (demo)", "Karachi", "urgent", in_days(1),
                 "0300-3333333", "Sample request created by --seed."),
                (ids["recipient@bloodbridge.local"], "Demo patient 2", "A+", 1,
                 "General Hospital (demo)", "Lahore", "normal", in_days(5),
                 "0300-3333333", "Sample request created by --seed."),
                (ids["imran.malik@gmail.com"], "Ahmed Malik", "B+", 2,
                 "Aga Khan Hospital", "Karachi", "urgent", in_days(2),
                 "0312-4455667", "Please contact the family before visiting."),
                (ids["imran.malik@gmail.com"], "Zainab Malik", "O+", 1,
                 "Jinnah Hospital", "Karachi", "normal", in_days(4),
                 "0312-4455667", "Replacement donor needed."),
                (ids["nadia.hussain@gmail.com"], "Omar Hussain", "A-", 3,
                 "Services Hospital", "Lahore", "critical", in_days(1),
                 "0322-3344556", "Critical need — please respond quickly."),
                (ids["nadia.hussain@gmail.com"], "Hira Hussain", "AB+", 1,
                 "Mayo Hospital", "Lahore", "normal", in_days(5),
                 "0322-3344556", "Sample request created by --seed."),
                (ids["ahmed.requester@bloodbridge.local"], "Muhammad Ahmed", "B+", 1,
                 "City Hospital", "Karachi", "urgent", in_days(1),
                 "0300-1234567", "Please call before coming to the hospital."),
            ]
            request_ids = []
            for request in requests:
                cur = conn.execute(
                    """INSERT INTO blood_requests(recipient_id,patient_name,blood_group,
                           units_needed,hospital,city,urgency,needed_by,contact_phone,notes)
                       VALUES(?,?,?,?,?,?,?,?,?,?)""", request)
                request_ids.append(cur.lastrowid)
            # One sample donor message so a fresh local copy immediately shows
            # how messages appear on the recipient dashboard.
            conn.execute(
                """INSERT OR IGNORE INTO donor_responses(request_id,donor_id,message)
                   VALUES(?,?,?)""",
                (request_ids[-1], ids["donor@bloodbridge.local"],
                 "Assalam-o-Alaikum, I can reach City Hospital by 6 pm. "
                 "Please call me to confirm."))
    print("Seeded demo data with unique passwords. Main logins: "
          "ahmed.requester@bloodbridge.local / AhmedReq@2026, "
          "donor@bloodbridge.local / Ayesha@2026, "
          "recipient@bloodbridge.local / Fatima@2026, "
          "admin@bloodbridge.local / Admin@2026")


# ---------------------------------------------------------------- helpers
def esc(value):
    return html.escape("" if value is None else str(value), quote=True)


def first(form, key, default=""):
    values = form.get(key, [default])
    return values[0].strip() if values else default


class Response:
    def __init__(self, body, status="200 OK", content_type="text/html; charset=utf-8", headers=None):
        self.body = body.encode() if isinstance(body, str) else body
        self.status = status
        self.headers = [("Content-Type", content_type),
                        ("Content-Length", str(len(self.body))),
                        ("X-Content-Type-Options", "nosniff"),
                        ("X-Frame-Options", "DENY"),
                        ("Referrer-Policy", "same-origin")] + (headers or [])


def redirect(location, headers=None):
    return Response("", "303 See Other", headers=[("Location", location)] + (headers or []))


def current_user(environ):
    cookie = SimpleCookie(environ.get("HTTP_COOKIE", ""))
    morsel = cookie.get("bb_session")
    if not morsel:
        return None, None
    token_hash = hashlib.sha256(morsel.value.encode()).hexdigest()
    with db() as conn:
        row = conn.execute(
            """SELECT u.*, s.csrf_token FROM sessions s JOIN users u ON u.id=s.user_id
               WHERE s.token_hash=? AND s.expires_at > datetime('now') AND u.is_active=1""",
            (token_hash,)).fetchone()
    return (row, row["csrf_token"]) if row else (None, None)


def layout(title, body, user=None, flash=""):
    nav = ['<a href="/">Home</a>', '<a href="/donors">Find donors</a>',
           '<a href="/requests">Blood requests</a>']
    if user:
        nav.append('<a href="/dashboard">Dashboard</a>')
        if user["role"] in ("donor", "recipient"):
            nav.append('<a href="/requests/new" class="btn small">Request blood</a>')
        if user["role"] == "admin":
            nav.append('<a href="/admin">Admin</a>')
        nav.append(f'<span class="who">{esc(user["name"])} · {esc(user["role"])}</span>')
        nav.append('<form method="post" action="/logout" class="inline">'
                   '<button class="linkbtn" type="submit">Log out</button></form>')
    else:
        nav += ['<a href="/login">Log in</a>', '<a href="/register" class="btn small">Register</a>']
    flash_html = f'<div class="flash">{esc(flash)}</div>' if flash else ""
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="description" content="BloodBridge connects blood donors with people who need blood.">
<link rel="icon" type="image/svg+xml" href="/static/logo.svg">
<title>{esc(title)} · BloodBridge</title><link rel="stylesheet" href="/static/style.css"></head>
<body><header><a class="logo" href="/"><img src="/static/logo.svg" alt="BloodBridge logo"><span><span class="word">Blood<b>Bridge</b></span><span class="tag">Donate · Connect · Save lives</span></span></a><nav>{''.join(nav)}</nav></header>
<main>{flash_html}{body}</main>
<footer><div class="footer-inner">
<div><h3>🩸 BloodBridge</h3><p>Connecting blood donors with people who need blood —
one account can donate and request. Every drop builds a bridge to life.</p></div>
<div><h3>Quick links</h3><p><a href="/donors">Find donors</a><br>
<a href="/requests">Blood requests</a><br><a href="/register">Register</a><br>
<a href="/login">Log in</a></p></div>
<div><h3>Stay safe</h3><p>Always confirm blood group, screening and eligibility with the
hospital/blood bank — this site does not replace medical checks.</p></div></div>
<div class="footer-note">BloodBridge · Donate · Connect · Save lives</div></footer>
</body></html>"""


def options(values, selected="", labels=None):
    out = []
    for v in values:
        label = (labels or {}).get(v, v)
        out.append(f'<option value="{esc(v)}"{" selected" if v == selected else ""}>{esc(label)}</option>')
    return "".join(out)



def status_label(status):
    """Clear vacancy status shown everywhere a request appears."""
    return {
        "open": ("vacant", "🟢 Vacant — donor needed"),
        "fulfilled": ("fulfilled", "✅ Fulfilled — blood received"),
        "cancelled": ("cancelled", "✖ Cancelled"),
    }.get(status, ("", status))


def status_badge(status):
    cls, label = status_label(status)
    return f'<span class="badge {cls}">{label}</span>'


def request_card(r, user=None):
    urgency = esc(r["urgency"])
    return f"""<article class="card request">
      <div class="cardtop"><span class="blood">{esc(r['blood_group'])}</span>
      <span class="badge {urgency}">{urgency}</span>{status_badge(r["status"])}</div>
      <h3>{esc(r['units_needed'])} unit(s) needed in {esc(r['city'])}</h3>
      <p>Patient: <strong>{esc(r['patient_name'])}</strong> · requested by {esc(r['recipient_name'])}</p>
    <p>{esc(r['hospital'])} · needed by <strong>{esc(r['needed_by'])}</strong></p>
      <p class="muted">{esc(r['notes'][:140])}</p>
      <a class="btn small" href="/requests/{r['id']}">{"🩸 Donate / contact" if r["status"]=="open" else "View request"}</a></article>"""


def donor_card(d, show_phone=False):
    eligible = is_eligible_today(d)
    nxt = next_eligible_date(d["last_donation_date"])
    status = "Available now" if eligible else (
        f"Next eligible {nxt.isoformat()}" if nxt and nxt > date.today() else "Not available")
    phone = f'<p>📞 {esc(d["phone"])}</p>' if show_phone and d["phone"] else ""
    return f"""<article class="card"><div class="cardtop"><span class="blood">{esc(d['blood_group'])}</span>
      <span class="badge {'ok' if eligible else ''}">{esc(status)}</span></div>
      <h3>{esc(d['name'])}</h3><p>{esc(d['city'])}</p>{phone}
      <p><a class="btn small" href="/donors/{d['id']}">👁 View &amp; contact donor</a></p></article>"""


# ---------------------------------------------------------------- pages
def home(user, flash):
    with db() as conn:
        stats = {
            "donors": conn.execute("SELECT COUNT(*) c FROM users WHERE role!='admin' AND blood_group IS NOT NULL AND is_active=1").fetchone()["c"],
            "available": conn.execute(
                "SELECT COUNT(*) c FROM users WHERE role!='admin' AND blood_group IS NOT NULL AND is_active=1 AND is_available=1").fetchone()["c"],
            "open": conn.execute("SELECT COUNT(*) c FROM blood_requests WHERE status='open'").fetchone()["c"],
            "fulfilled": conn.execute(
                "SELECT COUNT(*) c FROM blood_requests WHERE status='fulfilled'").fetchone()["c"],
        }
        urgent = conn.execute(
            """SELECT r.*, u.name AS recipient_name FROM blood_requests r
               JOIN users u ON u.id=r.recipient_id WHERE r.status='open'
               ORDER BY CASE r.urgency WHEN 'critical' THEN 0 WHEN 'urgent' THEN 1 ELSE 2 END,
                        r.needed_by LIMIT 6""").fetchall()
    cards = "".join(request_card(r, user) for r in urgent) or \
        '<p class="muted">No open requests yet. Register as a recipient to post the first one.</p>'
    hero_art = """<div class="hero-art" aria-hidden="true"><svg viewBox="0 0 220 220">
      <circle cx="110" cy="110" r="96" fill="rgba(255,255,255,.12)"/>
      <circle cx="110" cy="110" r="74" fill="rgba(255,255,255,.14)"/>
      <path d="M110 34c0 0-46 52-46 82a46 46 0 0 0 92 0c0-30-46-82-46-82z" fill="#ffffff"/>
      <polyline points="78,122 96,122 104,104 116,138 124,122 144,122" fill="none"
        stroke="#c8102e" stroke-width="6" stroke-linecap="round" stroke-linejoin="round"/>
      <path d="M34 182 Q110 152 186 182" fill="none" stroke="#2dd4bf" stroke-width="7"
        stroke-linecap="round"/>
      <path d="M62 172v14M110 164v16M158 172v14" stroke="#2dd4bf" stroke-width="5"
        stroke-linecap="round"/>
      <circle cx="40" cy="62" r="17" fill="#0e7c66"/><text x="40" y="68" text-anchor="middle"
        font-size="14" font-weight="800" fill="#fff">O-</text>
      <circle cx="184" cy="52" r="17" fill="#ffffff"/><text x="184" y="58" text-anchor="middle"
        font-size="14" font-weight="800" fill="#c8102e">B+</text>
      <circle cx="190" cy="128" r="15" fill="#f59e0b"/><text x="190" y="134" text-anchor="middle"
        font-size="13" font-weight="800" fill="#fff">A+</text>
      </svg></div>"""
    body = f"""<section class="hero"><div>
    <span class="eyebrow">Donate · Connect · Save lives</span>
    <h1>One donation can bridge the gap.</h1>
    <p>BloodBridge connects <strong>donors</strong> with <strong>people who need blood</strong> —
    search by blood group and city, post an urgent request, and get matched with compatible donors.</p>
    <p><a class="btn" href="/register?role=donor">🩸 Register as a donor</a>
       <a class="btn alt" href="/register?role=recipient">I need blood</a></p></div>
    {hero_art}</section>
    <section class="stats">
      <div><strong>{stats['donors']}</strong><span>registered donors</span></div>
      <div><strong>{stats['available']}</strong><span>available donors</span></div>
      <div><strong>{stats['open']}</strong><span>open requests</span></div>
      <div><strong>{stats['fulfilled']}</strong><span>fulfilled requests</span></div></section>
    <h2>How it works</h2><section class="grid3">
      <article class="card"><span class="step-num">📝</span><h3>1. Register &amp; verify</h3><p>Choose donor or recipient and add your city
      (donors also add blood group and availability).</p></article>
      <article class="card"><span class="step-num">🔗</span><h3>2. Match</h3><p>Recipients post a request; BloodBridge shows
      compatible donors (e.g. O− can give to everyone) and donors see requests they can fill.</p></article>
      <article class="card"><span class="step-num">❤️</span><h3>3. Connect &amp; save a life</h3><p>Contact details are shared only after a
      donor responds, and the hospital confirms screening and eligibility.</p></article></section>
    <h2>Most urgent open requests</h2><section class="grid">{cards}</section>"""
    return Response(layout("Home", body, user, flash))


def donors_page(user, query, flash):
    group = first(query, "blood_group")
    compatible_for = first(query, "compatible_for")
    city = first(query, "city")
    sql = "SELECT * FROM users WHERE role!='admin' AND blood_group IS NOT NULL AND is_active=1"
    params = []
    if compatible_for in BLOOD_GROUPS:
        groups = compatible_donor_groups(compatible_for)
        sql += f" AND blood_group IN ({','.join('?' * len(groups))})"
        params += groups
    elif group in BLOOD_GROUPS:
        sql += " AND blood_group=?"
        params.append(group)
    if city:
        sql += " AND city LIKE ?"
        params.append(f"%{city}%")
    sql += " ORDER BY is_available DESC, city, name LIMIT 100"
    with db() as conn:
        donors = conn.execute(sql, params).fetchall()
    show_phone = bool(user and user["role"] in ("recipient", "admin"))
    cards = "".join(donor_card(d, show_phone) for d in donors) or \
        '<p class="muted">No donors match that search yet.</p>'
    note = "" if show_phone else '<p class="muted">Phone numbers are shown to logged-in recipients only, to protect donor privacy.</p>'
    body = f"""<h1>Find a donor</h1>{note}
    <form class="filters" method="get" action="/donors">
      <label>Exact group <select name="blood_group"><option value="">Any</option>{options(BLOOD_GROUPS, group)}</select></label>
      <label>Compatible for patient <select name="compatible_for"><option value="">—</option>{options(BLOOD_GROUPS, compatible_for)}</select></label>
      <label>City <input name="city" value="{esc(city)}" placeholder="e.g. Karachi"></label>
      <button class="btn" type="submit">Search</button></form>
    <section class="grid">{cards}</section>"""
    return Response(layout("Find donors", body, user, flash))


def requests_page(user, query, flash):
    group, city, urgency = first(query, "blood_group"), first(query, "city"), first(query, "urgency")
    status = first(query, "status", "all")
    sql = """SELECT r.*, u.name AS recipient_name FROM blood_requests r
             JOIN users u ON u.id=r.recipient_id WHERE 1=1"""
    params = []
    if status in ("open", "fulfilled", "cancelled"):
        sql += " AND r.status=?"; params.append(status)
    if group in BLOOD_GROUPS:
        sql += " AND r.blood_group=?"; params.append(group)
    if city:
        sql += " AND r.city LIKE ?"; params.append(f"%{city}%")
    if urgency in ("normal", "urgent", "critical"):
        sql += " AND r.urgency=?"; params.append(urgency)
    sql += """ ORDER BY CASE r.status WHEN 'open' THEN 0 WHEN 'fulfilled' THEN 1 ELSE 2 END,
               CASE r.urgency WHEN 'critical' THEN 0 WHEN 'urgent' THEN 1 ELSE 2 END,
               r.needed_by LIMIT 100"""
    with db() as conn:
        rows = conn.execute(sql, params).fetchall()
    cards = "".join(request_card(r, user) for r in rows) or '<p class="muted">No requests match.</p>'
    body = f"""<h1>Blood requests</h1>
    <form class="filters" method="get" action="/requests">
      <label>Blood group <select name="blood_group"><option value="">Any</option>{options(BLOOD_GROUPS, group)}</select></label>
      <label>Urgency <select name="urgency"><option value="">Any</option>{options(['critical','urgent','normal'], urgency)}</select></label>
      <label>City <input name="city" value="{esc(city)}"></label>
      <label>Status <select name="status">{options(['all','open','fulfilled','cancelled'], status,
        {'all':'All','open':'🟢 Vacant — donor needed','fulfilled':'✅ Fulfilled','cancelled':'✖ Cancelled'})}</select></label>
      <button class="btn" type="submit">Filter</button></form>
    <section class="grid">{cards}</section>"""
    return Response(layout("Blood requests", body, user, flash))


def auth_page(kind, user, flash, query=None, error=""):
    role = first(query or {}, "role", "donor")
    if kind == "register":
        body = f"""<h1>Create your account</h1>{f'<div class="error">{esc(error)}</div>' if error else ''}
        <form class="form" method="post" action="/register">
          <label>I am a <select name="role">{options(['donor','recipient'], role,
            {'donor':'Donor — I mainly give blood','recipient':'Recipient — I mainly need blood'})}</select></label>
          <label>Full name <input name="name" required maxlength="120"></label>
          <label>Email <input name="email" type="email" required></label>
          <label>Password (8+ characters) <input name="password" type="password" required minlength="8"></label>
          <label>Confirm password <input name="confirm_password" type="password" required minlength="8"></label>
          <label>Phone <input name="phone" required maxlength="30" placeholder="03xx-xxxxxxx"></label>
          <label>City <input name="city" required maxlength="80"></label>
          <label>Your blood group (needed to donate; optional if you only need blood) <select name="blood_group"><option value="">Select…</option>{options(BLOOD_GROUPS)}</select></label>
          <p class="muted">Email, phone and password must each be unique — if one is already taken, we will tell you. One account can do both: donate blood and post a blood request. After registering you will verify your account with a 6-digit code.</p>
          <button class="btn" type="submit">Register</button>
          <p class="muted">Already registered? <a href="/login">Log in</a></p></form>"""
        return Response(layout("Register", body, user, flash))
    body = f"""<h1>Welcome back</h1>{f'<div class="error">{esc(error)}</div>' if error else ''}
    <form class="form" method="post" action="/login">
      <label>Email <input name="email" type="email" required></label>
      <label>Password <input name="password" type="password" required></label>
      <button class="btn" type="submit">Log in</button>
      <p class="muted">New here? <a href="/register">Create an account</a> ·
      Registered but not verified? <a href="/verify">Verify your account</a> · <a href="/forgot">Forgot password?</a></p></form>"""
    return Response(layout("Log in", body, user, flash))



def verify_page(email="", flash="", error="", demo_code=""):
    demo = (f'<div class="notice"><strong>Demo mode:</strong> email sending is not configured '
            f'on this server, so your verification code is <strong class="code">{esc(demo_code)}</strong>. '
            f'In production this code is sent to your email.</div>') if demo_code else ""
    body = f"""<h1>Verify your account</h1>
    <p class="muted">Enter the 6-digit verification code for your account. It expires in 15 minutes.</p>
    {f'<div class="error">{esc(error)}</div>' if error else ''}{demo}
    <form class="form" method="post" action="/verify">
      <label>Email <input name="email" type="email" required value="{esc(email)}"></label>
      <label>6-digit code <input name="code" inputmode="numeric" pattern="[0-9]{{6}}" maxlength="6" required placeholder="123456"></label>
      <button class="btn" type="submit">Verify account</button></form>
    <form class="form" method="post" action="/verify/resend" style="margin-top:1rem">
      <label>Email for a new code <input name="email" type="email" required value="{esc(email)}"></label>
      <button class="btn alt" type="submit">Resend code</button></form>"""
    return Response(layout("Verify account", body, None, flash))


def donor_detail(user, donor_id, flash):
    with db() as conn:
        d = conn.execute(
            """SELECT * FROM users WHERE id=? AND role!='admin'
               AND blood_group IS NOT NULL AND is_active=1""", (donor_id,)).fetchone()
    if not d:
        return Response(layout("Not found", "<h1>Donor not found</h1>", user), "404 Not Found")
    eligible = is_eligible_today(d)
    nxt = next_eligible_date(d["last_donation_date"])
    status = "✅ Available to donate now" if eligible else (
        f"Next eligible {nxt.isoformat()}" if nxt and nxt > date.today() else "Not available right now")
    if user:
        digits = re.sub(r"\D", "", d["phone"] or "")
        if digits.startswith("0"):
            digits = "92" + digits[1:]
        whatsapp = (f'<p><a class="btn alt" href="https://wa.me/{digits}" target="_blank" rel="noopener">'
                    f'💬 WhatsApp {esc(d["name"].split()[0])}</a></p>') if digits else ""
        contact = f"""<div class="notice contact"><h2>Contact {esc(d['name'])} directly</h2>
          <p>📞 Phone: <a href="tel:{esc(d['phone'])}"><strong>{esc(d['phone'])}</strong></a>
          (tap to call)</p>
          <p>✉️ Email: <a href="mailto:{esc(d['email'])}"><strong>{esc(d['email'])}</strong></a></p>
          {whatsapp}
          <p class="muted">Please be polite, explain the hospital, blood group and timing,
          and confirm eligibility with the hospital/blood bank.</p></div>"""
    else:
        contact = """<div class="notice contact"><h2>Want to contact this donor?</h2>
          <p>Phone and email are shown to logged-in users only, to protect donor privacy.</p>
          <p><a class="btn" href="/login">Log in to see contact details</a>
             <a class="btn alt" href="/register">Register free</a></p></div>"""
    body = f"""<p><a href="/donors">← All donors</a></p>
    <section class="hero small"><span class="blood big">{esc(d['blood_group'])}</span>
    <h1>{esc(d['name'])}</h1>
    <p><span class="badge {'ok' if eligible else ''}">{esc(status)}</span></p>
    <p>📍 City: <strong>{esc(d['city'])}</strong></p>
    <p>🩸 Blood group: <strong>{esc(d['blood_group'])}</strong>
       {f"· Last donation: {esc(d['last_donation_date'])}" if d['last_donation_date'] else ""}</p>
    </section>{contact}"""
    return Response(layout(d["name"], body, user, flash))


def forgot_page(email="", flash="", error="", demo_code=""):
    demo = ""
    if demo_code:
        demo = ('<div class="notice"><strong>Demo mode:</strong> email sending is not configured '
                'on this server, so your password reset code is '
                '<strong class="code">%s</strong>. In production this code is sent to your '
                'email.</div>' % esc(demo_code))
    err = '<div class="error">%s</div>' % esc(error) if error else ""
    body = f"""<h1>Forgot your password?</h1>
    <p class="muted">Enter your account email. We will create a 6-digit reset code
    (valid for 15 minutes), then set a new unique password below.</p>{err}{demo}
    <form class="form" method="post" action="/forgot">
      <label>Account email <input name="email" type="email" required value="{esc(email)}"></label>
      <button class="btn" type="submit">Send reset code</button></form>
    <h2>Reset password</h2>
    <form class="form" method="post" action="/reset-password">
      <label>Account email <input name="email" type="email" required value="{esc(email)}"></label>
      <label>6-digit reset code <input name="code" inputmode="numeric" pattern="[0-9]{{6}}"
        maxlength="6" required placeholder="123456"></label>
      <label>New password (8+ characters, must be unique)
        <input name="password" type="password" required minlength="8"></label>
      <label>Confirm new password
        <input name="confirm_password" type="password" required minlength="8"></label>
      <button class="btn success" type="submit">Set new password</button>
      <p class="muted">Remembered it? <a href="/login">Log in</a></p></form>"""
    return Response(layout("Forgot password", body, None, flash))


def dashboard(user, csrf, flash):
    if user["role"] == "admin":
        body = """<h1>Admin dashboard</h1><p><a class="btn" href="/admin">Open admin panel</a></p>"""
        return Response(layout("Dashboard", body, user, flash))
    with db() as conn:
        my_requests = conn.execute(
            """SELECT r.*, (SELECT COUNT(*) FROM donor_responses d
               WHERE d.request_id=r.id AND d.status='offered') AS offers
               FROM blood_requests r WHERE recipient_id=? ORDER BY created_at DESC""",
            (user["id"],)).fetchall()
        groups = [g for g in BLOOD_GROUPS if can_donate(user["blood_group"], g)] \
            if user["blood_group"] else []
        matching = conn.execute(
            f"""SELECT r.*, u.name AS recipient_name FROM blood_requests r
                JOIN users u ON u.id=r.recipient_id WHERE r.status='open'
                AND r.recipient_id != ?
                AND r.blood_group IN ({','.join('?' * len(groups)) or "''"})
                ORDER BY CASE r.urgency WHEN 'critical' THEN 0 WHEN 'urgent' THEN 1 ELSE 2 END,
                r.needed_by LIMIT 12""", (user["id"], *groups)).fetchall() if groups else []
        my_offers = conn.execute(
            """SELECT r.*, u.name AS recipient_name, d.status AS response_status,
                      d.message AS donor_message
               FROM donor_responses d
               JOIN blood_requests r ON r.id=d.request_id
               JOIN users u ON u.id=r.recipient_id WHERE d.donor_id=?
               ORDER BY d.created_at DESC""", (user["id"],)).fetchall()
        donor_messages = conn.execute(
            """SELECT d.id AS response_id, d.message, d.status AS response_status,
                      d.created_at AS message_at,
                      donor.name AS donor_name, donor.email AS donor_email,
                      donor.phone AS donor_phone, donor.city AS donor_city,
                      donor.blood_group AS donor_group,
                      r.id AS request_id, r.patient_name, r.blood_group,
                      r.hospital, r.city AS request_city, r.status AS request_status
               FROM donor_responses d
               JOIN blood_requests r ON r.id=d.request_id
               JOIN users donor ON donor.id=d.donor_id
               WHERE r.recipient_id=? AND d.status IN ('offered','completed')
               ORDER BY d.created_at DESC""", (user["id"],)).fetchall()
    messages_by_request = {}
    for m in donor_messages:
        messages_by_request.setdefault(m["request_id"], []).append(m)

    message_cards = []
    for m in donor_messages:
        message_text = m["message"].strip() if m["message"] else ""
        if not message_text:
            message_text = "I can donate. Please contact me."
        donor_group = ('<span class="blood">%s</span>' % esc(m["donor_group"])) \
            if m["donor_group"] else ""
        message_cards.append(
            """<article class="card message-card">
              <div class="cardtop">%s<span class="badge ok">%s</span>%s</div>
              <h3>💬 %s</h3>
              <p>For patient <strong>%s</strong> · %s · %s</p>
              <blockquote class="donor-message">“%s”</blockquote>
              <p>📞 <a href="tel:%s"><strong>%s</strong></a> ·
                 ✉️ <a href="mailto:%s">%s</a></p>
              <p class="muted">Donor city: %s · received %s</p>
              <a class="btn small" href="/requests/%s">Open this request</a>
            </article>""" % (
                donor_group, esc(m["response_status"]), status_badge(m["request_status"]),
                esc(m["donor_name"]), esc(m["patient_name"]), esc(m["hospital"]),
                esc(m["request_city"]), esc(message_text), esc(m["donor_phone"]),
                esc(m["donor_phone"]), esc(m["donor_email"]), esc(m["donor_email"]),
                esc(m["donor_city"]), esc(m["message_at"]), m["request_id"]))
    message_rows = "".join(message_cards)

    req_cards = []
    for r in my_requests:
        quick_form = ""
        if r["status"] == "open":
            quick_form = (
                '<form method="post" action="/requests/%s/status" class="inline">'
                '<input type="hidden" name="csrf" value="%s">'
                '<input type="hidden" name="status" value="fulfilled">'
                '<button class="btn small success" type="submit">'
                "✅ Mark fulfilled</button></form>" % (r["id"], esc(csrf)))
        previews = []
        for m in messages_by_request.get(r["id"], [])[:3]:
            text = m["message"].strip() if m["message"] else "I can donate. Please contact me."
            previews.append(
                '<p class="message-preview">💬 <strong>%s:</strong> “%s”</p>'
                % (esc(m["donor_name"]), esc(text)))
        preview_html = "".join(previews)
        req_cards.append(
            f"""<article class="card"><div class="cardtop"><span class="blood">{esc(r['blood_group'])}</span>
            <span class="badge {esc(r['urgency'])}">{esc(r['urgency'])}</span>
            {status_badge(r['status'])}</div>
            <h3>{esc(r['patient_name'])} · {esc(r['city'])}</h3>
            <p>{esc(r['hospital'])} · needed by {esc(r['needed_by'])} · {r['offers']} donor offer(s)</p>
            {preview_html}
            <a class="btn small" href="/requests/{r['id']}">Manage</a> {quick_form}</article>""")
    req_rows = "".join(req_cards)
    nxt = next_eligible_date(user["last_donation_date"])
    donor_note = (f"""Your group: <span class="blood">{esc(user['blood_group'])}</span>
        · {'Available to donate' if user['is_available'] else 'Not available to donate'}
        {f'· Next eligible {nxt.isoformat()}' if nxt else ''}""" if user["blood_group"] else
        """You have not set your blood group yet. Add it in your profile if you also want to donate.""")
    body = f"""<h1>My dashboard</h1>
    <p>{donor_note} · {esc(user['city'])}</p>
    <p><a class="btn" href="/requests/new">+ Post a blood request</a>
       <a class="btn alt" href="/donors">Search donors</a>
       <a class="btn alt" href="/profile">Update profile / availability</a></p>
    <h2>💬 Messages from donors ({len(donor_messages)})</h2>
    <section class="grid">{message_rows or '<p class="muted">No donor messages yet. When a donor clicks “I can donate” and writes a message, it will appear here with their phone number and email.</p>'}</section>
    <h2>My blood requests</h2>
    <section class="grid">{req_rows or '<p class="muted">No requests yet. Need blood for yourself or family? Post a request above — you do not need a second account.</p>'}</section>
    <h2>Requests you can help with</h2>
    <section class="grid">{''.join(request_card(r, user) for r in matching) or '<p class="muted">No matching open requests right now.</p>'}</section>
    <h2>Your donation offers</h2>
    <section class="grid">{''.join(request_card(r, user) for r in my_offers) or '<p class="muted">You have not offered to donate yet.</p>'}</section>"""
    return Response(layout("Dashboard", body, user, flash))


def new_request_page(user, csrf, flash, error=""):
    today = date.today().isoformat()
    body = f"""<h1>Request blood</h1>{f'<div class="error">{esc(error)}</div>' if error else ''}
    <form class="form" method="post" action="/requests/new">
      <input type="hidden" name="csrf" value="{esc(csrf)}">
      <label>Patient name <input name="patient_name" required maxlength="120"></label>
      <label>Blood group needed <select name="blood_group" required>{options(BLOOD_GROUPS)}</select></label>
      <label>Units needed <input name="units_needed" type="number" min="1" max="20" value="1" required></label>
      <label>Hospital / blood bank <input name="hospital" required maxlength="160"></label>
      <label>City <input name="city" required maxlength="80" value="{esc(user['city'])}"></label>
      <label>Urgency <select name="urgency">{options(['normal','urgent','critical'])}</select></label>
      <label>Needed by <input name="needed_by" type="date" min="{today}" value="{today}" required></label>
      <label>Contact phone (shared with donors who respond)
        <input name="contact_phone" required maxlength="30" value="{esc(user['phone'])}"></label>
      <label>Notes <textarea name="notes" rows="3" maxlength="600"
        placeholder="Ward, timing, replacement-donor details…"></textarea></label>
      <button class="btn" type="submit">Post request</button></form>"""
    return Response(layout("Request blood", body, user, flash))


def request_detail(user, csrf, request_id, flash):
    with db() as conn:
        r = conn.execute(
            """SELECT r.*, u.name AS recipient_name FROM blood_requests r
               JOIN users u ON u.id=r.recipient_id WHERE r.id=?""", (request_id,)).fetchone()
        if not r:
            return Response(layout("Not found", "<h1>Request not found</h1>", user), "404 Not Found")
        responses = conn.execute(
            """SELECT d.*, u.name, u.email, u.phone, u.blood_group, u.city FROM donor_responses d
               JOIN users u ON u.id=d.donor_id WHERE d.request_id=? ORDER BY d.created_at""",
            (request_id,)).fetchall()
        groups = compatible_donor_groups(r["blood_group"])
        donors = conn.execute(
            f"""SELECT * FROM users WHERE role!='admin' AND is_active=1 AND is_available=1 AND id!={r['recipient_id']}
                AND blood_group IN ({','.join('?' * len(groups))})
                ORDER BY city=? DESC, blood_group=? DESC, name LIMIT 12""",
            (*groups, r["city"], r["blood_group"])).fetchall()
    is_owner = user and (user["id"] == r["recipient_id"] or user["role"] == "admin")
    my_response = next((x for x in responses if user and x["donor_id"] == user["id"]), None)
    actions = ""
    if user and user["role"] != "admin" and not is_owner and r["status"] == "open":
        if my_response and my_response["status"] == "offered":
            actions = f"""<div class="notice">You offered to donate. Contact: <strong>{esc(r['contact_phone'])}</strong>
              <form method="post" action="/requests/{r['id']}/withdraw">
              <input type="hidden" name="csrf" value="{esc(csrf)}">
              <button class="btn alt" type="submit">Withdraw offer</button></form></div>"""
        else:
            warn = ""
            if user["blood_group"] and not can_donate(user["blood_group"], r["blood_group"]):
                warn = f'<p class="error">Your group {esc(user["blood_group"])} is not normally compatible with {esc(r["blood_group"])} for red cells. The hospital may still accept a replacement donation — please confirm with them.</p>'
            if not is_eligible_today(user):
                nxt = next_eligible_date(user["last_donation_date"])
                warn += f'<p class="error">You may not be eligible yet{f" (next eligible {nxt.isoformat()})" if nxt else ""}. Please confirm with the blood bank.</p>'
            actions = f"""<div class="notice contact"><h2>How to help</h2>
              <p>Contact <strong>{esc(r['recipient_name'])}</strong> (for patient {esc(r['patient_name'])})
              at <a href="tel:{esc(r['contact_phone'])}"><strong>📞 {esc(r['contact_phone'])}</strong></a>,
              or offer below and the recipient will see your name and phone number.</p></div>
              {warn}<form class="form" method="post" action="/requests/{r['id']}/respond">
              <input type="hidden" name="csrf" value="{esc(csrf)}">
              <label>Message to recipient <input name="message" maxlength="300"
                placeholder="I can reach the hospital by 6 pm"></label>
              <button class="btn" type="submit">🩸 I can donate</button></form>"""
    elif not user:
        actions = """<div class="notice contact"><h2>Want to help?</h2>
          <p>Log in to see the contact number and offer to donate.
          Phone numbers are hidden from the public for privacy.</p>
          <p><a class="btn" href="/login">Log in</a>
             <a class="btn alt" href="/register?role=donor">Register as a donor</a></p></div>"""
    if r["status"] != "open" and not is_owner:
        actions = f'<div class="notice"><p>This request is <strong>{esc(r["status"])}</strong> and no longer needs donors. Thank you for checking.</p></div>'
    owner_html = ""
    if is_owner:
        resp = "".join(
            f"""<article class="card message-card"><h3>💬 {esc(x['name'])} <span class="blood">{esc(x['blood_group'])}</span></h3>
            <p>{esc(x['city'])} · 📞 {esc(x['phone'])} · {esc(x['status'])}</p>
            <blockquote class="donor-message">“{esc(x['message'] or 'I can donate. Please contact me.')}”</blockquote></article>""" for x in responses)
        donor_cards = "".join(donor_card(d, show_phone=True) for d in donors)
        quick = ""
        if r["status"] == "open":
            quick = f"""<div class="notice"><h2>Got the blood?</h2>
              <p>When the patient receives blood, mark this post fulfilled so donors know
              it is no longer vacant.</p>
              <form method="post" action="/requests/{r['id']}/status">
              <input type="hidden" name="csrf" value="{esc(csrf)}">
              <input type="hidden" name="status" value="fulfilled">
              <button class="btn success" type="submit">✅ Mark as fulfilled — blood received</button>
              </form></div>"""
        elif r["status"] == "fulfilled":
            quick = f"""<div class="notice"><h2>This request is fulfilled ✅</h2>
              <p>Need blood again? You can reopen it.</p>
              <form method="post" action="/requests/{r['id']}/status">
              <input type="hidden" name="csrf" value="{esc(csrf)}">
              <input type="hidden" name="status" value="open">
              <button class="btn alt" type="submit">🟢 Reopen — donor needed again</button>
              </form></div>"""
        owner_html = f"""{quick}<h2>Donor offers ({len(responses)})</h2>
          <section class="grid">{resp or '<p class="muted">No offers yet.</p>'}</section>
          <h2>Compatible available donors</h2>
          <section class="grid">{donor_cards or '<p class="muted">None found yet — share this request.</p>'}</section>
          <h2>Update status</h2><form class="filters" method="post" action="/requests/{r['id']}/status">
            <input type="hidden" name="csrf" value="{esc(csrf)}">
            <select name="status">{options(['open','fulfilled','cancelled'], r['status'])}</select>
            <button class="btn" type="submit">Save status</button></form>"""
    body = f"""<p><a href="/requests">← All requests</a></p>
    <section class="hero small"><span class="blood big">{esc(r['blood_group'])}</span>
    <h1>{esc(r['units_needed'])} unit(s) needed in {esc(r['city'])}</h1>
    <p><span class="badge {esc(r['urgency'])}">{esc(r['urgency'])}</span>
       {status_badge(r['status'])}</p>
    <div class="statusbanner {status_label(r['status'])[0]}">
      <strong>{status_label(r['status'])[1]}</strong>
      <span>{sum(1 for x in responses if x['status'] in ('offered','completed'))} donor(s) offered ·
      {esc(r['units_needed'])} unit(s) needed</span></div>
    <p>Patient: <strong>{esc(r['patient_name'])}</strong> · requested by {esc(r['recipient_name'])}</p>
    <p>{esc(r['hospital'])} · needed by <strong>{esc(r['needed_by'])}</strong></p>
    <p>{esc(r['notes'])}</p></section>{actions}{owner_html}"""
    return Response(layout("Blood request", body, user, flash))


def profile_page(user, csrf, flash):
    body = f"""<h1>Your profile</h1><form class="form" method="post" action="/profile">
      <input type="hidden" name="csrf" value="{esc(csrf)}">
      <label>Name <input name="name" required value="{esc(user['name'])}"></label>
      <label>Phone <input name="phone" value="{esc(user['phone'])}"></label>
      <label>City <input name="city" value="{esc(user['city'])}"></label>
      <label>Blood group <select name="blood_group"><option value="">—</option>
        {options(BLOOD_GROUPS, user['blood_group'] or '')}</select></label>
      <label>Last donation date <input name="last_donation_date" type="date"
        value="{esc(user['last_donation_date'] or '')}"></label>
      <label class="check"><input type="checkbox" name="is_available" value="1"
        {'checked' if user['is_available'] else ''}> I am available to donate</label>
      <button class="btn" type="submit">Save profile</button></form>
    <h2>Change password</h2>
    <form class="form" method="post" action="/profile/password">
      <input type="hidden" name="csrf" value="{esc(csrf)}">
      <label>Current password <input name="current_password" type="password" required></label>
      <label>New password (8+ characters, must be unique)
        <input name="password" type="password" required minlength="8"></label>
      <label>Confirm new password
        <input name="confirm_password" type="password" required minlength="8"></label>
      <button class="btn success" type="submit">Change password</button></form>"""
    return Response(layout("Profile", body, user, flash))


def admin_page(user, csrf, flash):
    with db() as conn:
        users = conn.execute("SELECT * FROM users ORDER BY created_at DESC LIMIT 200").fetchall()
        reqs = conn.execute("SELECT * FROM blood_requests ORDER BY created_at DESC LIMIT 200").fetchall()
    user_rows = "".join(
        f"""<tr><td>{esc(u['name'])}</td><td>{esc(u['email'])}</td><td>{esc(u['role'])}</td>
        <td>{esc(u['blood_group'] or '—')}</td><td>{esc(u['city'])}</td>
        <td>{'active' if u['is_active'] else 'blocked'}</td>
        <td><form method="post" action="/admin/users/{u['id']}/toggle">
        <input type="hidden" name="csrf" value="{esc(csrf)}">
        <button class="linkbtn" type="submit">{'Block' if u['is_active'] else 'Unblock'}</button>
        </form></td></tr>""" for u in users)
    req_rows = "".join(
        f"""<tr><td><a href="/requests/{r['id']}">#{r['id']}</a></td><td>{esc(r['blood_group'])}</td>
        <td>{esc(r['city'])}</td><td>{esc(r['urgency'])}</td><td>{esc(r['status'])}</td>
        <td>{esc(r['needed_by'])}</td></tr>""" for r in reqs)
    body = f"""<h1>Admin panel</h1><h2>Users</h2><div class="tablewrap"><table>
      <tr><th>Name</th><th>Email</th><th>Role</th><th>Group</th><th>City</th><th>Status</th><th></th></tr>
      {user_rows}</table></div><h2>Requests</h2><div class="tablewrap"><table>
      <tr><th>ID</th><th>Group</th><th>City</th><th>Urgency</th><th>Status</th><th>Needed by</th></tr>
      {req_rows}</table></div>"""
    return Response(layout("Admin", body, user, flash))


# ---------------------------------------------------------------- router
def make_session(user_id):
    token = secrets.token_urlsafe(32)
    csrf = secrets.token_urlsafe(24)
    expires = (datetime.now(timezone.utc) + timedelta(days=14)).strftime("%Y-%m-%d %H:%M:%S")
    with db() as conn:
        conn.execute("INSERT INTO sessions(token_hash,user_id,csrf_token,expires_at) VALUES(?,?,?,?)",
                     (hashlib.sha256(token.encode()).hexdigest(), user_id, csrf, expires))
    return f"bb_session={token}; Path=/; HttpOnly; SameSite=Lax; Max-Age=1209600"


def application(environ, start_response):
    init_db()
    method = environ.get("REQUEST_METHOD", "GET")
    parsed = urlparse(environ.get("PATH_INFO", "/"))
    path = parsed.path.rstrip("/") or "/"
    query = parse_qs(environ.get("QUERY_STRING", ""))
    flash = first(query, "msg")
    user, csrf = current_user(environ)
    form = {}
    if method == "POST":
        length = int(environ.get("CONTENT_LENGTH") or 0)
        form = parse_qs(environ["wsgi.input"].read(length).decode("utf-8", "replace"))

    def require_login():
        return None if user else redirect("/login?msg=" + quote("Please log in first."))

    def check_csrf():
        return user and hmac.compare_digest(first(form, "csrf"), csrf or "")

    try:
        if path in ("/static/style.css", "/static/logo.svg"):
            asset = BASE / "static" / path.rsplit("/", 1)[1]
            ctype = "text/css; charset=utf-8" if path.endswith(".css") else "image/svg+xml"
            resp = Response(asset.read_bytes(), content_type=ctype)
        elif path == "/health":
            resp = Response(json.dumps({"status": "ok", "app": "BloodBridge"}),
                            content_type="application/json")
        elif path in ("/api/donors", "/api/requests"):
            with db() as conn:
                if path == "/api/donors":
                    rows = conn.execute(
                        """SELECT name,city,blood_group,is_available,last_donation_date FROM users
                           WHERE role!='admin' AND blood_group IS NOT NULL AND is_active=1 ORDER BY city,name LIMIT 200""").fetchall()
                else:
                    rows = conn.execute(
                        """SELECT id,blood_group,units_needed,hospital,city,urgency,needed_by,status
                           FROM blood_requests WHERE status='open' ORDER BY needed_by LIMIT 200""").fetchall()
            resp = Response(json.dumps([dict(r) for r in rows]), content_type="application/json")
        elif method == "GET" and path == "/":
            resp = home(user, flash)
        elif method == "GET" and path == "/donors":
            resp = donors_page(user, query, flash)
        elif method == "GET" and re.fullmatch(r"/donors/\d+", path):
            resp = donor_detail(user, int(path.rsplit("/", 1)[1]), flash)
        elif method == "GET" and path == "/requests":
            resp = requests_page(user, query, flash)
        elif method == "GET" and path == "/register":
            resp = auth_page("register", user, flash, query)
        elif method == "GET" and path == "/login":
            resp = auth_page("login", user, flash, query)
        elif method == "GET" and path == "/verify":
            resp = verify_page(first(query, "email"), flash)
        elif method == "POST" and path in ("/verify", "/verify/resend"):
            email = first(form, "email").lower()
            with db() as conn:
                row = conn.execute("SELECT * FROM users WHERE email=?", (email,)).fetchone()
            if not row:
                resp = verify_page(email, error="No account found for that email. Register first.")
            elif row["is_verified"]:
                resp = redirect("/login?msg=" + quote("Your account is already verified. Please log in."))
            elif path == "/verify/resend":
                code, emailed = make_verification_code(row["id"], email)
                resp = verify_page(email, flash="A new verification code was created.",
                                   demo_code="" if emailed else code)
            else:
                code = first(form, "code").strip()
                ok = bool(row["verification_code_hash"]) and hmac.compare_digest(
                    hashlib.sha256(code.encode()).hexdigest(), row["verification_code_hash"])
                expired = True
                if row["verification_expires_at"]:
                    try:
                        expired = datetime.fromisoformat(row["verification_expires_at"]) < datetime.now(timezone.utc)
                    except ValueError:
                        expired = True
                if ok and not expired:
                    with db() as conn:
                        conn.execute("""UPDATE users SET is_verified=1, verification_code_hash=NULL,
                                        verification_expires_at=NULL WHERE id=?""", (row["id"],))
                    resp = redirect("/dashboard?msg=" + quote("Account verified. Welcome to BloodBridge!"),
                                    [("Set-Cookie", make_session(row["id"]))])
                elif ok and expired:
                    resp = verify_page(email, error="That code has expired. Use Resend code below.")
                else:
                    resp = verify_page(email, error="Incorrect code. Check it and try again.")
        elif method == "GET" and path == "/forgot":
            resp = forgot_page(first(query, "email"), flash)
        elif method == "POST" and path == "/forgot":
            email = first(form, "email").strip().lower()
            with db() as conn:
                row = conn.execute("SELECT * FROM users WHERE email=?", (email,)).fetchone()
            if not row:
                resp = forgot_page(email, error="No account found for that email. Check the email or register first.")
            else:
                code, emailed = make_reset_code(row["id"], email)
                resp = forgot_page(email, flash="Reset code created. Enter it below with your new password.",
                                   demo_code="" if emailed else code)
        elif method == "POST" and path == "/reset-password":
            email = first(form, "email").strip().lower()
            code = first(form, "code").strip()
            new_password = first(form, "password")
            with db() as conn:
                row = conn.execute("SELECT * FROM users WHERE email=?", (email,)).fetchone()
            if not row:
                resp = forgot_page(email, error="No account found for that email.")
            elif len(new_password) < 8:
                resp = forgot_page(email, error="Password must be at least 8 characters.")
            elif new_password != first(form, "confirm_password"):
                resp = forgot_page(email, error="Passwords do not match. Type the same password twice.")
            elif password_taken(new_password, exclude_id=row["id"]):
                resp = forgot_page(email, error="This password is already taken. Choose a different, unique password.")
            else:
                ok = bool(row["reset_code_hash"]) and hmac.compare_digest(
                    hashlib.sha256(code.encode()).hexdigest(), row["reset_code_hash"])
                expired = True
                if row["reset_expires_at"]:
                    try:
                        expired = datetime.fromisoformat(row["reset_expires_at"]) < datetime.now(timezone.utc)
                    except ValueError:
                        expired = True
                if ok and expired:
                    resp = forgot_page(email, error="That reset code has expired. Request a new code above.")
                elif not ok:
                    resp = forgot_page(email, error="Incorrect reset code. Check it and try again.")
                else:
                    with db() as conn:
                        conn.execute(
                            """UPDATE users SET password_hash=?, is_verified=1,
                               reset_code_hash=NULL, reset_expires_at=NULL WHERE id=?""",
                            (hash_password(new_password), row["id"]))
                        conn.execute("DELETE FROM sessions WHERE user_id=?", (row["id"],))
                    resp = redirect("/login?msg=" + quote(
                        "Password changed successfully. Log in with your new password."))
        elif method == "POST" and path == "/register":
            role = first(form, "role")
            group = first(form, "blood_group") or None
            email = first(form, "email").lower()
            password = first(form, "password")
            error = ""
            if role not in ("donor", "recipient"):
                error = "Choose donor or recipient."
            elif not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", email):
                error = "Enter a valid email address."
            elif len(password) < 8:
                error = "Password must be at least 8 characters."
            elif password != first(form, "confirm_password"):
                error = "Passwords do not match. Type the same password twice."
            elif len(re.sub(r"\D", "", first(form, "phone"))) < 10:
                error = "Enter a valid phone number (at least 10 digits)."
            elif role == "donor" and group not in BLOOD_GROUPS:
                error = "Donors must select a blood group."
            elif not all(first(form, k) for k in ("name", "phone", "city")):
                error = "Name, phone and city are required."
            elif email_taken(email):
                error = "This email already has an account. Log in instead, or use Forgot password."
            elif phone_taken(first(form, "phone")):
                error = "This phone number is already taken by another account. Use a different number."
            elif password_taken(password):
                error = "This password is already taken. Choose a different, unique password."
            if error:
                resp = auth_page("register", user, "", error=error)
            else:
                try:
                    uid = create_user(first(form, "name"), email, password, role,
                                      first(form, "phone"), first(form, "city"),
                                      group if role == "donor" else group, verified=False)
                    code, emailed = make_verification_code(uid, email)
                    resp = verify_page(email, flash="Account created. Verify it to finish registration.",
                                       demo_code="" if emailed else code)
                except sqlite3.IntegrityError:
                    resp = auth_page("register", user, "", error="This email already has an account. Log in instead, or use Forgot password.")
        elif method == "POST" and path == "/login":
            with db() as conn:
                row = conn.execute("SELECT * FROM users WHERE email=?",
                                   (first(form, "email").lower(),)).fetchone()
            if row and row["is_active"] and verify_password(first(form, "password"), row["password_hash"]) \
                    and not row["is_verified"]:
                code, emailed = make_verification_code(row["id"], row["email"])
                resp = verify_page(row["email"],
                                   flash="Your account is not verified yet. Enter the verification code to continue.",
                                   demo_code="" if emailed else code)
            elif row and row["is_active"] and verify_password(first(form, "password"), row["password_hash"]):
                resp = redirect("/dashboard", [("Set-Cookie", make_session(row["id"]))])
            else:
                resp = auth_page("login", user, "", error="Invalid email/password, or the account is blocked.")
        elif method == "POST" and path == "/logout":
            cookie = SimpleCookie(environ.get("HTTP_COOKIE", ""))
            if cookie.get("bb_session"):
                with db() as conn:
                    conn.execute("DELETE FROM sessions WHERE token_hash=?",
                                 (hashlib.sha256(cookie["bb_session"].value.encode()).hexdigest(),))
            resp = redirect("/", [("Set-Cookie", "bb_session=; Path=/; Max-Age=0; HttpOnly; SameSite=Lax")])
        elif method == "GET" and path == "/dashboard":
            resp = require_login() or dashboard(user, csrf, flash)
        elif method == "GET" and path == "/profile":
            resp = require_login() or profile_page(user, csrf, flash)
        elif method == "POST" and path == "/profile":
            if not user or not check_csrf():
                resp = redirect("/login")
            else:
                group = first(form, "blood_group") or None
                if phone_taken(first(form, "phone"), exclude_id=user["id"]):
                    resp = redirect("/profile?msg=" + quote(
                        "This phone number is already taken by another account."))
                elif group is not None and group not in BLOOD_GROUPS:
                    resp = redirect("/profile?msg=" + quote("Choose a valid blood group."))
                else:
                    with db() as conn:
                        conn.execute(
                            """UPDATE users SET name=?,phone=?,city=?,blood_group=?,
                               last_donation_date=?,is_available=? WHERE id=?""",
                            (first(form, "name"), first(form, "phone"), first(form, "city"), group,
                             first(form, "last_donation_date") or None,
                             1 if first(form, "is_available") else 0, user["id"]))
                    resp = redirect("/dashboard?msg=" + quote("Profile saved."))
        elif method == "POST" and path == "/profile/password":
            if not user or not check_csrf():
                resp = redirect("/login")
            elif not verify_password(first(form, "current_password"), user["password_hash"]):
                resp = redirect("/profile?msg=" + quote("Current password is incorrect."))
            elif len(first(form, "password")) < 8:
                resp = redirect("/profile?msg=" + quote("Password must be at least 8 characters."))
            elif first(form, "password") != first(form, "confirm_password"):
                resp = redirect("/profile?msg=" + quote("Passwords do not match."))
            elif password_taken(first(form, "password"), exclude_id=user["id"]):
                resp = redirect("/profile?msg=" + quote(
                    "This password is already taken. Choose a different, unique password."))
            else:
                with db() as conn:
                    conn.execute("UPDATE users SET password_hash=? WHERE id=?",
                                 (hash_password(first(form, "password")), user["id"]))
                resp = redirect("/profile?msg=" + quote("Password changed successfully."))
        elif method == "GET" and path == "/requests/new":
            if not user:
                resp = redirect("/login?msg=" + quote("Log in to request blood."))
            elif user["role"] == "admin":
                resp = redirect("/dashboard?msg=" + quote("Admin accounts do not post blood requests."))
            else:
                resp = new_request_page(user, csrf, flash)
        elif method == "POST" and path == "/requests/new":
            if not user or user["role"] == "admin" or not check_csrf():
                resp = redirect("/login")
            else:
                try:
                    units = int(first(form, "units_needed", "1"))
                    needed = date.fromisoformat(first(form, "needed_by"))
                    if first(form, "blood_group") not in BLOOD_GROUPS or not (1 <= units <= 20):
                        raise ValueError
                    if needed < date.today():
                        raise ValueError("past")
                    if not all(first(form, k) for k in
                               ("patient_name", "hospital", "city", "contact_phone")):
                        raise ValueError
                except ValueError:
                    resp = new_request_page(user, csrf, "", "Check the form: valid group, 1–20 units, and a needed-by date today or later.")
                else:
                    with db() as conn:
                        cur = conn.execute(
                            """INSERT INTO blood_requests(recipient_id,patient_name,blood_group,
                               units_needed,hospital,city,urgency,needed_by,contact_phone,notes)
                               VALUES(?,?,?,?,?,?,?,?,?,?)""",
                            (user["id"], first(form, "patient_name"), first(form, "blood_group"),
                             units, first(form, "hospital"), first(form, "city"),
                             first(form, "urgency") if first(form, "urgency") in
                             ("normal", "urgent", "critical") else "normal",
                             needed.isoformat(), first(form, "contact_phone"), first(form, "notes")))
                    resp = redirect(f"/requests/{cur.lastrowid}?msg=" +
                                    quote("Request posted. Compatible donors are listed below."))
        elif method == "GET" and re.fullmatch(r"/requests/\d+", path):
            resp = request_detail(user, csrf, int(path.rsplit("/", 1)[1]), flash)
        elif method == "POST" and re.fullmatch(r"/requests/\d+/(respond|withdraw|status)", path):
            request_id = int(path.split("/")[2])
            action = path.rsplit("/", 1)[1]
            if not user or not check_csrf():
                resp = redirect("/login")
            elif action == "respond" and user["role"] != "admin":
                with db() as conn:
                    owner = conn.execute("SELECT recipient_id FROM blood_requests WHERE id=?",
                                         (request_id,)).fetchone()
                    if owner and owner["recipient_id"] == user["id"]:
                        resp = redirect(f"/requests/{request_id}?msg=" + quote("This is your own request."))
                        return resp
                    conn.execute(
                        """INSERT INTO donor_responses(request_id,donor_id,message) VALUES(?,?,?)
                           ON CONFLICT(request_id,donor_id) DO UPDATE SET
                           message=excluded.message,status='offered'""",
                        (request_id, user["id"], first(form, "message")))
                resp = redirect(f"/requests/{request_id}?msg=" + quote("Thank you! The recipient can now see your message, offer and phone number on their dashboard."))
            elif action == "withdraw" and user["role"] != "admin":
                with db() as conn:
                    conn.execute("UPDATE donor_responses SET status='withdrawn' WHERE request_id=? AND donor_id=?",
                                 (request_id, user["id"]))
                resp = redirect(f"/requests/{request_id}?msg=" + quote("Offer withdrawn."))
            elif action == "status":
                status = first(form, "status")
                with db() as conn:
                    req = conn.execute("SELECT recipient_id FROM blood_requests WHERE id=?",
                                       (request_id,)).fetchone()
                    if req and status in ("open", "fulfilled", "cancelled") and \
                            (req["recipient_id"] == user["id"] or user["role"] == "admin"):
                        conn.execute("UPDATE blood_requests SET status=?,updated_at=datetime('now') WHERE id=?",
                                     (status, request_id))
                        if status == "fulfilled":
                            conn.execute(
                                """UPDATE donor_responses SET status='completed'
                                   WHERE request_id=? AND status='offered'""", (request_id,))
                            conn.execute(
                                """UPDATE users SET last_donation_date=date('now') WHERE id IN
                                   (SELECT donor_id FROM donor_responses
                                    WHERE request_id=? AND status='completed')""", (request_id,))
                resp = redirect(f"/requests/{request_id}?msg=" + quote("Status updated."))
            else:
                resp = redirect("/dashboard?msg=" + quote("That action is not available for your role."))
        elif method == "GET" and path == "/admin":
            resp = admin_page(user, csrf, flash) if user and user["role"] == "admin" \
                else redirect("/login?msg=" + quote("Admin login required."))
        elif method == "POST" and re.fullmatch(r"/admin/users/\d+/toggle", path):
            if not user or user["role"] != "admin" or not check_csrf():
                resp = redirect("/login")
            else:
                target = int(path.split("/")[3])
                with db() as conn:
                    if target != user["id"]:
                        conn.execute("UPDATE users SET is_active=1-is_active WHERE id=?", (target,))
                resp = redirect("/admin?msg=" + quote("User status updated."))
        else:
            resp = Response(layout("Not found", "<h1>Page not found</h1><p><a href='/'>Go home</a></p>", user),
                            "404 Not Found")
    except Exception as exc:  # keep the demo alive; log details server-side
        print(f"ERROR {method} {path}: {exc!r}")
        resp = Response(layout("Error", "<h1>Something went wrong</h1><p>Please try again.</p>", user),
                        "500 Internal Server Error")
    start_response(resp.status, resp.headers)
    return [resp.body]


def main():
    parser = argparse.ArgumentParser(description="BloodBridge website")
    # Hosting platforms (Render, Railway, ...) set PORT and need host 0.0.0.0.
    # Locally these defaults still work: open http://127.0.0.1:8000
    parser.add_argument("--host", default=os.environ.get("HOST", "0.0.0.0"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8000")))
    parser.add_argument("--seed", action="store_true", help="create demo accounts and sample requests")
    args = parser.parse_args()
    init_db()
    if args.seed or os.environ.get("SEED_DEMO") == "1":
        seed_demo()
    print(f"BloodBridge running at http://{args.host}:{args.port}  (database: {DB_PATH})", flush=True)
    from socketserver import ThreadingMixIn
    from wsgiref.simple_server import WSGIServer

    class ThreadingWSGIServer(ThreadingMixIn, WSGIServer):
        daemon_threads = True

    with make_server(args.host, args.port, application, server_class=ThreadingWSGIServer) as server:
        server.serve_forever()


if __name__ == "__main__":
    main()
