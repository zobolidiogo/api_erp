import os
import oracledb
from dotenv import load_dotenv

load_dotenv()

pool = oracledb.create_pool(
    user=os.environ["ADB_APP_USER"],
    password=os.environ["ADB_APP_PASS"],
    dsn=os.environ["ADB_DSN"],
    min=1,
    max=4,
    increment=1,
)

def _dict_row_factory(cursor):
    cols = [c[0].lower() for c in cursor.description]
    return lambda *args: dict(zip(cols, args))

def query_all(sql: str, params: dict | tuple = ()):
    with pool.acquire() as conn:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            cur.rowfactory = _dict_row_factory(cur)
            return cur.fetchall()

def execute(sql: str, params: dict | tuple = ()):
    with pool.acquire() as conn:
        with conn.cursor() as cur:
            cur.execute(sql, params)
        conn.commit()