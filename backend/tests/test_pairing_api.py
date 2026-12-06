"""End-to-end and concurrency tests for the pairing disassembly workflow."""
import threading

import pytest

from src.database import pool
from src.domain.pairing import extract_batch_inputs, solve_pairing
from src.errors import Problem
from src.models import datasets as dataset_model
from src.models import runs as run_model
from src.schemas.pairing import NormalLampClaimInput, PairingCreate
from src.services import pairing as pairing_service


pytestmark = pytest.mark.usefixtures("app_client")


def _auth(headers):
    return headers


def test_pairing_happy_path_readback_and_idempotent_retry(app_client, auth_headers, approved_run):
    run_id = approved_run["run_id"]
    headers = auth_headers

    # Unauthenticated calls are rejected.
    assert app_client.get("/api/lamp-pairings").status_code == 401

    # Preview is optimal and ordered by 复校顺位.
    preview = app_client.post(
        "/api/lamp-pairings/preview", json={"run_id": str(run_id)}, headers=headers
    )
    assert preview.status_code == 200, preview.text
    preview_data = preview.json()
    preview_pairs = preview_data["pairs"]
    assert preview_pairs, "demo approved run should yield recheck lamps"
    assert [p["recheck_order"] for p in preview_pairs] == sorted(
        p["recheck_order"] for p in preview_pairs
    )
    for pair in preview_pairs:
        assert pair["lux_delta"] <= 5.0 + 1e-9
        assert set(
            {
                "recheck_barcode",
                "normal_barcode",
                "recheck_order",
                "lux_delta",
            }
        ).issubset(pair.keys())

    # Create a persisted session (planned, no claims yet).
    created = app_client.post(
        "/api/lamp-pairings", json={"run_id": str(run_id)}, headers=headers
    )
    assert created.status_code == 201, created.text
    session = created.json()
    session_id = session["id"]
    assert session["state"] == "planned"
    assert session["pair_count"] == len(preview_pairs)
    assert session["plan"]["summary"]["pair_count"] == len(preview_pairs)

    detail = app_client.get(f"/api/lamp-pairings/{session_id}", headers=headers)
    assert detail.status_code == 200
    assert detail.json()["id"] == session_id

    # 开拆 issues one 拆检单 per pair and claims the normal lamps.
    started = app_client.post(f"/api/lamp-pairings/{session_id}/start", headers=headers)
    assert started.status_code == 200, started.text
    issued = started.json()
    assert issued["state"] == "started"
    assert issued["idempotent_replay"] is False
    orders = issued["orders"]
    assert len(orders) == len(preview_pairs)

    # Read back each 拆检单 by its id: two barcodes, 复校顺位, 照度差.
    order_ids = []
    for order in orders:
        readback = app_client.get(f"/api/disassembly-orders/{order['id']}", headers=headers)
        assert readback.status_code == 200, readback.text
        ticket = readback.json()
        assert ticket["recheck_barcode"] == order["recheck_barcode"]
        assert ticket["normal_barcode"] == order["normal_barcode"]
        assert ticket["recheck_order"] == order["recheck_order"]
        assert ticket["lux_delta"] == order["lux_delta"]
        assert ticket["recheck_sequence"] == order["recheck_order"]
        order_ids.append(order["id"])

    # Retry 开拆: same tickets, no new claims.
    retry = app_client.post(f"/api/lamp-pairings/{session_id}/start", headers=headers)
    assert retry.status_code == 200
    retry_data = retry.json()
    assert retry_data["idempotent_replay"] is True
    assert [o["id"] for o in retry_data["orders"]] == order_ids

    claims = app_client.get(
        f"/api/normal-lamp-claims?dataset_id={approved_run['dataset_id']}&limit=200",
        headers=headers,
    ).json()
    pairing_claims = [c for c in claims if c["owner"] == "pairing"]
    assert len(pairing_claims) == len(orders)
    assert {c["order_id"] for c in pairing_claims} == set(order_ids)
    assert len({c["barcode"] for c in pairing_claims}) == len(orders)

    # List endpoints expose the session.
    listing = app_client.get(f"/api/runs/{run_id}/lamp-pairings", headers=headers)
    assert listing.status_code == 200
    assert any(item["id"] == session_id for item in listing.json())
    assert app_client.get("/api/pairings", headers=headers).status_code == 200


def test_warehouse_claim_conflicts_and_recheck_lamp_rejected(app_client, auth_headers, approved_run):
    headers = auth_headers
    run_id = approved_run["run_id"]
    dataset_id = approved_run["dataset_id"]

    # Pick a normal lamp that no issued pairing uses yet.
    with pool.connection() as conn:
        dataset_rows = conn.execute(
            "SELECT rows FROM datasets WHERE id=%s", (dataset_id,)
        ).fetchone()["rows"]
        used = {
            row["barcode"]
            for row in conn.execute(
                "SELECT normal_barcode AS barcode FROM disassembly_orders "
                "WHERE run_id=%s",
                (run_id,),
            ).fetchall()
        }
        recheck_ids = {
            r["id"]
            for r in conn.execute(
                "SELECT report->'artifact'->'records' AS records FROM runs WHERE id=%s",
                (run_id,),
            ).fetchone()["records"]
            if r.get("review")
        }
    free_normal = next(
        row["id"] for row in dataset_rows
        if row["id"] not in used and row["id"] not in recheck_ids
    )
    recheck_barcode = next(iter(recheck_ids))

    # Warehouse claims a normal lamp as usual.
    response = app_client.post(
        "/api/normal-lamp-claims",
        json={"run_id": str(run_id), "barcode": free_normal, "note": "入库台例行领用"},
        headers=headers,
    )
    assert response.status_code == 201, response.text
    claim = response.json()
    assert claim["owner"] == "warehouse"
    assert claim["barcode"] == free_normal

    # First-come-first-served: the same lamp cannot be claimed again.
    duplicate = app_client.post(
        "/api/normal-lamp-claims",
        json={"dataset_id": str(dataset_id), "barcode": free_normal},
        headers=headers,
    )
    assert duplicate.status_code == 409
    assert duplicate.json()["code"] == "lamp_already_claimed"

    # Recheck lamps are not normal lamps and cannot be issued through the warehouse.
    bad_recheck = app_client.post(
        "/api/normal-lamp-claims",
        json={"run_id": str(run_id), "barcode": recheck_barcode},
        headers=headers,
    )
    assert bad_recheck.status_code == 422
    assert bad_recheck.json()["code"] == "recheck_lamp_not_normal"

    # Unknown barcode outside the batch is a 404.
    missing = app_client.post(
        "/api/normal-lamp-claims",
        json={"dataset_id": str(dataset_id), "barcode": "not-a-lamp"},
        headers=headers,
    )
    assert missing.status_code == 404
    assert missing.json()["code"] == "lamp_not_in_batch"

    # Scope is required.
    no_scope = app_client.post(
        "/api/normal-lamp-claims", json={"barcode": free_normal}, headers=headers
    )
    assert no_scope.status_code == 422
    assert no_scope.json()["code"] == "scope_required"


def test_start_repairs_pairing_when_warehouse_took_a_planned_lamp(approved_run):
    run_id = approved_run["run_id"]
    actor = approved_run["analyst_id"]

    session = pairing_service.create_session(
        PairingCreate(run_id=run_id), actor, None
    )
    planned_normal = session["plan"]["pairs"][0]["normal_barcode"]
    planned_recheck = session["plan"]["pairs"][0]["recheck_barcode"]

    # Warehouse wins the planned normal before 开拆.
    warehouse = pairing_service.claim_normal_lamp(
        NormalLampClaimInput(run_id=run_id, barcode=planned_normal),
        approved_run["reviewer_id"],
    )
    assert warehouse["owner"] == "warehouse"

    # Snapshot the claim set as it exists immediately before 开拆.
    with pool.connection() as conn:
        pre_claims = pairing_service.pairing_model.claimed_barcode_map(
            conn, approved_run["dataset_id"]
        )

    started = pairing_service.start_session(session["id"], actor)
    assert started["state"] == "started"
    order_normals = {o["normal_barcode"] for o in started["orders"]}
    assert planned_normal not in order_normals

    # The issued pairing must be the optimum over the lamps still free at 开拆.
    with pool.connection() as conn:
        run = run_model.retrieve(conn, run_id)
        dataset = dataset_model.retrieve(conn, run["dataset_id"])

    rechecks, normals = extract_batch_inputs(run["report"], dataset["rows"])
    free = [n for n in normals if n["barcode"] not in pre_claims]
    expected = solve_pairing(rechecks, free, 5.0)
    assert [o["normal_barcode"] for o in started["orders"]] == [
        p["normal_barcode"] for p in expected["pairs"]
    ]
    assert [o["recheck_barcode"] for o in started["orders"]] == [
        p["recheck_barcode"] for p in expected["pairs"]
    ]

    # The recheck whose lamp was taken may have been re-paired to another normal.
    issued_for_first = next(
        (o for o in started["orders"] if o["recheck_barcode"] == planned_recheck), None
    )
    assert issued_for_first is None or issued_for_first["normal_barcode"] != planned_normal


def test_concurrent_warehouse_claim_and_start_never_double_owns(make_approved_run):
    rounds = 8
    for round_index in range(rounds):
        setup = make_approved_run()
        run_id = setup["run_id"]
        dataset_id = setup["dataset_id"]
        actor = setup["analyst_id"]
        warehouse_actor = setup["reviewer_id"]

        session = pairing_service.create_session(
            PairingCreate(run_id=run_id), actor, f"race-key-{round_index}"
        )
        assert session["plan"]["pairs"], "a fresh demo batch always yields pairs"
        contested = session["plan"]["pairs"][0]["normal_barcode"]

        outcomes = []
        outcomes_lock = threading.Lock()
        barrier = threading.Barrier(2)

        def warehouse_claim():
            barrier.wait(timeout=10)
            try:
                claim = pairing_service.claim_normal_lamp(
                    NormalLampClaimInput(run_id=run_id, barcode=contested), warehouse_actor
                )
                with outcomes_lock:
                    outcomes.append(("warehouse", "ok", claim["barcode"]))
            except Exception as error:  # noqa: BLE001 - expected loser conflict
                with outcomes_lock:
                    outcomes.append(("warehouse", getattr(error, "code", type(error).__name__), contested))

        def start():
            barrier.wait(timeout=10)
            try:
                result = pairing_service.start_session(session["id"], actor)
                with outcomes_lock:
                    outcomes.append(("start", "ok", len(result["orders"])))
            except Exception as error:  # noqa: BLE001
                with outcomes_lock:
                    outcomes.append(("start", getattr(error, "code", type(error).__name__), str(error)[:120]))

        threads = [threading.Thread(target=warehouse_claim), threading.Thread(target=start)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)
        assert not any(thread.is_alive() for thread in threads), "concurrent workers hung"

        start_outcome = [o for o in outcomes if o[0] == "start"][-1]
        assert start_outcome[1] == "ok", f"start failed: {start_outcome}"
        warehouse_outcome = [o for o in outcomes if o[0] == "warehouse"][-1]
        assert warehouse_outcome[1] in ("ok", "lamp_already_claimed")

        detail = pairing_service.get_session(session["id"])
        assert detail["state"] == "started"
        order_barcodes = [o["normal_barcode"] for o in detail["orders"]]
        assert len(order_barcodes) == len(set(order_barcodes))
        assert [o["recheck_order"] for o in detail["orders"]] == sorted(
            o["recheck_order"] for o in detail["orders"]
        )
        for order in detail["orders"]:
            assert order["lux_delta"] <= 5.0 + 1e-9

        # Ledger invariants for this batch: one claim row per barcode and every
        # issued order normal is owned by a pairing claim pointing at its ticket.
        with pool.connection() as conn:
            claims = conn.execute(
                "SELECT barcode, owner, order_id FROM lamp_claims WHERE dataset_id=%s",
                (dataset_id,),
            ).fetchall()
            order_rows = conn.execute(
                "SELECT id, normal_barcode FROM disassembly_orders WHERE run_id=%s",
                (run_id,),
            ).fetchall()
        assert len({row["barcode"] for row in claims}) == len(claims)
        claim_by_barcode = {row["barcode"]: row for row in claims}
        for order in order_rows:
            claim = claim_by_barcode[order["normal_barcode"]]
            assert claim["owner"] == "pairing"
            assert claim["order_id"] == order["id"]

        # Retry 开拆 returns the same tickets and adds no claims.
        before = len(pairing_service.list_claims(dataset_id, limit=500))
        replay = pairing_service.start_session(session["id"], actor)
        after = len(pairing_service.list_claims(dataset_id, limit=500))
        assert before == after
        assert replay["idempotent_replay"] is True
        assert [o["id"] for o in replay["orders"]] == [o["id"] for o in detail["orders"]]


def test_create_pairing_requires_approved_review(app_client, auth_headers, approved_run):
    headers = auth_headers
    # A second run on the same batch that succeeds but is never reviewed.
    from src.schemas.runs import RunInput
    from src.services import compute, runs as run_service

    run = run_service.submit(RunInput(dataset_id=approved_run["dataset_id"]),
                             approved_run["analyst_id"], None)
    assert compute.process_one() is True
    response = app_client.post(
        "/api/lamp-pairings", json={"run_id": str(run["id"])}, headers=headers
    )
    assert response.status_code == 409
    assert response.json()["code"] == "release_not_approved"

    # Unknown run -> 404.
    missing = app_client.post(
        "/api/lamp-pairings",
        json={"run_id": "00000000-0000-0000-0000-000000000000"},
        headers=headers,
    )
    assert missing.status_code == 404
    assert missing.json()["code"] == "run_missing"


def test_recheck_lamp_is_dispatched_only_once_per_run(app_client, auth_headers, approved_run):
    headers = auth_headers
    run_id = approved_run["run_id"]

    first = pairing_service.create_session(PairingCreate(run_id=run_id),
                                            approved_run["analyst_id"], None)
    started = pairing_service.start_session(first["id"], approved_run["analyst_id"])
    assert len(started["orders"]) == 6

    # A second session for the same approved run cannot re-pair the same
    # recheck lamps (每盏只用一次, including across sessions).
    with pytest.raises(Problem) as excinfo:
        pairing_service.create_session(PairingCreate(run_id=run_id),
                                       approved_run["analyst_id"], None)
    assert excinfo.value.status == 422
    assert excinfo.value.code == "no_recheck_lamps"

    response = app_client.post("/api/lamp-pairings", json={"run_id": str(run_id)}, headers=headers)
    assert response.status_code == 422
    assert response.json()["code"] == "no_recheck_lamps"

    # The unique backstop exists at the database level for (run_id, recheck_barcode).
    with pool.connection() as conn:
        indexes = conn.execute(
            "SELECT indexdef FROM pg_indexes WHERE tablename='disassembly_orders'"
        ).fetchall()
    definitions = " ".join(row["indexdef"] for row in indexes)
    assert "UNIQUE" in definitions
    assert "(run_id, recheck_barcode)" in definitions


def test_idempotent_create_with_key_returns_same_session(app_client, auth_headers, approved_run):
    headers = {**auth_headers, "Idempotency-Key": "pairing-create-key-001"}
    payload = {"run_id": str(approved_run["run_id"])}
    first = app_client.post("/api/lamp-pairings", json=payload, headers=headers)
    assert first.status_code == 201
    second = app_client.post("/api/lamp-pairings", json=payload, headers=headers)
    assert second.status_code == 201
    assert second.json()["id"] == first.json()["id"]
