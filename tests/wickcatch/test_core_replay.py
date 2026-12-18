import json
import sqlite3

import pytest
from hypothesis import given
from hypothesis import strategies as st

from freqtrade.wickcatch.core.engine import EngineConfig, TierStats, make_state
from freqtrade.wickcatch.core.prob_model import BetaPosterior, BudgetConfig
from freqtrade.wickcatch.core.replay import (
    LEDGER_SCHEMA,
    SCHEMA_VERSION,
    LogRecord,
    decode_config,
    decode_state,
    encode_config,
    encode_state,
    main,
    replay,
)
from freqtrade.wickcatch.core.simulation import SCENARIOS, BaselineConfig, MarketConfig, record_path


SMALL = MarketConfig(n_coins=5, warmup_windows=250, eval_windows=150, p_event=(0.2, 0.4))


@pytest.fixture(scope="module")
def recording():
    return record_path(SCENARIOS[0], SMALL, BaselineConfig(), EngineConfig(), 3)[1]


def test_recorded_path_replays_bit_exact(recording):
    res = replay(recording.records, recording.initial, recording.config)
    assert res.decisions == SMALL.warmup_windows + SMALL.eval_windows
    assert res.ok and res.first_mismatch_seq is None


def test_tampered_input_is_detected(recording):
    recs = list(recording.records)
    i = next(k for k, r in enumerate(recs) if r.kind == "BAR_CLOSED" and k > len(recs) // 2)
    payload = json.loads(recs[i].payload)
    payload["drawdown"] += 0.5
    recs[i] = LogRecord(recs[i].seq, recs[i].kind, json.dumps(payload))
    res = replay(recs, recording.initial, recording.config)
    assert not res.ok and res.first_mismatch_seq > recs[i].seq


def test_out_of_order_records_rejected(recording):
    recs = list(recording.records[:5])
    with pytest.raises(ValueError):
        replay(recs[::-1], recording.initial, recording.config)


def test_jsonl_and_ledger_round_trip(recording, tmp_path, capsys):
    header = {"schema_version": SCHEMA_VERSION, "engine_config": json.loads(encode_config(recording.config)),
              "initial_state": json.loads(encode_state(recording.initial))}
    path = tmp_path / "export.jsonl"
    lines = [json.dumps(header)] + [
        json.dumps({"seq": r.seq, "kind": r.kind, "payload": json.loads(r.payload)}) for r in recording.records
    ]
    path.write_text("\n".join(lines))
    assert main([str(path)]) == 0
    assert "verdict=MATCH" in capsys.readouterr().out

    db = tmp_path / "wick_ledger.test.sqlite"
    con = sqlite3.connect(db)
    con.executescript(LEDGER_SCHEMA)
    run = recording.initial.run_id
    con.execute("INSERT INTO runs VALUES (?, ?, ?, ?, ?, ?)",
                (run, "sha", "cfg", encode_config(recording.config), "test", 1))
    con.execute("INSERT INTO learner_checkpoints VALUES (?, ?, ?, ?)", (0, run, encode_state(recording.initial), "h"))
    con.executemany("INSERT INTO events (seq, run_id, ts_ms, symbol, kind, payload_json, payload_sha256) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    [(r.seq, run, r.seq, None, r.kind, r.payload, "h") for r in recording.records])
    con.commit()
    con.close()
    assert main([str(db)]) == 0


z_values = st.lists(st.floats(0.0, 20.0), max_size=50)


@given(st.dictionaries(st.sampled_from(["BTC/USDT", "ETH/USDT"]), st.lists(st.floats(-1, 1), max_size=20)),
       z_values, st.floats(0.1, 1e6), st.floats(0.1, 1e6), st.integers(0, 10**6))
def test_state_codec_round_trip(returns, z, a, b, n):
    tiers = [TierStats(BetaPosterior(a, b), 0.1, n, 0.2, n, 3.0, n)] * 3
    state = make_state("run-x", returns, z, tiers)
    assert decode_state(encode_state(state)) == state


@given(st.floats(0.0, 0.05), st.floats(0.01, 1.0))
def test_config_codec_round_trip(slip, l_max):
    cfg = EngineConfig(slip_max=slip, budget=BudgetConfig(l_max_port=l_max))
    assert decode_config(encode_config(cfg)) == cfg
