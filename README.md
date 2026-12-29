# BloodBridge — Blood Donor & Recipient Website

BloodBridge connects two kinds of users:

- **Donors** — register with their blood group, city and availability, see requests they can help with, and offer to donate.
- **Recipients** (people who need blood) — post a blood request (group, units, hospital, city, urgency, needed-by date), search compatible donors, and see donor offers with contact numbers.

An **admin** account can view all users/requests and block or unblock users.

## Technology

- **Python 3** (standard library only — nothing to install)
- **SQLite** database (`bloodbridge.db`, created automatically)
- HTML/CSS pages rendered by the server, plus JSON APIs (`/api/donors`, `/api/requests`, `/health`)

## How to run (for presentation/demo)

You only need Python 3 installed. No `pip install`, no Node, no database server.

**Windows:** double-click `run.bat`, or in a terminal:

```bat
cd bloodbridge
py app.py --seed
```

**Mac / Linux:**

```bash
cd bloodbridge
python3 app.py --seed
```

Then open **http://127.0.0.1:8000** in your browser. Press `Ctrl+C` to stop.

`--seed` creates demo accounts and sample requests (safe to run again; it does not duplicate them).

### Demo logins

| Role      | Email                        | Password   |
|-----------|------------------------------|------------|
| Donor     | donor@bloodbridge.local      | demo1234   |
| Donor     | donor2@bloodbridge.local     | demo1234   |
| Recipient | recipient@bloodbridge.local  | demo1234   |
| Admin     | admin@bloodbridge.local      | admin1234  |

> Demo accounts are for classroom presentation only. Change/remove them before any real deployment.

## Features

- Register with confirm-password + phone validation, then verify the account with a 6-digit code (emailed when SMTP env vars are set; shown on screen in demo mode). Log in / log out with hashed passwords (PBKDF2), database sessions, CSRF protection
- Request page shows a clear "How to help" contact section: logged-in donors see the contact number (tap-to-call) and can offer; visitors are guided to log in/register as donors
- Donor search by blood group, by **compatibility** for a patient's group, and by city
- Blood compatibility logic (e.g. O− is the universal donor, AB+ the universal recipient)
- Post, view, filter blood requests (group / urgency / city); urgency badges: normal, urgent, critical
- Donors offer to help on a request; recipient sees offers and donor phone numbers
- Donor phone numbers are hidden from the public — only logged-in recipients/admins see them
- Request status: open → fulfilled / cancelled; fulfilling updates donors' last-donation date
- 90-day whole-blood donation interval → "next eligible" date on the donor dashboard
- Admin panel: list users and requests, block/unblock users
- JSON API endpoints for donors and requests

## Database design (SQLite — see `schema.sql`)

- `users` — name, email, password hash, role (donor/recipient/admin), phone, city, blood group, availability, last donation date, active flag
- `blood_requests` — recipient, patient, blood group, units, hospital, city, urgency, needed-by, contact phone, notes, status
- `donor_responses` — which donor offered on which request (unique per pair), message, status
- `sessions` — hashed session tokens with CSRF token and expiry

## Project structure

```
bloodbridge/
├── app.py          # whole web app: routes, pages, auth, matching logic
├── schema.sql      # database tables
├── static/
│   └── style.css   # styling
├── run.bat         # Windows one-click start
├── run.sh          # Mac/Linux one-click start
├── README.md
└── PRESENTATION.md # slide outline + demo script + viva Q&A
```

## Notes / future work

- Email/SMS alerts to compatible donors when a critical request is posted
- Map / distance-based donor ranking
- Hospital/blood-bank verification and inventory
- Deploy online (any host that runs Python) with a production database

Final donor eligibility and screening are always decided by the hospital/blood bank — the website only connects people.
