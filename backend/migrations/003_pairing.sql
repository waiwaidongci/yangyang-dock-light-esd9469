-- 配对拆检：获批复校灯与同批正常灯的配对、正常灯领取台账与拆检单。
-- 正常灯领取以 (dataset_id, barcode) 唯一约束保证“并发时谁先领走算谁的”；
-- 配对开拆与入库台领取在服务层另以数据集级咨询锁串行化读-配-领过程。

CREATE TABLE pairing_sessions (
    id uuid PRIMARY KEY,
    run_id uuid NOT NULL REFERENCES runs(id),
    dataset_id uuid NOT NULL REFERENCES datasets(id),
    created_by uuid NOT NULL REFERENCES users(id),
    state text NOT NULL DEFAULT 'planned' CHECK (state IN ('planned', 'started')),
    max_lux_delta double precision NOT NULL DEFAULT 5.0 CHECK (max_lux_delta > 0),
    plan jsonb NOT NULL CHECK (jsonb_typeof(plan) = 'object'),
    result jsonb CHECK (result IS NULL OR jsonb_typeof(result) = 'object'),
    request_key text,
    started_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (created_by, request_key)
);

CREATE TABLE disassembly_orders (
    id uuid PRIMARY KEY,
    pairing_id uuid NOT NULL REFERENCES pairing_sessions(id) ON DELETE CASCADE,
    run_id uuid NOT NULL REFERENCES runs(id),
    pair_seq integer NOT NULL CHECK (pair_seq >= 1),
    recheck_barcode text NOT NULL CHECK (char_length(recheck_barcode) BETWEEN 1 AND 48),
    normal_barcode text NOT NULL CHECK (char_length(normal_barcode) BETWEEN 1 AND 48),
    recheck_order integer NOT NULL CHECK (recheck_order >= 1),
    recheck_reference_lux double precision NOT NULL,
    normal_reference_lux double precision NOT NULL,
    lux_delta double precision NOT NULL CHECK (lux_delta >= 0),
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (pairing_id, pair_seq),
    UNIQUE (pairing_id, normal_barcode),
    -- 每盏复校灯在同一获批批次中只能拆检一次（跨配对会话的全局回退约束）。
    UNIQUE (run_id, recheck_barcode)
);

CREATE TABLE lamp_claims (
    id uuid PRIMARY KEY,
    dataset_id uuid NOT NULL REFERENCES datasets(id),
    barcode text NOT NULL CHECK (char_length(barcode) BETWEEN 1 AND 48),
    owner text NOT NULL CHECK (owner IN ('warehouse', 'pairing')),
    pairing_id uuid REFERENCES pairing_sessions(id),
    order_id uuid REFERENCES disassembly_orders(id),
    actor_id uuid REFERENCES users(id),
    request_key text,
    note text,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (dataset_id, barcode)
);

CREATE INDEX pairing_sessions_run ON pairing_sessions (run_id, created_at DESC, id DESC);
CREATE INDEX pairing_sessions_dataset ON pairing_sessions (dataset_id, created_at DESC, id DESC);
CREATE INDEX disassembly_orders_pairing ON disassembly_orders (pairing_id, pair_seq);
CREATE INDEX disassembly_orders_run ON disassembly_orders (run_id, created_at DESC, id DESC);
CREATE INDEX lamp_claims_dataset ON lamp_claims (dataset_id, created_at DESC, id DESC);
CREATE INDEX lamp_claims_pairing ON lamp_claims (pairing_id);
