from alembic import context
from sqlalchemy import create_engine, text

from consuly.adapters.db.ledger import metadata

engine = create_engine(context.config.attributes["database_url"])
with engine.connect() as connection:
    connection.execute(text("CREATE SCHEMA IF NOT EXISTS consuly"))
    connection.commit()
    context.configure(
        connection=connection, target_metadata=metadata, version_table_schema="consuly"
    )
    with context.begin_transaction():
        context.run_migrations()
engine.dispose()
