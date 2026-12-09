"""Run as migration owner after upgrading. Never print passwords or send plaintext ALTER ROLE."""
from psycopg import sql

from app.db.access import ROLES, derive
from app.db.session import get_engine


def main():
    with get_engine().begin() as connection:
        raw = connection.connection.driver_connection
        with raw.cursor() as cur:
            cur.execute(
                "INSERT INTO ht_guard.secret VALUES (true, %s) "
                "ON CONFLICT (singleton) DO UPDATE SET key=excluded.key",
                (derive("scope"),),
            )
            for role in ROLES:
                verifier = raw.pgconn.encrypt_password(derive(role).encode(), role.encode(), b"scram-sha-256")
                cur.execute(sql.SQL("ALTER ROLE {} LOGIN PASSWORD {}").format(
                    sql.Identifier(role), sql.Literal(verifier.decode()),
                ))
    print("Web database roles provisioned.")


if __name__ == "__main__":
    main()
