"""Checks a running TidyDoc from the outside:  python scripts/smoke_test.py http://127.0.0.1:8000

Makes a throwaway account, formats a small document, cleans a small list, lays out a letter, and deletes the account again.
"""

import secrets
import sys
import time

import httpx


def wait_for(site: httpx.Client, address: str) -> None:
    deadline = time.monotonic() + 120
    while (job := site.get(address).raise_for_status().json())["status"] in ("queued", "working"):
        assert time.monotonic() < deadline, f"{address} was not finished in two minutes"
        time.sleep(0.5)
    assert job["status"] == "ready", job["error"]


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
            wait_for(site, f"/api/documents/{job['id']}")
            assert site.get(f"/api/documents/{job['id']}/download/pdf").content.startswith(b"%PDF")

            table = {"file": ("list.csv", "Name,Phone\n Amina ,08031234567\nBola,+2348051234567\n")}
            job = site.post("/api/cleanings", files=table).raise_for_status().json()
            wait_for(site, f"/api/cleanings/{job['id']}")
            cleaned = site.get(f"/api/cleanings/{job['id']}/download/csv").raise_for_status()
            assert '"Amina","08031234567"' in cleaned.text and '"Bola","08051234567"' in cleaned.text

            letter = {
                "template": "formal",
                "fields": {"salutation": "Dear Sir,", "body": "Hello.", "name": "Ada"},
            }
            job = site.post("/api/letters", json=letter).raise_for_status().json()
            wait_for(site, f"/api/letters/{job['id']}")
            assert site.get(f"/api/letters/{job['id']}/download/pdf").content.startswith(b"%PDF")
        finally:
            site.post("/api/auth/delete", json={"password": password}).raise_for_status()
    print("TidyDoc works.")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000")
