"""Paired disassembly workflow: plan, atomic start, readback and lamp claims.

Concurrency model
-----------------
* Every normal-lamp ownership row lives in ``lamp_claims`` with a unique
  ``(dataset_id, barcode)`` constraint, so two claimers can never own one lamp.
* Warehouse claims and pairing starts take the same dataset-level PostgreSQL
  advisory lock, making the read -> optimal re-pair -> claim sequence linear.
  When a concurrent warehouse claim wins a lamp, the start recomputes the
  optimal pairing over the remaining lamps (余灯重新配足).
* Starting a session that is already ``started`` returns the original
  拆检单 without inserting any claim (重试开拆不重复领灯).
"""
from uuid import UUID

from src.database import pool
from src.domain.pairing import MAX_LUX_DELTA, extract_batch_inputs, solve_pairing
from src.enums import Verdict
from src.errors import Problem
from src.models import audit, datasets, pairing as pairing_model, reviews, runs


# ---------------------------------------------------------------------------
# Serialization
# ---------------------------------------------------------------------------

def _iso(value):
    return value.isoformat() if value is not None else None


def order_view(row) -> dict:
    delta = float(row["lux_delta"])
    return {
        "id": str(row["id"]),
        "pairing_id": str(row["pairing_id"]),
        "run_id": str(row["run_id"]),
        "pair_seq": row["pair_seq"],
        # 拆检单回读：两盏条码、复校顺位、照度差
        "recheck_barcode": row["recheck_barcode"],
        "normal_barcode": row["normal_barcode"],
        "recheck_order": row["recheck_order"],
        "recheck_sequence": row["recheck_order"],
        "recheck_reference_lux": float(row["recheck_reference_lux"]),
        "normal_reference_lux": float(row["normal_reference_lux"]),
        "lux_delta": delta,
        "illuminance_delta_lux": delta,
        "delta_lux": delta,
        "created_at": _iso(row["created_at"]),
    }


def claim_view(row) -> dict:
    return {
        "id": str(row["id"]),
        "dataset_id": str(row["dataset_id"]),
        "barcode": row["barcode"],
        "owner": row["owner"],
        "pairing_id": str(row["pairing_id"]) if row["pairing_id"] else None,
        "order_id": str(row["order_id"]) if row["order_id"] else None,
        "actor_id": str(row["actor_id"]) if row["actor_id"] else None,
        "request_key": row["request_key"],
        "note": row["note"],
        "created_at": _iso(row["created_at"]),
    }


def session_view(session, orders=None, *, replay=False) -> dict:
    plan = session["plan"] or {}
    result = session["result"]
    issued = [order_view(row) for row in (orders or [])]
    summary = (result or plan.get("summary") or {})
    return {
        "id": str(session["id"]),
        "run_id": str(session["run_id"]),
        "dataset_id": str(session["dataset_id"]),
        "state": session["state"],
        "max_lux_delta": float(session["max_lux_delta"]),
        "created_by": str(session["created_by"]),
        "request_key": session["request_key"],
        "created_at": _iso(session["created_at"]),
        "started_at": _iso(session["started_at"]),
        "idempotent_replay": replay,
        "pair_count": len(issued) if issued else summary.get("pair_count", 0),
        "plan": plan,
        "result": result,
        "orders": issued,
        "pairs": issued,
        "disassembly_orders": issued,
    }


# ---------------------------------------------------------------------------
# Context loading and planning
# ---------------------------------------------------------------------------

def _approved_run_context(conn, run_id: UUID):
    run = runs.retrieve(conn, run_id)
    if run is None:
        raise Problem(404, "run_missing", "Run was not found.")
    review = reviews.retrieve(conn, run_id)
    if review is None or review["verdict"] != Verdict.APPROVE:
        raise Problem(409, "release_not_approved",
                      "Pairing requires an approved recheck handoff (review verdict: approve).")
    dataset = datasets.retrieve(conn, run["dataset_id"])
    if dataset is None:
        raise Problem(404, "dataset_missing", "The batch dataset for this run was not found.")
    if not run.get("report"):
        raise Problem(409, "run_without_report", "The run has no computed report.")
    return run, dataset


def _plan_for_context(conn, run, dataset, max_lux_delta, exclude_rechecks=None):
    rechecks, normals = extract_batch_inputs(run["report"], dataset["rows"])
    if exclude_rechecks:
        excluded = set(exclude_rechecks)
        rechecks = [lamp for lamp in rechecks if lamp["barcode"] not in excluded]
    if not rechecks:
        raise Problem(422, "no_recheck_lamps",
                      "The approved handoff lists no recheck lamps available for pairing.")
    pairing_model.lock_dataset_pool(conn, dataset["id"])
    claimed = pairing_model.claimed_barcode_map(conn, dataset["id"])
    free_normals = [lamp for lamp in normals if lamp["barcode"] not in claimed]
    plan = solve_pairing(rechecks, free_normals, max_lux_delta or MAX_LUX_DELTA)
    return plan


def preview(data) -> dict:
    """Compute the optimal plan against the lamps currently not claimed."""
    with pool.connection() as conn:
        run, dataset = _approved_run_context(conn, data.run_id)
        plan = _plan_for_context(conn, run, dataset, data.max_lux_delta)
    return {
        "run_id": str(data.run_id),
        "dataset_id": str(dataset["id"]),
        "max_lux_delta": data.max_lux_delta,
        **plan,
    }


def create_session(data, actor_id, request_key=None) -> dict:
    with pool.connection() as conn:
        if request_key:
            existing = pairing_model.get_session_by_key(conn, actor_id, request_key)
            if existing is not None:
                if str(existing["run_id"]) != str(data.run_id) or abs(
                    float(existing["max_lux_delta"]) - float(data.max_lux_delta)
                ) > 1e-9:
                    raise Problem(409, "request_key_conflict",
                                   "Use a different Idempotency-Key for this pairing request.")
                orders = pairing_model.list_orders(conn, existing["id"])
                return session_view(existing, orders, replay=True)
        run, dataset = _approved_run_context(conn, data.run_id)
        # Recheck lamps already on issued 拆检单 are never paired twice.
        dispatched = pairing_model.issued_recheck_barcodes(conn, run["id"])
        plan = _plan_for_context(
            conn, run, dataset, data.max_lux_delta, exclude_rechecks=dispatched
        )
        session = pairing_model.insert_session(
            conn,
            run_id=run["id"],
            dataset_id=dataset["id"],
            created_by=actor_id,
            max_lux_delta=data.max_lux_delta,
            plan=plan,
            request_key=request_key,
        )
        audit.record(conn, actor_id, "pairing.created", session["id"],
                     {"run_id": str(run["id"]), "pairs": plan["summary"]["pair_count"]})
        return session_view(session, [])


def list_sessions(run_id=None, limit=30, offset=0) -> list[dict]:
    with pool.connection() as conn:
        rows = pairing_model.list_sessions(conn, run_id, limit, offset)
        views = []
        for row in rows:
            orders = pairing_model.list_orders(conn, row["id"]) if row["state"] == "started" else []
            views.append(session_view(row, orders))
        return views


def get_session(pairing_id) -> dict:
    with pool.connection() as conn:
        session = pairing_model.get_session(conn, pairing_id)
        if session is None:
            raise Problem(404, "pairing_missing", "Pairing session was not found.")
        orders = pairing_model.list_orders(conn, pairing_id)
        return session_view(session, orders)


# ---------------------------------------------------------------------------
# 开拆：atomic claim + issue 拆检单, idempotent retry
# ---------------------------------------------------------------------------

def start_session(pairing_id, actor_id) -> dict:
    with pool.connection() as conn:
        session = pairing_model.get_session(conn, pairing_id, lock=True)
        if session is None:
            raise Problem(404, "pairing_missing", "Pairing session was not found.")

        # Retry of 开拆: the sheets already exist; never claim lamps again.
        if session["state"] == "started":
            orders = pairing_model.list_orders(conn, pairing_id)
            return session_view(session, orders, replay=True)

        run = runs.retrieve(conn, session["run_id"])
        dataset = datasets.retrieve(conn, session["dataset_id"])
        if run is None or dataset is None or not run.get("report"):
            raise Problem(409, "pairing_context_missing",
                          "The run or batch behind this pairing is no longer available.")

        # Linearize against warehouse claims and other starts for this batch.
        pairing_model.lock_dataset_pool(conn, dataset["id"])

        rechecks, normals = extract_batch_inputs(run["report"], dataset["rows"])
        # Another session may have dispatched some of the same recheck lamps while
        # this session was waiting on the lock; keep every lamp to one inspection.
        dispatched = pairing_model.issued_recheck_barcodes(conn, run["id"])
        if dispatched:
            rechecks = [lamp for lamp in rechecks if lamp["barcode"] not in dispatched]
        claimed = pairing_model.claimed_barcode_map(conn, dataset["id"])
        free_normals = [lamp for lamp in normals if lamp["barcode"] not in claimed]
        # Re-pair the remaining lamps to full capacity (余灯重新配足).
        plan = solve_pairing(rechecks, free_normals, float(session["max_lux_delta"]))

        orders = []
        for seq, pair in enumerate(plan["pairs"], start=1):
            order = pairing_model.insert_order(
                conn,
                pairing_id=session["id"],
                run_id=run["id"],
                pair_seq=seq,
                pair=pair,
            )
            claim = pairing_model.insert_claim(
                conn,
                dataset_id=dataset["id"],
                barcode=pair["normal_barcode"],
                owner="pairing",
                actor_id=actor_id,
                pairing_id=session["id"],
                order_id=order["id"],
            )
            if claim is None:
                # Unique-constraint backstop: a concurrent claim won the lamp.
                # Roll this attempt back; the client may retry 开拆 and re-pair.
                raise Problem(409, "lamp_claim_conflict",
                              f"Normal lamp {pair['normal_barcode']} was claimed concurrently; retry to re-pair.")
            orders.append(order)

        pairing_model.mark_started(conn, session["id"], plan["summary"])
        audit.record(
            conn, actor_id, "pairing.started", session["id"],
            {"pairs": len(orders), "total_lux_delta": plan["summary"]["total_lux_delta"],
             "repaired_after_claims": len(claimed)},
        )
        refreshed = pairing_model.get_session(conn, session["id"])
        return session_view(refreshed, orders, replay=False)


def get_order(order_id) -> dict:
    with pool.connection() as conn:
        order = pairing_model.get_order(conn, order_id)
    if order is None:
        raise Problem(404, "disassembly_order_missing", "拆检单 was not found.")
    return order_view(order)


# ---------------------------------------------------------------------------
# 入库台：normal lamp claims (concurrent with 开拆)
# ---------------------------------------------------------------------------

def claim_normal_lamp(data, actor_id) -> dict:
    with pool.connection() as conn:
        run = None
        if data.run_id is not None:
            run = runs.retrieve(conn, data.run_id)
            if run is None:
                raise Problem(404, "run_missing", "Run was not found.")
            dataset_id = run["dataset_id"]
        elif data.dataset_id is not None:
            dataset_id = data.dataset_id
        else:
            raise Problem(422, "scope_required",
                          "Provide run_id or dataset_id so the claim is scoped to one batch.")

        dataset = datasets.retrieve(conn, dataset_id)
        if dataset is None:
            raise Problem(404, "dataset_missing", "Observation batch was not found.")

        batch_barcodes = {str(row["id"]) for row in dataset["rows"]}
        if data.barcode not in batch_barcodes:
            raise Problem(404, "lamp_not_in_batch",
                          f"Barcode {data.barcode} is not part of batch {dataset_id}.")

        if run is not None and run.get("report"):
            recheck_ids = {
                str(record["id"])
                for record in run["report"]["artifact"]["records"]
                if record.get("review")
            }
            if data.barcode in recheck_ids:
                raise Problem(422, "recheck_lamp_not_normal",
                              f"{data.barcode} is an approved recheck lamp; the warehouse only issues normal lamps.")

        pairing_model.lock_dataset_pool(conn, dataset_id)
        existing = pairing_model.get_claim(conn, dataset_id, data.barcode)
        if existing is not None:
            raise Problem(
                409, "lamp_already_claimed",
                f"Lamp {data.barcode} has already been claimed by {existing['owner']} "
                f"({existing['created_at'].isoformat()}).",
            )
        claim = pairing_model.insert_claim(
            conn,
            dataset_id=dataset_id,
            barcode=data.barcode,
            owner="warehouse",
            actor_id=actor_id,
            note=data.note,
        )
        if claim is None:
            raise Problem(409, "lamp_already_claimed", f"Lamp {data.barcode} was claimed concurrently.")
        audit.record(conn, actor_id, "normal_lamp.claimed", data.barcode,
                     {"dataset_id": str(dataset_id), "owner": "warehouse"})
        return claim_view(claim)


def list_claims(dataset_id=None, limit=100, offset=0) -> list[dict]:
    with pool.connection() as conn:
        rows = pairing_model.list_claims(conn, dataset_id, limit, offset)
        return [claim_view(row) for row in rows]
