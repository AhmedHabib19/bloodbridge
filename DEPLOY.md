# BloodBridge — Put it on GitHub and host it live (step by step)

Important first: **GitHub itself does not run your website.** GitHub stores your code.
GitHub Pages only hosts static HTML/CSS/JS — it cannot run Python or a database.
So the correct flow is:

**Your laptop → push code to GitHub → connect GitHub to Render (free) → Render runs it → you get a live link** like `https://bloodbridge-xxxx.onrender.com`

---

## EASIEST WAY: Push with VS Code (no commands)

If you have Visual Studio Code installed, skip Steps 2–4 below and do this instead.
(You still need a GitHub account — Step 1 — and Git installed — Step 3.)

1. Unzip `BloodBridge.zip`. In VS Code: **File → Open Folder** → select the inner
   `bloodbridge` folder (the one containing `app.py`). This matters: `app.py` must be
   at the top level of the repo, or Render won't find it.
2. Click the **Source Control** icon on the left sidebar (branch/fork shape),
   or press `Ctrl+Shift+G`.
3. Click **Initialize Repository**.
4. You'll see your files listed. Hover over **Changes** and click the **+**
   (Stage All Changes).
5. In the message box at the top, type: `BloodBridge complete website with database`
6. Click the **✓ Commit** button.
7. Click **Publish Branch**. VS Code asks you to sign in to GitHub in your browser —
   sign in and authorize.
8. Choose **Publish to GitHub public repository** and name it `bloodbridge`.
9. Done — VS Code creates the repo and pushes everything. It will offer to open
   the repo in your browser; check that `app.py` is visible there. ✅

Later, after editing any file: Source Control → **+** → type a message → **✓ Commit**
→ **Sync Changes** (the circular arrows). Render redeploys automatically after each push.

Other VS Code uses for this project:
- **Test locally:** Terminal → New Terminal → `py app.py --seed`, then open http://127.0.0.1:8000
- **Edit:** `static/style.css` for colours/design, `README.md` for project info.
- Do NOT use the "Live Server" extension for this project — it only serves static
  HTML and cannot run the Python backend/database.

Then continue with **Step 5 (Render hosting)** below.

---

## Step 1: Make a GitHub account (2 minutes)

1. Go to https://github.com → **Sign up** → use your email, make a username and password.
2. Verify your email.

## Step 2: Create an empty repository (1 minute)

1. Click the **+** at the top right → **New repository**.
2. Repository name: `bloodbridge`
3. Choose **Public**.
4. Do NOT tick "Add a README" (your project already has one).
5. Click **Create repository**. Keep this page open — it shows commands you'll use.

## Step 3: Install Git on your laptop (once)

Download from https://git-scm.com/download/win and install with default options.
Check it worked: open `cmd` and type `git --version`.

## Step 4: Push your code to GitHub

Open the `bloodbridge` folder, right-click → **Open in Terminal** (or open cmd and `cd` into the folder).
Then run these commands one by one (replace `YOUR-USERNAME`):

```bash
git init
git add .
git commit -m "BloodBridge complete website with database"
git branch -M main
git remote add origin https://github.com/YOUR-USERNAME/bloodbridge.git
git push -u origin main
```

The first push will open a browser window asking you to log in to GitHub — log in and authorize.
Refresh your GitHub repo page: your files (`app.py`, `schema.sql`, `static/style.css`, ...) should be there. ✅

> Easier alternative if commands scare you: install **GitHub Desktop** (desktop.github.com),
> log in, **File → Add local repository** → choose the `bloodbridge` folder →
> **Publish repository**. Same result, no commands.

## Step 5: Host it live on Render (free, 5 minutes)

1. Go to https://render.com → **Get Started** → **Sign in with GitHub** (use the same account).
2. Click **New +** → **Web Service**.
3. Choose your `bloodbridge` repository → **Connect**.
4. Render reads `render.yaml` from your repo automatically. If it asks, use:
   - Runtime: **Python 3**
   - Build command: `echo ok` (nothing to install)
   - Start command: `python app.py --seed`
   - Instance type: **Free**
5. Click **Create Web Service** and wait 2–5 minutes while it deploys.
6. At the top you'll see your live link, like `https://bloodbridge-xxxx.onrender.com`. Open it — that's your website, live on the internet. 🎉

### Good to know about free hosting

- The free service **sleeps after ~15 minutes** of no visits. First open after sleeping takes ~30–60 seconds to wake up. **Open your link 5 minutes before your presentation** so it's awake.
- The SQLite database on free hosting resets when the service restarts/redeploys. That's why the start command includes `--seed` — demo accounts and sample requests are recreated automatically every time.
- Every time you `git push` new code, Render redeploys automatically.

## Step 6: Present

- Show the live link in the browser (not localhost).
- Show your GitHub repo page to prove the code is pushed.
- Demo logins: `donor@bloodbridge.local` / `demo1234`,
  `recipient@bloodbridge.local` / `demo1234`, `admin@bloodbridge.local` / `admin1234`.
- Keep the local copy + `run.bat` on your laptop as a backup in case the classroom internet fails.
