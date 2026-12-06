"""Persistence for pairing sessions, disassembly orders and normal-lamp claims."""
from uuid import uuid4

from psycopg.types.json import Jsonb


SESSION_COLUMNS = (
    "id, run_id, dataset_id, created_by, state, max_lux_delta, plan, result, "
    "request_key, started_at, created_at"
)
ORDER_COLUMNS = (
    "id, pairing_id, run_id, pair_seq, recheck_barcode, normal_barcode, recheck_order, "
    "recheck_reference_lux, normal_reference_lux, lux_delta, created_at"
)
CLAIM_COLUMNS = "id, dataset_id, barcode, owner, pairing_id, order_id, actor_id, request_key, note, created_at"


def lock_dataset_pool(conn, dataset_id) -> None:
    """Serialize read-compute-claim for one batch across warehouse and pairing ops."""
    conn.execute(
        "SELECT pg_advisory_xact_lock(hashtextextended(%s::text, 0))",
        (str(dataset_id),),
    )


def insert_session(conn, *, run_id, dataset_id, created_by, max_lux_delta, plan, request_key=None):
    return conn.execute(
        f"""INSERT INTO pairing_sessions
                (id, run_id, dataset_id, created_by, max_lux_delta, plan, request_key)
            VALUES (%s,%s,%s,%s,%s,%s,%s)
            RETURNING {SESSION_COLUMNS}""",
        (uuid4(), run_id, dataset_id, created_by, max_lux_delta, Jsonb(plan), request_key),
    ).fetchone()


def get_session_by_key(conn, created_by, request_key):
    return conn.execute(
        f"SELECT {SESSION_COLUMNS} FROM pairing_sessions WHERE created_by=%s AND request_key=%s",
        (created_by, request_key),
    ).fetchone()


def get_session(conn, pairing_id, lock=False):
    statement = f"SELECT {SESSION_COLUMNS} FROM pairing_sessions WHERE id=%s"
    if lock:
        statement += " FOR UPDATE"
    return conn.execute(statement, (pairing_id,)).fetchone()


def list_sessions(conn, run_id=None, limit=30, offset=0):
    if run_id is None:
        return conn.execute(
            f"SELECT {SESSION_COLUMNS} FROM pairing_sessions ORDER BY created_at DESC, id DESC LIMIT %s OFFSET %s",
            (limit, offset),
        ).fetchall()
    return conn.execute(
        f"SELECT {SESSION_COLUMNS} FROM pairing_sessions WHERE run_id=%s "
        "ORDER BY created_at DESC, id DESC LIMIT %s OFFSET %s",
        (run_id, limit, offset),
    ).fetchall()


def mark_started(conn, pairing_id, result):
    return conn.execute(
        """UPDATE pairing_sessions SET state='started', result=%s, started_at=now()
           WHERE id=%s AND state='planned' RETURNING id""",
        (Jsonb(result), pairing_id),
    ).fetchone()


def insert_order(conn, *, pairing_id, run_id, pair_seq, pair):
    return conn.execute(
        f"""INSERT INTO disassembly_orders
                (id, pairing_id, run_id, pair_seq, recheck_barcode, normal_barcode,
                 recheck_order, recheck_reference_lux, normal_reference_lux, lux_delta)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
            RETURNING {ORDER_COLUMNS}""",
        (
            uuid4(), pairing_id, run_id, pair_seq,
            pair["recheck_barcode"], pair["normal_barcode"], pair["recheck_order"],
            pair["recheck_reference_lux"], pair["normal_reference_lux"], pair["lux_delta"],
        ),
    ).fetchone()


def list_orders(conn, pairing_id):
    return conn.execute(
        f"SELECT {ORDER_COLUMNS} FROM disassembly_orders WHERE pairing_id=%s ORDER BY pair_seq, id",
        (pairing_id,),
    ).fetchall()


def get_order(conn, order_id):
    return conn.execute(
        f"SELECT {ORDER_COLUMNS} FROM disassembly_orders WHERE id=%s", (order_id,)
    ).fetchone()


def issued_recheck_barcodes(conn, run_id) -> set[str]:
    rows = conn.execute(
        "SELECT DISTINCT recheck_barcode AS barcode FROM disassembly_orders WHERE run_id=%s",
        (run_id,),
    ).fetchall()
    return {row["barcode"] for row in rows}


def insert_claim(
    conn, *, dataset_id, barcode, owner, actor_id=None,
    pairing_id=None, order_id=None, request_key=None, note=None,
):
    """Claim a normal lamp. Returns the claim row, or None if already claimed."""
    return conn.execute(
        f"""INSERT INTO lamp_claims
                (id, dataset_id, barcode, owner, pairing_id, order_id, actor_id, request_key, note)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)
            ON CONFLICT (dataset_id, barcode) DO NOTHING
            RETURNING {CLAIM_COLUMNS}""",
        (uuid4(), dataset_id, barcode, owner, pairing_id, order_id, actor_id, request_key, note),
    ).fetchone()


def get_claim(conn, dataset_id, barcode):
    return conn.execute(
        f"SELECT {CLAIM_COLUMNS} FROM lamp_claims WHERE dataset_id=%s AND barcode=%s",
        (dataset_id, barcode),
    ).fetchone()


def claimed_barcode_map(conn, dataset_id):
    rows = conn.execute(
        f"SELECT {CLAIM_COLUMNS} FROM lamp_claims WHERE dataset_id=%s", (dataset_id,)
    ).fetchall()
    return {row["barcode"]: row for row in rows}


def list_claims(conn, dataset_id=None, limit=100, offset=0):
    if dataset_id is None:
        return conn.execute(
            f"SELECT {CLAIM_COLUMNS} FROM lamp_claims ORDER BY created_at DESC, id DESC LIMIT %s OFFSET %s",
            (limit, offset),
        ).fetchall()
    return conn.execute(
        f"SELECT {CLAIM_COLUMNS} FROM lamp_claims WHERE dataset_id=%s "
        "ORDER BY created_at DESC, id DESC LIMIT %s OFFSET %s",
        (dataset_id, limit, offset),
    ).fetchall()
