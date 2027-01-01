# TidyDoc

Upload a scattered document, say in plain words how it should look, and download it formatted.

> Times New Roman 12, double spacing, justified, chapter titles bold and centred, number the pages at the
> bottom, add a table of contents.

## Run it on your computer

You need Python 3.11 or newer (developed and tested on 3.13) and LibreOffice (used to measure pages and make the PDF).

```bash
python -m venv .venv
source .venv/bin/activate            # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt
alembic upgrade head                 # creates the database
uvicorn app.main:create_app --factory --reload
```

Open http://localhost:8000. The API reference is at http://localhost:8000/docs.

The server runs on Linux and macOS. On Windows use WSL or Docker. On macOS, put LibreOffice's `soffice`
on your PATH:

```bash
export PATH="/Applications/LibreOffice.app/Contents/MacOS:$PATH"
```

On a Mac, always install `requirements-dev.txt`: it picks versions of `cryptography` and `pypdfium2` that still run on
macOS 12. Servers use the newer ones in `requirements.txt`.

## Run it with Docker

```bash
docker compose up --build
```

## Put it online

1. Copy `.env.example` to `.env` and set `TIDYDOC_PRODUCTION=true`.
2. Run `python -m app.cli new-key` and put the result in `TIDYDOC_MASTER_KEYS`. Keep a copy in a password manager, away
   from the data backups. **If the key is lost, nobody can open the stored files again.** The server does not start
   without it.
3. Put an HTTPS proxy in front (Caddy, Nginx). Sign-in cookies are only sent over HTTPS in production.
4. Set `FORWARDED_ALLOW_IPS` to the proxy's address so that rate limits see real visitors.
5. Allow at least 2 GB of memory. LibreOffice does not fit on most free hosting plans.
6. Without Docker, point `TMPDIR` to a folder in memory (such as `/dev/shm`): uploads and working copies pass through it.
7. Back up the `data` volume, but never together with the master key.

## Everyday commands

| Command | Purpose |
|---|---|
| `pytest` | Run all tests |
| `ruff check . && ruff format .` | Check and format the code |
| `alembic revision --autogenerate -m "what changed"` | New database migration |
| `python -m app.cli promote you@example.com` | Make a user an administrator |
| `python -m app.cli reset-password user@example.com` | Set a new password for a user who forgot theirs |
| `python -m app.cli new-key` | Create a master key |
| `python -m app.cli rotate-keys` | Move everything to the newest master key |
| `pip-audit -r requirements.txt` | Check the libraries for known security problems |

### Changing the master key

1. Run `python -m app.cli new-key`. Put the new key **first** in `TIDYDOC_MASTER_KEYS`, then a comma, then the old one.
2. Restart the server. New files now use the new key, and old files still open.
3. At a quiet moment, run `python -m app.cli rotate-keys`.
4. When it reports no problems, remove the old key and restart.

GitHub Actions (`.github/workflows/tests.yml`) runs the tests, the code checks, the migrations and the Docker image on
every push.

Design decisions, security and known limits are in [docs/ENGINEERING.md](docs/ENGINEERING.md).
