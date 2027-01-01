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

On a Mac, always install `requirements-dev.txt`: it picks a `pypdfium2` that still runs on macOS 12. Servers use the newer
one in `requirements.txt`.

## Run it with Docker

```bash
docker compose up --build
```

## Put it online

1. Copy `.env.example` to `.env` and set `TIDYDOC_PRODUCTION=true`.
2. Put an HTTPS proxy in front (Caddy, Nginx). Sign-in cookies are only sent over HTTPS in production.
3. Set `FORWARDED_ALLOW_IPS` to the proxy's address so that rate limits see real visitors.
4. Allow at least 2 GB of memory. LibreOffice does not fit on most free hosting plans.
5. Back up the `data` volume.

## Everyday commands

| Command | Purpose |
|---|---|
| `pytest` | Run all tests |
| `ruff check . && ruff format .` | Check and format the code |
| `alembic revision --autogenerate -m "what changed"` | New database migration |
| `python -m app.cli promote you@example.com` | Make a user an administrator |
| `python -m app.cli reset-password user@example.com` | Set a new password for a user who forgot theirs |
| `pip-audit -r requirements.txt` | Check the libraries for known security problems |

GitHub Actions (`.github/workflows/tests.yml`) runs the tests, the code checks, the migrations and the Docker image on
every push.

Design decisions, security and known limits are in [docs/ENGINEERING.md](docs/ENGINEERING.md).
