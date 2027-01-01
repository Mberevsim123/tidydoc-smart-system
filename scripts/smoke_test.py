"""Checks a running TidyDoc from the outside:  python scripts/smoke_test.py http://127.0.0.1:8000

Makes a throwaway account, formats a small document, downloads it and deletes the account again.
"""

import secrets
import sys
import time

import httpx


def main(address: str) -> None:
    with httpx.Client(base_url=address, timeout=30, headers={"X-Requested-With": "tidydoc"}) as site:
        health = site.get("/healthz").json()
        assert health == {"status": "ok"}, health
        password = secrets.token_urlsafe(16)
        account = {
            "email": f"smoke-{secrets.token_hex(6)}@example.com",
            "name": "Smoke",
            "password": password,
        }
        site.post("/api/auth/register", json=account).raise_for_status()
        try:
            form = {"instructions": "Arial 12, number the pages", "text": "# Hello\n\nA small test."}
            job = site.post("/api/documents", data=form).raise_for_status().json()
            deadline = time.monotonic() + 120
            while job["status"] in ("queued", "working"):
                assert time.monotonic() < deadline, "the document was not formatted in two minutes"
                time.sleep(0.5)
                job = site.get(f"/api/documents/{job['id']}").raise_for_status().json()
            assert job["status"] == "ready", job["error"]
            assert site.get(f"/api/documents/{job['id']}/download/pdf").content.startswith(b"%PDF")
        finally:
            site.post("/api/auth/delete", json={"password": password}).raise_for_status()
    print("TidyDoc works.")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000")
