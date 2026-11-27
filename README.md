# PulseMatrix

Your watch data, on your own phone or your own server. No cloud account, no tracking.

PulseMatrix reads what your watch records (activities, sleep, heart rate, HRV, stress, steps, workouts)
and turns it into the pages you know from the big fitness apps: readiness, training load, VO2 max,
race predictions, sleep stages, personal records and more. All of it is calculated on your own device.

It has two parts:

- **The Android app** ([pulsematrix-android](https://github.com/Tanatloc/pulsematrix-android)): pairs with your watch (built on [Gadgetbridge](https://gadgetbridge.org)) and
  shows PulseMatrix. It can keep everything on the phone, or send it to your own server.
  (A hosted PulseMatrix cloud, for people without a server, is coming later.)
- **The server** (this folder): a small web app you can host yourself, so you can also open
  PulseMatrix in a browser and keep your history safe off the phone.

Supported watches: Garmin (tested on a Venu 3) and Huawei / Honor (experimental, e.g. Watch Fit 4).
Other watches that Gadgetbridge supports may work partly. Pages for things your watch does not
measure are simply left out.

## Host it yourself

You need a computer that stays on (a home server, a Raspberry Pi 4/5, a NAS with Docker, a small VPS)
with Docker installed.

```sh
git clone https://github.com/Tanatloc/pulsematrix.git
cd pulsematrix
docker compose up -d
```

Open `http://<that computer's address>:8770` from your home network, create your account and fill in
your profile. That's it.

In the Android app, choose **My own server (self-hosted)**, enter the same address and sign in once.

### Family and friends

One server can hold several people. In **Settings → People on this server**, the first account
(the admin) adds an account with a temporary password; that person signs in with it, in the app or a
browser, and chooses their own password. Everyone has their own data, settings and connectors:
nobody sees anyone else's, the admin neither. Removing an account removes all of its data.

### Settings (optional)

Put any of these in a file called `.env` next to `docker-compose.yml`:

| Setting | Default | What it does |
|---|---|---|
| `PULSE_PORT` | `8770` | Port on your computer |
| `PULSE_BIND` | `0.0.0.0` | `127.0.0.1` to only allow a reverse proxy on the same machine |
| `PULSE_TZ` | `Europe/Brussels` | Your time zone (days start at local midnight) |
| `PULSE_DATA_DIR` | a Docker volume | A folder instead, e.g. `./data` (must be writable by user id 1000) |
| `PULSE_DOMAIN` | | Your domain name, for HTTPS (see below) |

### Outside your home

PulseMatrix asks for a password, so you can reach it from anywhere. There are two ways:

**A. Port forward with HTTPS** (simplest, needs a domain name)

1. Get a name that points to your home: your own domain, or a free one from a dynamic DNS service
   such as [DuckDNS](https://www.duckdns.org) (it follows your home IP address when it changes).
2. On your router, forward ports **80 and 443** to the computer running PulseMatrix.
   Do not forward port 8770.
3. Put the name in `.env` and start PulseMatrix with HTTPS:

   ```sh
   echo "PULSE_DOMAIN=pulse.example.org" >> .env
   docker compose --profile https up -d
   ```

   [Caddy](https://caddyserver.com) gets a free certificate from Let's Encrypt and renews it by itself.
4. Open `https://pulse.example.org`, and use that address in the Android app.

**B. VPN** (nothing opened on your router)

Keep PulseMatrix inside your home network and connect to it with WireGuard or
[Tailscale](https://tailscale.com). Addresses on a VPN count as your home network.

**How the sign-in protects you**
- The first account can only be created from your home network, so nobody can claim a new server that
  is already reachable from the internet. There is no open sign-up: only the admin adds accounts.
- From outside, signing in only works over HTTPS, so the password never travels in the clear.
- After 5 wrong passwords an address has to wait 15 minutes.
- The password is stored salted and hashed (PBKDF2), sessions only as a hash.
- Forgot a password? On the server: `docker compose exec pulsematrix python -m app.reset_password <name>`
  prints a temporary one (or the admin gives one in Settings).
- A script that reads PulseMatrix (a monitor, for example) gets its own sign-in with
  `docker compose exec pulsematrix python -m app.new_token <name> <what it is for>`, sent as
  `Authorization: Bearer <token>`.

Running your own reverse proxy (nginx, Traefik) instead of Caddy works too: let it set
`X-Forwarded-For` and `X-Forwarded-Proto`, and run it on the same machine or network.

### Updating

```sh
git pull && docker compose up -d --build
```

### Back-up

Everything lives in the data volume: `accounts.db` (who may sign in), the first account's `pulse.db`
(SQLite) and original watch files in `fit/`, and every other account in `users/<id>/`. Copy that
folder (stop PulseMatrix first, or use `sqlite3 .backup`), or see `tools/backup.sh` for a nightly
copy while it runs. In local mode: **Settings → Your data → Save a backup** in the Android app.

## Connectors

Optional links to apps you already use. Each one only reads; nothing is connected unless you set it up
in Settings.

- **Hevy**: strength workouts and sets (Hevy Pro API key, or a CSV export).
- **MacroMatrix**: food diary and weight.

Strength sets logged on a Garmin watch (lap button after each set) show up without any connector.

## How it works

- Python (FastAPI) with SQLite, plain JavaScript front end, no build step.
- `app/fit.py`, `app/health.py`: Garmin FIT files. `app/gadgetbridge_db.py`: Huawei and other watches,
  read from Gadgetbridge's database.
- `app/training.py`, `app/analysis.py`: load (TRIMP), readiness, VO2 max estimate, best efforts, zones.
- Map tiles (OpenStreetMap) are fetched by the server and cached, so the map never reveals your location
  to a third party from your phone.

Run it without Docker:

```sh
python -m venv .venv && .venv/bin/pip install -r requirements.txt
PULSE_DATA=data .venv/bin/uvicorn app.main:app --port 8770
```

## Privacy

See [PRIVACY.md](PRIVACY.md). In short: PulseMatrix has no servers of its own and collects nothing.

## License

GNU Affero General Public License v3.0 (see [LICENSE](LICENSE)). The Android app is a fork of
Gadgetbridge, also AGPL-3.0. Names of Garmin, Huawei, Hevy and other products belong to their owners;
PulseMatrix is not affiliated with them.
