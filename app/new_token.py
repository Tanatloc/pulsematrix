"""A sign-in for a script (a monitor, a backup job):
`python -m app.new_token <account> [name]` on the server
(in Docker: `docker compose exec pulsematrix python -m app.new_token <account> [name]`).

Prints a token; the script sends it as `Authorization: Bearer <token>` and sees that account's data.
It works like a signed-in device: "Sign out everywhere" and changing the password end it too."""
import sys

from .main import accounts

if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit("Usage: python -m app.new_token <account> [name]")
    a = accounts.by_name(sys.argv[1])
    if not a:
        sys.exit(f"No account called {sys.argv[1]!r}. Accounts: {', '.join(x['name'] for x in accounts.list())}")
    print(accounts.new_session(a["id"], "token: " + (" ".join(sys.argv[2:]) or "script")))
