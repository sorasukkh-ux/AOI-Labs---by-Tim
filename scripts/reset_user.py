"""Update 142: unlock a user (e.g. admin after 5 wrong passwords) and optionally set a new password - on the server.

    python3 -m scripts.reset_user admin              unlock, keep the password
    python3 -m scripts.reset_user admin --password   unlock and type a new password (at least 8 characters, not shown)

Run it in the AOI folder on the server (it needs access to the database, not a browser).
"""
import argparse
import getpass
import sys

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

MIN_PASSWORD = 8


def reset(db, user_id, password=None):
    """Unlocks (status A, fail counter 0) and sets the password when given. Returns the user or None."""
    from datetime import datetime, timezone
    from werkzeug.security import generate_password_hash
    values = {"USER_STATUS": "A", "LOGIN_FAIL_COUNT": 0, "LAST_UPDATE": datetime.now(timezone.utc), "OPE_USER": "reset_user"}
    if password:
        values["PASSWORD_HASH"] = generate_password_hash(password)
    found = db["AOIMS_USER"].find_one_and_update({"USER_ID": user_id}, {"$set": values})
    return found


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("user_id")
    parser.add_argument("--password", action="store_true", help="also set a new password")
    args = parser.parse_args()
    password = None
    if args.password:
        password = getpass.getpass("New password for %s: " % args.user_id)
        if len(password) < MIN_PASSWORD:
            print("The password must have at least %d characters. Nothing changed." % MIN_PASSWORD)
            return 1
        if getpass.getpass("Type it again: ") != password:
            print("The two passwords are different. Nothing changed.")
            return 1
    from app.config import Config
    from pymongo import MongoClient
    try:
        client = MongoClient(Config.MONGO_URI, serverSelectionTimeoutMS=5000)
        client.admin.command("ping")
    except Exception as error:
        print("MongoDB is not reachable: %s" % str(error).splitlines()[0][:200])
        return 1
    if not reset(client[Config.MONGO_DB], args.user_id, password):
        print("No user %s. Nothing changed." % args.user_id)
        return 1
    print("%s is unlocked%s. Sign in again." % (args.user_id, " and has the new password" if password else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
