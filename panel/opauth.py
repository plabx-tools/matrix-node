"""The panel's own operator sign-in: one name and password, kept as a scrypt hash in a file, not a Matrix account.

File format, one line:  <name>:scrypt$<n>$<r>$<p>$<salt, base64>$<hash, base64>
Make one with:  python3 -m panel.opauth NAME > panel_operator   (asks for the password; prints only the hash line)
matrix-server's mx.py writes the same format. The panel rewrites it when the operator changes the password, so the
file should sit in a folder the panel's user can write (it's replaced whole, never edited in place).
"""
import base64
import getpass
import hashlib
import hmac
import os
import re
import sys

NAME = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
N, R, P = 2 ** 15, 8, 1  # about 32 MB and a tenth of a second per check
MIN_LEN, MAX_LEN = 16, 1024   # a password the operator chooses (mx.py's random ones are 40 characters)


def hash_password(password: str, n: int = N, r: int = R, p: int = P) -> str:
    salt = os.urandom(16)
    dk = hashlib.scrypt(password.encode(), salt=salt, n=n, r=r, p=p, maxmem=2 * 128 * n * r + 2 ** 20, dklen=32)
    b64 = lambda b: base64.b64encode(b).decode()
    return f"scrypt${n}${r}${p}${b64(salt)}${b64(dk)}"


def check_password(password: str, stored: str) -> bool:
    try:
        kind, n, r, p, salt, want = stored.split("$")
        n, r, p = int(n), int(r), int(p)
        if kind != "scrypt" or not (2 ** 10 <= n <= 2 ** 20 and 1 <= r <= 32 and p == 1):
            return False
        want = base64.b64decode(want)
        dk = hashlib.scrypt(password.encode(), salt=base64.b64decode(salt), n=n, r=r, p=p,
                            maxmem=2 * 128 * n * r + 2 ** 20, dklen=len(want))
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(dk, want)


def read_file(path: str) -> tuple[str, str] | None:
    """(name, hash) from the operator file, or None if it's missing or malformed. Read at each sign-in, so a new
    password works without restarting the panel."""
    try:
        with open(path) as f:
            line = f.read().strip()
    except OSError:
        return None
    name, _, stored = line.partition(":")
    return (name, stored) if NAME.match(name) and stored.startswith("scrypt$") else None


def password_problem(password: str) -> str | None:
    """Why a chosen password won't do, or None."""
    if len(password) < MIN_LEN:
        return f"Use at least {MIN_LEN} characters."
    if len(password) > MAX_LEN:
        return f"Use at most {MAX_LEN} characters."
    if password != password.strip():
        return "Don't start or end the password with a space."
    if len(set(password)) < 6:
        return "That password repeats too few characters."
    return None


def write_file(path: str, name: str, password: str, n: int = N) -> None:
    """Replaces the operator file with a new password for name: written beside it, then swapped in, so a sign-in
    never reads half a file and the old password stops working at once."""
    if not NAME.match(name):
        raise ValueError("bad operator name")
    line = f"{name}:{hash_password(password, n=n)}\n"
    tmp = f"{path}.new"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w") as f:
            f.write(line)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


# A real hash to check against when the name is wrong, so a wrong name takes as long as a wrong password.
_DUMMY = None


def verify(path: str, name: str, password: str) -> bool:
    global _DUMMY
    entry = read_file(path)
    if _DUMMY is None:
        _DUMMY = hash_password("not the password")
    if not entry:
        check_password(password, _DUMMY)
        return False
    ok_name = hmac.compare_digest(name.encode(), entry[0].encode())
    ok_pass = check_password(password, entry[1] if ok_name else _DUMMY)
    return ok_name and ok_pass


def main():
    if len(sys.argv) != 2 or not NAME.match(sys.argv[1]):
        sys.exit("usage: python3 -m panel.opauth NAME > panel_operator   (NAME: letters, digits, . _ -)")
    pw = getpass.getpass("New operator password: ")
    if password_problem(pw):
        sys.exit(password_problem(pw))
    if getpass.getpass("Again: ") != pw:
        sys.exit("The two passwords differ.")
    print(f"{sys.argv[1]}:{hash_password(pw)}")


if __name__ == "__main__":
    main()
