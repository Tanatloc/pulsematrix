"""Forgot a password: `python -m app.reset_password <account>` on the server
(in Docker: `docker compose exec pulsematrix python -m app.reset_password <account>`).

Prints a temporary password and signs that account out everywhere; at the next sign-in it has to
choose a new one. The data stays."""
import secrets
import sys

from .main import accounts

if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit("Usage: python -m app.reset_password <account>. Accounts: "
                 + ", ".join(x["name"] for x in accounts.list()))
    a = accounts.by_name(sys.argv[1])
    if not a:
        sys.exit(f"No account called {sys.argv[1]!r}")
    temp = "-".join(secrets.token_hex(2) for _ in range(4))
    accounts.set_password(a["id"], temp, must_change=True)
    accounts.end_all(a["id"])
    print(f"Temporary password for {a['name']}: {temp}\nSign in with it; PulseMatrix then asks for a new one.")
