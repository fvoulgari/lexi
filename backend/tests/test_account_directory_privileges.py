from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from uuid import uuid4

from alembic.migration import MigrationContext
from alembic.operations import Operations
from conftest import TEST_CSRF, signin
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ProgrammingError

from app.main import create_app
from app.schema_ready import check_schema

NOTEBOOK_TABLES = ("notebook_card_exclusions", "notebook_collection_exclusions")
MEMBERSHIP_TABLES = (*NOTEBOOK_TABLES, "saved_collections")


def assert_membership_privileges(db, role, tables=NOTEBOOK_TABLES):
    for table in tables:
        for privilege in ("SELECT", "INSERT", "DELETE", "UPDATE", "TRUNCATE"):
            granted = db.execute(
                text("SELECT has_table_privilege(:role, :relation, :privilege)"),
                {"role": role, "relation": f"public.{table}", "privilege": privilege},
            ).scalar_one()
            assert granted == (privilege in {"SELECT", "INSERT", "DELETE"})


def test_notebook_migration_grants_existing_runtime_role_and_rolls_back(
    client, test_database
):
    path = (
        Path(__file__).parents[1] / "alembic/versions/d9e2f614ab30_personal_notebook.py"
    )
    spec = spec_from_file_location("personal_notebook_migration", path)
    migration = module_from_spec(spec)
    spec.loader.exec_module(migration)
    engine = create_engine(test_database)
    owner = "notebook_owner_" + uuid4().hex
    try:
        with engine.connect() as db:
            tx = db.begin()
            try:
                with Operations.context(MigrationContext.configure(db)):
                    migration.downgrade()
                    db.exec_driver_sql(
                        "DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles "
                        "WHERE rolname = 'lexi_app') THEN "
                        "CREATE ROLE lexi_app NOLOGIN; "
                        "END IF; END $$"
                    )
                    db.exec_driver_sql("GRANT USAGE ON SCHEMA public TO lexi_app")
                    db.exec_driver_sql(f"CREATE ROLE {owner} NOLOGIN")
                    db.exec_driver_sql(
                        f"GRANT USAGE, CREATE ON SCHEMA public TO {owner}"
                    )
                    db.exec_driver_sql(
                        "GRANT REFERENCES ON public.accounts, public.collections, "
                        f"public.vocabulary_entries TO {owner}"
                    )
                    account_id, collection_id, entry_id = db.execute(
                        text(
                            "SELECT c.owner_account_id, c.id, ce.entry_id "
                            "FROM collections c JOIN collection_entries ce "
                            "ON ce.collection_id = c.id LIMIT 1"
                        )
                    ).one()
                    db.exec_driver_sql(f"SET LOCAL ROLE {owner}")
                    assert db.scalar(text("SHOW is_superuser")) == "off"
                    migration.upgrade()
                    assert_membership_privileges(db, "lexi_app")
                    db.exec_driver_sql("RESET ROLE")
                    db.exec_driver_sql("SET LOCAL ROLE lexi_app")
                    for table, column, value in (
                        (NOTEBOOK_TABLES[0], "entry_id", entry_id),
                        (NOTEBOOK_TABLES[1], "collection_id", collection_id),
                    ):
                        db.execute(
                            text(
                                f"INSERT INTO public.{table} (account_id, {column}) "
                                "VALUES (:account, :value)"
                            ),
                            {"account": account_id, "value": value},
                        )
                        assert (
                            db.scalar(text(f"SELECT count(*) FROM public.{table}")) == 1
                        )
                    db.exec_driver_sql(f"SET LOCAL ROLE {owner}")
                    migration.downgrade()
                    db.exec_driver_sql("RESET ROLE")
                    for table in NOTEBOOK_TABLES:
                        assert (
                            db.scalar(
                                text("SELECT to_regclass(:name)"),
                                {"name": f"public.{table}"},
                            )
                            is None
                        )
                    assert (
                        db.scalar(
                            text("SELECT id FROM vocabulary_entries WHERE id = :id"),
                            {"id": entry_id},
                        )
                        == entry_id
                    )
                    assert (
                        db.scalar(
                            text("SELECT id FROM collections WHERE id = :id"),
                            {"id": collection_id},
                        )
                        == collection_id
                    )
            finally:
                tx.rollback()
    finally:
        engine.dispose()


def test_directory_grants_distinct_runtime_and_operator_roles(test_database):
    suffix = uuid4().hex
    app, operator = "app_" + suffix, "operator_" + suffix
    script = (Path(__file__).parents[2] / "scripts/account-directory.sql").read_text()
    script = script.replace("lexi_app", app).replace("lexi_operator", operator)
    # The test rolls back all DDL and role creation; production runs the full script.
    script = script.replace("BEGIN;", "", 1).rsplit("COMMIT;", 1)[0]
    engine = create_engine(test_database)
    with engine.connect() as db:
        tx = db.begin()
        try:
            db.exec_driver_sql(f'CREATE ROLE "{app}" NOLOGIN')
            db.exec_driver_sql(f'CREATE ROLE "{operator}" NOLOGIN')
            db.exec_driver_sql(script)
            assert_membership_privileges(db, app, MEMBERSHIP_TABLES)
            assert not db.execute(
                text(
                    "SELECT has_table_privilege("
                    ":role, 'public.account_directory', 'SELECT')"
                ),
                {"role": app},
            ).scalar_one()
            assert db.execute(
                text(
                    "SELECT has_table_privilege("
                    ":role, 'public.account_directory', 'SELECT')"
                ),
                {"role": operator},
            ).scalar_one()
            db.exec_driver_sql(f'SET LOCAL ROLE "{operator}"')
            assert (
                db.execute(
                    text("SELECT count(*) FROM public.account_directory")
                ).scalar_one()
                >= 0
            )
            db.exec_driver_sql("RESET ROLE")
        finally:
            tx.rollback()
    engine.dispose()


def test_application_runs_with_restricted_login(client, test_database, monkeypatch):
    """Exercise actual requests on a separate login after owner-run migrations."""
    suffix = uuid4().hex
    app, operator = "app_" + suffix, "operator_" + suffix
    password = uuid4().hex
    script = (Path(__file__).parents[2] / "scripts/account-directory.sql").read_text()
    script = script.replace("lexi_app", app).replace("lexi_operator", operator)
    engine = create_engine(test_database)
    roles_created = False
    directory_created = False
    try:
        with engine.begin() as db:
            assert (
                db.execute(
                    text("SELECT to_regclass('public.account_directory')")
                ).scalar_one()
                is None
            )
            db.exec_driver_sql(f"CREATE ROLE {app} LOGIN PASSWORD '{password}'")
            db.exec_driver_sql(f"CREATE ROLE {operator} NOLOGIN")
        roles_created = True
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as db:
            db.exec_driver_sql(script)
        directory_created = True
        restricted = make_url(test_database).set(username=app, password=password)
        restricted_url = restricted.render_as_string(hide_password=False)
        check_schema(restricted_url)
        app_engine = create_engine(restricted_url)
        try:
            with app_engine.connect() as db:
                assert db.execute(text("SELECT current_user")).scalar_one() == app
                assert_membership_privileges(db, app, MEMBERSHIP_TABLES)
                try:
                    db.execute(
                        text("CREATE TABLE public.role_must_not_create (id int)")
                    )
                    raise AssertionError("runtime role can create schema objects")
                except ProgrammingError:
                    db.rollback()
                try:
                    db.execute(text("SELECT * FROM public.account_directory"))
                    raise AssertionError("runtime role can read operator view")
                except ProgrammingError:
                    db.rollback()
        finally:
            app_engine.dispose()
        monkeypatch.setenv("DATABASE_URL", restricted_url)
        application = create_app()
        application.state.auth_gate.ready = True
        with TestClient(application) as runtime:
            signin(runtime)
            headers = {"X-CSRF-Token": TEST_CSRF}
            response = runtime.post(
                "/api/collections",
                headers=headers,
                json={
                    "name": "Restricted role",
                    "source_language": "el",
                    "target_language": "it",
                },
            )
            assert response.status_code == 201, response.text
            collection_id = response.json()["id"]
            response = runtime.post(
                f"/api/collections/{collection_id}/cards",
                headers=headers,
                json={"source_text": "γεια", "target_text": "ciao"},
            )
            assert response.status_code == 201, response.text
            assert (
                runtime.get(f"/api/collections/{collection_id}/entries").status_code
                == 200
            )
            csv = "italian,greek,word_type\nsalve,γεια σου,expression\n".encode()
            for action in ("preview", "confirm"):
                imported = runtime.post(
                    f"/api/imports/{action}?collection_id={collection_id}",
                    headers={**headers, "Content-Type": "text/csv"},
                    content=csv,
                )
                assert imported.status_code == 200, imported.text
            assert imported.json()["counts"]["imported"] == 1
            exclusion_path = f"/api/collections/{collection_id}/notebook-exclusion"
            assert runtime.put(exclusion_path, headers=headers).status_code == 204
            removed = runtime.get("/api/vocabulary?notebook_removed=true").json()
            assert {item["id"] for item in removed["items"]} >= {response.json()["id"]}
            assert runtime.delete(exclusion_path, headers=headers).status_code == 204
            restored = runtime.get("/api/vocabulary?notebook_removed=true").json()
            assert response.json()["id"] not in {
                item["id"] for item in restored["items"]
            }
        # Roll back only the connection credential; data written by the
        # restricted process must remain visible and keep the same identifiers.
        monkeypatch.setenv("DATABASE_URL", test_database)
        rollback = create_app()
        rollback.state.auth_gate.ready = True
        with TestClient(rollback) as restored_runtime:
            signin(restored_runtime)
            cards = restored_runtime.get(f"/api/collections/{collection_id}/entries")
            assert cards.status_code == 200
            assert cards.json()[0]["id"] == response.json()["id"]
            assert len(cards.json()) == 2
    finally:
        with engine.begin() as db:
            if directory_created:
                db.exec_driver_sql("DROP VIEW public.account_directory")
            if roles_created:
                db.exec_driver_sql(f"DROP OWNED BY {app}")
                db.exec_driver_sql(f"DROP OWNED BY {operator}")
                db.exec_driver_sql(f"DROP ROLE {app}")
                db.exec_driver_sql(f"DROP ROLE {operator}")
        engine.dispose()
