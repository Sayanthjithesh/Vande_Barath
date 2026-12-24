# Vande Barath Train Reservation

A Python Flask-based railway reservation system with:
- Typewriter-style Vande Barath opening and guided booking stepper
- Site-wide translucent Vande Barath watermark, shared tricolor logo, and Indian-flag-inspired hero accents
- Animated Vande Barath loading screen with Indian tricolor branding
- Hero section Vande Bharat ad carousel (moving pictures)
- Interactive coach seat map, passenger details, timed seat holds, and simulated checkout
- Coordinate-based route maps and scheduled stop timelines
- Passenger accounts, booking history, PNR lookup, and tricolor-branded ticket PDFs with the Vande Barath logo
- Daily demo connector schedules between all 18 stations, plus sample services (not live railway data)
- Account registration/sign-in required before searching or booking; account-linked booking history
- Simulated bookings and payments; no real payment credentials are collected
- Automated tests (pytest)

## Run the application (one command)

**Windows PowerShell:**
```powershell
.\run.ps1
```

**Windows Command Prompt:**
```cmd
run.bat
```

**Prepare the environment without starting the server:**
```powershell
.\setup.ps1
```

**Manual (any OS):**
```bash
pip install -r requirements.txt
python -c "import app as app_module, os; os.makedirs(app_module.app.instance_path, exist_ok=True); app_module.initialize_database()"
python app.py
```

Then open: **http://localhost:5000**

## Deploy on Vercel with persistent bookings

Vercel's application filesystem is not a persistent database. The live app uses Supabase PostgreSQL:

1. Create a Supabase project. From the project dashboard, click **Connect**, choose **Direct → Transaction pooler**, and copy its connection string. Replace its password placeholder with your Supabase database password. URL-encode special characters in the password if needed.
2. Initialize the new/empty Supabase database:
   ```powershell
   python .\setup_supabase.py
   ```
   When prompted, paste the URL-encoded Transaction Pooler URI; it is visible in the terminal. The setup script creates the PostgreSQL schema and demo schedules, and refuses to run if any app table already contains data.
   To add newly introduced demo schedules to a database that is already initialized, run `python .\setup_supabase.py --extend-schedule`. This mode only inserts missing rows and does not delete or update existing data.
3. In the Vercel project's **Settings → Environment Variables**, add `SUPABASE_DATABASE_URL` with the same connection string and `SECRET_KEY` with a long, random value used to secure Flask sessions.
4. Redeploy the Vercel project.

Vercel requests connect to Supabase PostgreSQL and do not write booking data to the deployment filesystem. If the remote database has not been initialized, the app returns a configuration error rather than showing empty schedules. Existing local SQLite or previous Vercel bookings are not copied automatically. Keep the database URL and secret key in environment settings; never put them in browser code or source control. Local development continues to use `instance/reservation.db`.

## What it does

1. Installs Flask, Psycopg, and pytest
2. Uses local SQLite (`instance/reservation.db`) or the configured Supabase database
3. Seeds demo schedules locally; use `setup_supabase.py` to initialize Supabase
4. Runs the automated tests
5. Starts the web server

## Booking flow

1. Search by station name or code and select a scheduled service.
2. Review the route timeline/map and choose seats in a coach.
3. Enter passenger details and a confirmation email. Selected seats are held for 15 minutes.
4. Choose a simulated payment result. Successful simulation confirms the booking, sends a confirmation email when SMTP is configured, and displays a Vande Barath confirmation popup. Failed or expired attempts release the seats.
5. Review the PNR and download a branded, clearly marked demo ticket PDF. The reservation is not valid for travel.
6. Create an account or sign in before entering the booking app. New bookings are linked to that account and appear with passenger, seat, fare, and PNR details in the **Bookings** section.
7. Link an older booking with its PNR if it was booked using the same email address as the account.
8. Demo schedules run every day for every distinct pair of seeded stations, with bookings supported through December 31, 2027. These are sample schedules, not live railway data.

## Confirmation email setup

Email is sent only after simulated payment succeeds. Configure an SMTP provider in the same PowerShell session used to launch the app:

```powershell
$env:MAIL_SERVER = "smtp.example.com"
$env:MAIL_PORT = "587"
$env:MAIL_USE_TLS = "true"
$env:MAIL_USERNAME = "your-smtp-user"
$env:MAIL_PASSWORD = "your-smtp-password"
$env:MAIL_DEFAULT_SENDER = "bookings@example.com"
.\run.ps1
```

Use your provider's SMTP host and an app-specific password where required. Do not commit credentials. If SMTP is not configured or delivery fails, the booking remains confirmed, the PNR page reports the email status, and the demo PDF can still be downloaded.

### Other notification options

The app also keeps booking details in its configured database and exposes them through the PNR lookup and signed-in **Bookings** section, so email is not required to retrieve a ticket. SMS can be added through an SMS provider; WhatsApp delivery requires the official WhatsApp Business Cloud API (or a provider such as Twilio), recipient opt-in, provider credentials, and approved message templates. No SMS or WhatsApp messages are sent unless that provider is configured.

## Routes

| URL | Description |
|-----|-------------|
| `/` | Home with Vande Bharat ad carousel + journey search |
| `/search?from=NDLS&to=BSB&date=2026-12-25` | Train search results |
| `/route/VB2001?from=NDLS&to=BSB` | Scheduled route timeline and coordinate map |
| `/seat-map/VB2001?class=CC&from=NDLS&to=BSB&date=2026-12-25` | BookMyShow-style 3D seat map |
| `/account` | Passenger registration and sign-in |
| `/dashboard` | Account-linked booking history |
| `/bookings` | Signed-in booking history with passenger details and ticket links |
| `/bookings/claim` | Link an earlier booking using its PNR and the account's email |
| `/api/book` | Create a pending booking and hold seats (POST JSON) |
| `/payment/<PNR>` | Complete a simulated payment |
| `/api/payments` | Process a simulated payment (POST JSON) |
| `/pnr` or `/pnr/<PNR>` | PNR lookup and booking status |
| `/ticket/<PNR>` | Download a demo PDF ticket after confirmation |

## Tests

```bash
python -m pytest tests/ -v
```

Tests run against a temporary SQLite database — no external services required.

## Tech stack

- Python 3.13 + Flask 3.1.3
- SQLite locally; Supabase PostgreSQL for persistent Vercel deployments
- Psycopg 3 for PostgreSQL access
- PyTest for automated testing
- Vanilla HTML/CSS/JS (no build step)

The Flask app uses SQLite and runs locally without Java, Maven, MySQL, or external payment services. Route maps use stored station coordinates and do not show rail-track geometry or live train locations. Set `SECRET_KEY` in the environment when using a persistent deployment; the app generates a temporary development key otherwise.
