"""Usage: python platform/manage.py create-admin NAME | reset-password NAME"""
import getpass, secrets, sys
import auth

def main():
    if len(sys.argv) != 3 or sys.argv[1] not in ("create-admin", "reset-password"):
        sys.exit(__doc__)
    cmd, name = sys.argv[1:]
    password = getpass.getpass("New password (12+ characters): ")
    if len(password) < 12 or password != getpass.getpass("Repeat password: "):
        sys.exit("Passwords must match and have at least 12 characters.")
    if cmd == "create-admin":
        try:
            auth.create_user(name, password, "admin")
        except auth.sqlite3.IntegrityError:
            sys.exit("That username is taken.")
    else:
        salt = secrets.token_bytes(16)
        with auth.db() as c:
            done = c.execute("update users set salt=?,hash=? where name=?", (salt, auth._hash(password, salt), name)).rowcount
            c.execute("delete from sessions where name=?", (name,))
        if not done:
            sys.exit("No such user.")
    print("Done.")

if __name__ == "__main__":
    main()
