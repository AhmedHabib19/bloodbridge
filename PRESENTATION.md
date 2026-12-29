# BloodBridge — Presentation Guide

Slides are in `BloodBridge-Presentation.pptx` (8 slides). Below is what to say on each slide, the exact live-demo steps, and likely viva questions with short answers.

## Slide-by-slide script

1. **Title — BloodBridge**
   "BloodBridge is a website that connects blood donors with people who urgently need blood."

2. **The problem**
   "When a patient needs blood, families waste precious time calling people one by one and posting on social media. There is no single place to find a willing donor of the right group in the right city."

3. **Our solution**
   "BloodBridge has two kinds of users. Donors register their blood group, city and availability. Recipients post a request with the group, hospital and urgency. The system matches them using blood-group compatibility."

4. **How it works (flow)**
   "Recipient posts a request → system lists compatible donors → donor offers to help → recipient sees the offer and phone number → request is marked fulfilled."

5. **Features**
   Registration/login for donors and recipients, donor search by group/compatibility/city, urgency levels, donor offers, privacy (phone numbers only for logged-in recipients), admin panel, 90-day next-eligible date for donors.

6. **Technology & database**
   "Built with Python and an SQLite database. Four tables: users, blood_requests, donor_responses, sessions. Passwords are hashed, never stored in plain text."

7. **Live demo** — follow the demo script below.

8. **Future work & conclusion**
   SMS/email alerts, maps/distance, hospital verification, online deployment. "BloodBridge reduces the time between needing blood and finding a donor."

## Live demo script (about 3 minutes)

Before class: run `py app.py --seed` (Windows) or `python3 app.py --seed`, open http://127.0.0.1:8000, and keep the terminal open. Test once at home.

1. **Home page** — point out stats and urgent open requests.
2. **Register a new donor** (use your own name, group e.g. B+, your city) → you land on the **Donor dashboard** showing requests you can help with.
3. Log out. **Log in as recipient**: `recipient@bloodbridge.local` / `demo1234`.
4. Click **Post a blood request** — fill patient name, group O+, 2 units, hospital, city, urgency = urgent, needed-by = tomorrow → submit. Point out the **compatible donors** listed under the request.
5. Log out. **Log in as donor**: `donor@bloodbridge.local` / `demo1234` → open that request → write "I can donate today" → **Offer to donate**.
6. Log back in as recipient → open the request → show the donor offer with phone number → mark **Fulfilled**.
7. (If time) **Admin**: `admin@bloodbridge.local` / `admin1234` → show user/request tables and block/unblock.
8. (If time) Show **Find donors** search and filter by blood group/city.

Tip: use two browser windows (one normal, one incognito) so donor and recipient stay logged in at the same time — switching becomes instant.

## Likely viva questions

- **Why SQLite?** Zero setup, single file, perfect for a project/demo; the schema can move to MySQL/PostgreSQL later.
- **How does matching work?** A compatibility table in code: O− can give to everyone, AB+ can receive from everyone, etc. Donor dashboard only shows requests the donor's group can serve.
- **How are passwords stored?** Hashed with PBKDF2 + salt — the database never contains the real password.
- **Privacy?** Donor phone numbers are hidden publicly; only logged-in recipients/admins see them.
- **What stops spam/fake users?** Admin can block users; future work: phone/email verification.
- **Donation gap?** After a fulfilled request, the donor's last-donation date updates and the dashboard shows the next eligible date after 90 days. Final eligibility is decided by the hospital.
- **How would you deploy it?** Any Python host; change demo passwords, use HTTPS, move to a production database.

## If the teacher asks about sources

Be straight: similar open-source blood-donation projects exist on GitHub (e.g. BloodBridge front-end/back-end repos), and this version was prepared as a simple, runnable Python + SQLite implementation of the same idea so it works offline in class with no installs. Offer to show the code structure (`app.py`, `schema.sql`) — knowing the flow above is what matters.
