"""Tests for CAPTCHA verification and atomic single-use token consumption."""

from __future__ import annotations

import random
import re
import threading
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import RetentionConfig, Settings
from app.database import cleanup, connect, transaction
from app.engines.pow import generate_salt, solve_pow
from app.engines.verification import consume, verify
from app.main import create_app

TEST_SID = "verify-test-session"


def _seed_challenge(
    db,
    *,
    challenge_id: str = "ch-001",
    session_id: str = TEST_SID,
    preset: str = "Easy",
    target_x: float = 120.0,
    tolerance: int = 8,
    difficulty: int = 6,
    max_attempts: int = 5,
    token_ttl_sec: int = 300,
    now: float = 1_700_000_000.0,
    ttl_sec: int = 120,
    status: str = "pending",
    attempts: int = 0,
) -> dict:
    salt = generate_salt()
    with transaction(db):
        db.execute(
            """
            INSERT INTO challenges (
                id, session_id, preset, target_x, tolerance,
                pow_salt, pow_difficulty, pow_mem_kb,
                attempts, max_attempts, token_ttl_sec,
                status, expires_at, created_at, closed_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                challenge_id,
                session_id,
                preset,
                target_x,
                tolerance,
                salt,
                difficulty,
                1024,
                attempts,
                max_attempts,
                token_ttl_sec,
                status,
                now + ttl_sec,
                now,
                None if status == "pending" else now,
            ),
        )
    return {
        "challenge_id": challenge_id,
        "salt": salt,
        "difficulty": difficulty,
        "mem_kb": 1024,
        "time_cost": 1,
        "target_x": target_x,
        "tolerance": tolerance,
        "expires_at": now + ttl_sec,
        "token_ttl_sec": token_ttl_sec,
    }


@pytest.fixture
def active_token(db, clock, settings: Settings) -> str:
    ch = _seed_challenge(db, now=clock())
    nonce, _ = solve_pow(ch)
    verdict = verify(
        db,
        TEST_SID,
        {"challenge_id": ch["challenge_id"], "x": ch["target_x"], "pow_nonce": nonce},
        clock(),
        settings,
    )
    assert verdict.verified is True
    assert verdict.token is not None
    return verdict.token


@pytest.fixture
def submit_pair(settings: Settings, clock):
    def _run(token: str) -> list[int]:
        db_file: Path = settings.db_path
        conn1 = connect(db_file)
        conn2 = connect(db_file)
        barrier = threading.Barrier(2)
        results: list[int] = [0, 0]

        def worker(idx: int, conn) -> None:
            barrier.wait(timeout=5.0)
            ok = consume(conn, TEST_SID, token, clock())
            results[idx] = 200 if ok else 400

        t1 = threading.Thread(target=worker, args=(0, conn1))
        t2 = threading.Thread(target=worker, args=(1, conn2))
        t1.start()
        t2.start()
        t1.join(timeout=5.0)
        t2.join(timeout=5.0)
        conn1.close()
        conn2.close()
        return results

    return _run


def test_single_use(active_token, submit_pair):
    results = submit_pair(active_token)
    assert sorted(results) == [200, 400]


def test_slider_x_pow_matrix(db, clock, settings: Settings) -> None:
    # 1. PoW pass + Slider pass -> verified=True
    ch1 = _seed_challenge(db, challenge_id="ch-pass", now=clock())
    nonce1, _ = solve_pow(ch1)
    v1 = verify(db, TEST_SID, {"challenge_id": "ch-pass", "x": 120.0, "pow_nonce": nonce1}, clock(), settings)
    assert v1.http_status == 200
    assert v1.verified is True
    assert v1.token is not None and len(v1.token) >= 32
    assert v1.expires_in == 300
    assert v1.snap_x == 120.0
    assert v1.to_response_dict() == {
        "verified": True,
        "token": v1.token,
        "expires_in": 300,
        "snap_x": 120.0,
    }

    # 2. PoW pass + Slider fail -> retry_slider
    ch2 = _seed_challenge(db, challenge_id="ch-slider-fail", now=clock())
    nonce2, _ = solve_pow(ch2)
    v2 = verify(db, TEST_SID, {"challenge_id": "ch-slider-fail", "x": 129.0, "pow_nonce": nonce2}, clock(), settings)
    assert v2.http_status == 200
    assert v2.verified is False
    assert v2.reason == "retry_slider"
    assert v2.attempts_left == 4
    assert v2.snap_x is None
    assert v2.to_response_dict() == {
        "verified": False,
        "reason": "retry_slider",
        "attempts_left": 4,
    }

    # 3. PoW fail + Slider pass -> retry_pow
    v3 = verify(db, TEST_SID, {"challenge_id": "ch-slider-fail", "x": 120.0, "pow_nonce": "bad"}, clock(), settings)
    assert v3.http_status == 200
    assert v3.verified is False
    assert v3.reason == "retry_pow"
    assert v3.attempts_left == 3
    assert v3.snap_x is None

    # 4. PoW fail + Slider fail -> PoW checked first -> retry_pow, single increment
    v4 = verify(db, TEST_SID, {"challenge_id": "ch-slider-fail", "x": 999.0, "pow_nonce": "bad"}, clock(), settings)
    assert v4.http_status == 200
    assert v4.verified is False
    assert v4.reason == "retry_pow"
    assert v4.attempts_left == 2

    ch_row = db.execute("SELECT attempts, status FROM challenges WHERE id = ?", ("ch-slider-fail",)).fetchone()
    rl_row = db.execute("SELECT fail_streak FROM rate_limit_state WHERE session_id = ?", (TEST_SID,)).fetchone()
    assert ch_row["attempts"] == 3
    assert ch_row["status"] == "pending"
    assert rl_row["fail_streak"] == 3


def test_slider_tolerance_boundaries_in_verify(db, clock, settings: Settings) -> None:
    ch = _seed_challenge(db, challenge_id="ch-tol", target_x=150.0, tolerance=5, now=clock())
    nonce, _ = solve_pow(ch)

    v_fail = verify(db, TEST_SID, {"challenge_id": "ch-tol", "x": 144.9, "pow_nonce": nonce}, clock(), settings)
    assert v_fail.verified is False
    assert v_fail.reason == "retry_slider"

    v_pass = verify(db, TEST_SID, {"challenge_id": "ch-tol", "x": 155.0, "pow_nonce": nonce}, clock(), settings)
    assert v_pass.verified is True
    assert v_pass.snap_x == 150.0


def test_challenge_ttl_boundaries(db, clock, settings: Settings) -> None:
    # expires_at - 1 -> valid
    ch_ok = _seed_challenge(db, challenge_id="ch-ttl-ok", now=clock(), ttl_sec=60)
    nonce_ok, _ = solve_pow(ch_ok)
    clock.set(ch_ok["expires_at"] - 1.0)
    v_ok = verify(db, TEST_SID, {"challenge_id": "ch-ttl-ok", "x": 120.0, "pow_nonce": nonce_ok}, clock(), settings)
    assert v_ok.verified is True

    # expires_at -> expired (now >= expires_at)
    ch_exact = _seed_challenge(db, challenge_id="ch-ttl-exact", now=clock(), ttl_sec=60)
    nonce_exact, _ = solve_pow(ch_exact)
    clock.set(ch_exact["expires_at"])
    v_exact = verify(db, TEST_SID, {"challenge_id": "ch-ttl-exact", "x": 120.0, "pow_nonce": nonce_exact}, clock(), settings)
    assert v_exact.http_status == 200
    assert v_exact.verified is False
    assert v_exact.reason == "reset"
    assert v_exact.attempts_left == 0

    row_exact = db.execute("SELECT status, closed_at FROM challenges WHERE id = ?", ("ch-ttl-exact",)).fetchone()
    assert row_exact["status"] == "expired"
    assert row_exact["closed_at"] == ch_exact["expires_at"]

    # Subsequent verify on closed expired challenge rejected at Step 1
    v_after = verify(db, TEST_SID, {"challenge_id": "ch-ttl-exact", "x": 120.0, "pow_nonce": nonce_exact}, clock(), settings)
    assert v_after.http_status == 400
    assert v_after.verified is False

    # expires_at + 1 -> expired with closed_at == expires_at
    ch_late = _seed_challenge(db, challenge_id="ch-ttl-late", now=clock(), ttl_sec=60)
    nonce_late, _ = solve_pow(ch_late)
    clock.set(ch_late["expires_at"] + 1.0)
    v_late = verify(db, TEST_SID, {"challenge_id": "ch-ttl-late", "x": 120.0, "pow_nonce": nonce_late}, clock(), settings)
    assert v_late.http_status == 200
    assert v_late.verified is False
    assert v_late.reason == "reset"
    row_late = db.execute("SELECT status, closed_at FROM challenges WHERE id = ?", ("ch-ttl-late",)).fetchone()
    assert row_late["status"] == "expired"
    assert row_late["closed_at"] == ch_late["expires_at"]


def test_exhausted_attempts_closes_challenge(db, clock, settings: Settings) -> None:
    ch = _seed_challenge(db, challenge_id="ch-exh", max_attempts=2, now=clock())
    nonce, _ = solve_pow(ch)

    v1 = verify(db, TEST_SID, {"challenge_id": "ch-exh", "x": 200.0, "pow_nonce": nonce}, clock(), settings)
    assert v1.verified is False
    assert v1.reason == "retry_slider"
    assert v1.attempts_left == 1

    v2 = verify(db, TEST_SID, {"challenge_id": "ch-exh", "x": 200.0, "pow_nonce": nonce}, clock(), settings)
    assert v2.http_status == 200
    assert v2.verified is False
    assert v2.reason == "reset"
    assert v2.attempts_left == 0

    row = db.execute("SELECT attempts, status, closed_at FROM challenges WHERE id = ?", ("ch-exh",)).fetchone()
    assert row["attempts"] == 2
    assert row["status"] == "exhausted"
    assert row["closed_at"] == clock()

    # Further attempt with correct answer is rejected at Step 1 without changing attempts
    v3 = verify(db, TEST_SID, {"challenge_id": "ch-exh", "x": 120.0, "pow_nonce": nonce}, clock(), settings)
    assert v3.http_status == 400
    assert v3.verified is False
    row2 = db.execute("SELECT attempts FROM challenges WHERE id = ?", ("ch-exh",)).fetchone()
    assert row2["attempts"] == 2


def test_step1_rejections_and_invalid_payload(db, clock, settings: Settings) -> None:
    ch = _seed_challenge(db, challenge_id="ch-own", session_id="owner-sid", now=clock())
    nonce, _ = solve_pow(ch)

    assert verify(db, "", {"challenge_id": "ch-own", "x": 120, "pow_nonce": nonce}, clock(), settings).http_status == 400
    assert verify(db, "owner-sid", {"challenge_id": "missing", "x": 120, "pow_nonce": nonce}, clock(), settings).http_status == 400
    assert verify(db, "other-sid", {"challenge_id": "ch-own", "x": 120, "pow_nonce": nonce}, clock(), settings).http_status == 400
    assert verify(db, "owner-sid", {"challenge_id": "ch-own", "x": float("nan"), "pow_nonce": nonce}, clock(), settings).http_status == 422
    assert verify(db, "owner-sid", {"challenge_id": "ch-own", "x": True, "pow_nonce": nonce}, clock(), settings).http_status == 422

    # Ensure owner's challenge was untouched by attacker / invalid calls
    row = db.execute("SELECT attempts, status FROM challenges WHERE id = ?", ("ch-own",)).fetchone()
    assert row["attempts"] == 0
    assert row["status"] == "pending"


def test_fail_streak_reset_on_idle_and_success(db, clock, settings: Settings) -> None:
    ch1 = _seed_challenge(db, challenge_id="ch-fs1", now=clock())
    verify(db, TEST_SID, {"challenge_id": "ch-fs1", "x": 120.0, "pow_nonce": "bad"}, clock(), settings)
    verify(db, TEST_SID, {"challenge_id": "ch-fs1", "x": 120.0, "pow_nonce": "bad"}, clock(), settings)
    assert db.execute("SELECT fail_streak FROM rate_limit_state WHERE session_id = ?", (TEST_SID,)).fetchone()["fail_streak"] == 2

    # Idle for 300s resets prior fail_streak before adding 1
    clock.advance(300)
    ch2 = _seed_challenge(db, challenge_id="ch-fs2", now=clock())
    verify(db, TEST_SID, {"challenge_id": "ch-fs2", "x": 120.0, "pow_nonce": "bad"}, clock(), settings)
    assert db.execute("SELECT fail_streak FROM rate_limit_state WHERE session_id = ?", (TEST_SID,)).fetchone()["fail_streak"] == 1

    # Solving resets fail_streak to 0
    nonce2, _ = solve_pow(ch2)
    v = verify(db, TEST_SID, {"challenge_id": "ch-fs2", "x": 120.0, "pow_nonce": nonce2}, clock(), settings)
    assert v.verified is True
    rl = db.execute("SELECT fail_streak, last_failure_at FROM rate_limit_state WHERE session_id = ?", (TEST_SID,)).fetchone()
    assert rl["fail_streak"] == 0
    assert rl["last_failure_at"] is None


def test_concurrent_verify_issues_at_most_one_token(db, clock, settings: Settings) -> None:
    ch = _seed_challenge(db, challenge_id="ch-conc", now=clock())
    nonce, _ = solve_pow(ch)
    payload = {"challenge_id": "ch-conc", "x": 120.0, "pow_nonce": nonce}

    conn1 = connect(settings.db_path)
    conn2 = connect(settings.db_path)
    barrier = threading.Barrier(2)
    verdicts = [None, None]

    def worker(idx: int, conn) -> None:
        barrier.wait(timeout=5.0)
        verdicts[idx] = verify(conn, TEST_SID, payload, clock(), settings)

    t1 = threading.Thread(target=worker, args=(0, conn1))
    t2 = threading.Thread(target=worker, args=(1, conn2))
    t1.start()
    t2.start()
    t1.join(timeout=5.0)
    t2.join(timeout=5.0)
    conn1.close()
    conn2.close()

    verified_count = sum(1 for v in verdicts if v is not None and v.verified)
    rejected_count = sum(1 for v in verdicts if v is not None and not v.verified and v.http_status == 400)
    assert verified_count == 1
    assert rejected_count == 1
    token_count = db.execute("SELECT COUNT(*) FROM tokens WHERE challenge_id = ?", ("ch-conc",)).fetchone()[0]
    assert token_count == 1


def test_token_consume_boundaries_and_after_challenge_cleanup(db, clock, settings: Settings) -> None:
    ch = _seed_challenge(db, challenge_id="ch-tk", now=clock(), token_ttl_sec=300)
    nonce, _ = solve_pow(ch)
    v = verify(db, TEST_SID, {"challenge_id": "ch-tk", "x": 120.0, "pow_nonce": nonce}, clock(), settings)
    assert v.verified is True and v.token is not None

    tk_expires = clock() + 300.0
    # Wrong session cannot consume
    assert consume(db, "wrong-sid", v.token, tk_expires - 1.0) is False
    # Exact expiry (now >= expires_at) and past expiry rejected
    assert consume(db, TEST_SID, v.token, tk_expires) is False
    assert consume(db, TEST_SID, v.token, tk_expires + 1.0) is False

    # Physically clean up closed challenge while token stays within retention and TTL
    clock.advance(20.0)
    deleted = cleanup(db, clock(), RetentionConfig(challenge_retention_sec=10, token_retention_sec=600))
    assert deleted == 1
    assert db.execute("SELECT COUNT(*) FROM challenges WHERE id = ?", ("ch-tk",)).fetchone()[0] == 0

    # Token still consumes cleanly at expires_at - 1 even without challenge row
    assert consume(db, TEST_SID, v.token, tk_expires - 1.0) is True
    assert consume(db, TEST_SID, v.token, tk_expires - 1.0) is False


def _read_challenge_truth(db_path: Path, challenge_id: str) -> tuple[float, str, int]:
    conn = connect(db_path)
    try:
        row = conn.execute(
            "SELECT target_x, session_id, token_ttl_sec FROM challenges WHERE id = ?",
            (challenge_id,),
        ).fetchone()
        assert row is not None
        return float(row["target_x"]), str(row["session_id"]), int(row["token_ttl_sec"])
    finally:
        conn.close()


def test_http_get_home_and_full_verify_submit_flow(settings: Settings, clock) -> None:
    clock.set(1_700_000_000.0)
    application = create_app(settings, clock=clock)
    application.state.slider_rng = random.Random(7)

    with TestClient(application) as tc:
        home = tc.get("/")
        assert home.status_code == 200
        assert "captcha-widget" in home.text
        assert "/static/captcha.js" in home.text
        assert not re.search(r"https?://", home.text)

        init_res = tc.post("/captcha/init")
        assert init_res.status_code == 200
        init_data = init_res.json()
        cid = init_data["challenge_id"]
        target_x, _sid, token_ttl = _read_challenge_truth(settings.db_path, cid)

        pow_spec = {"challenge_id": cid, **init_data["pow"]}
        nonce, _ = solve_pow(pow_spec)

        # Wrong slider position first -> 200 retry_slider, no snap_x
        bad_verify = tc.post(
            "/captcha/verify",
            json={"challenge_id": cid, "x": target_x + 50.0, "pow_nonce": nonce},
        )
        assert bad_verify.status_code == 200
        assert bad_verify.json() == {
            "verified": False,
            "reason": "retry_slider",
            "attempts_left": 4,
        }

        # Correct slider + PoW -> 200 verified=True with snap_x and token
        good_verify = tc.post(
            "/captcha/verify",
            json={"challenge_id": cid, "x": target_x, "pow_nonce": nonce},
        )
        assert good_verify.status_code == 200
        v_data = good_verify.json()
        assert v_data["verified"] is True
        assert v_data["expires_in"] == token_ttl
        assert v_data["snap_x"] == target_x
        token = v_data["token"]
        assert isinstance(token, str) and len(token) >= 32

        # Submit form with demo credentials -> 200 ok=True; never persists password/username
        sub_ok = tc.post(
            "/submit",
            json={
                "username": "alice-demo",
                "password": "super-secret-demo-password",
                "captcha_token": token,
            },
        )
        assert sub_ok.status_code == 200
        assert sub_ok.json() == {"ok": True}

        # Replay of same token -> 400
        sub_replay = tc.post("/submit", json={"captcha_token": token})
        assert sub_replay.status_code == 400
        assert "reason" in sub_replay.json()

    conn = connect(settings.db_path)
    try:
        for table in ("challenges", "tokens", "rate_limit_state", "app_config", "events"):
            rows = conn.execute(f"SELECT * FROM {table}").fetchall()
            blob = " ".join(str(dict(r)) for r in rows)
            assert "super-secret-demo-password" not in blob
            assert "alice-demo" not in blob
    finally:
        conn.close()


def test_http_validation_422_and_cross_session_and_reset(settings: Settings, clock) -> None:
    clock.set(1_700_000_000.0)
    application = create_app(settings, clock=clock)
    application.state.slider_rng = random.Random(9)

    with TestClient(application) as tc_a, TestClient(application) as tc_b:
        init_res = tc_a.post("/captcha/init")
        assert init_res.status_code == 200
        init_data = init_res.json()
        cid = init_data["challenge_id"]
        target_x, _sid, _ttl = _read_challenge_truth(settings.db_path, cid)
        nonce, _ = solve_pow({"challenge_id": cid, **init_data["pow"]})

        # Extra undeclared fields & invalid types -> 422
        assert tc_a.post(
            "/captcha/verify",
            json={"challenge_id": cid, "x": target_x, "pow_nonce": nonce, "extra": 1},
        ).status_code == 422
        assert tc_a.post(
            "/captcha/verify",
            json={"challenge_id": cid, "x": True, "pow_nonce": nonce},
        ).status_code == 422
        assert tc_a.post(
            "/captcha/verify",
            json={"challenge_id": cid, "x": "120", "pow_nonce": nonce},
        ).status_code == 422
        assert tc_a.post(
            "/submit",
            json={"captcha_token": "abc", "extra": "nope"},
        ).status_code == 422
        assert tc_a.post("/submit", json={}).status_code == 422
        assert tc_a.post("/submit", json={"captcha_token": 123}).status_code == 422

        # Wrong session cannot verify A's challenge
        assert tc_b.post(
            "/captcha/verify",
            json={"challenge_id": cid, "x": target_x, "pow_nonce": nonce},
        ).status_code == 400

        # A verifies cleanly
        v_res = tc_a.post(
            "/captcha/verify",
            json={"challenge_id": cid, "x": target_x, "pow_nonce": nonce},
        )
        assert v_res.status_code == 200
        token = v_res.json()["token"]

        # Wrong session cannot consume A's token
        assert tc_b.post("/submit", json={"captcha_token": token}).status_code == 400

        # Re-init (reset) revokes A's active token so /submit rejects it
        assert tc_a.post("/captcha/init").status_code == 200
        assert tc_a.post("/submit", json={"captcha_token": token}).status_code == 400


def test_http_boundary_ttl_and_post_cleanup_submit(settings: Settings, clock) -> None:
    clock.set(1_700_000_000.0)
    application = create_app(settings, clock=clock)
    application.state.slider_rng = random.Random(13)

    with TestClient(application) as tc:
        # 1. Challenge expires at expires_at
        r1 = tc.post("/captcha/init").json()
        cid1 = r1["challenge_id"]
        target_x1, _sid, _ttl = _read_challenge_truth(settings.db_path, cid1)
        nonce1, _ = solve_pow({"challenge_id": cid1, **r1["pow"]})

        clock.set(r1["expires_at"])
        exp_res = tc.post(
            "/captcha/verify",
            json={"challenge_id": cid1, "x": target_x1, "pow_nonce": nonce1},
        )
        assert exp_res.status_code == 200
        assert exp_res.json() == {"verified": False, "reason": "reset", "attempts_left": 0}

        # 2. Verify new challenge, delete challenge row via cleanup, submit still works before token TTL
        r2 = tc.post("/captcha/init").json()
        cid2 = r2["challenge_id"]
        target_x2, _sid, token_ttl = _read_challenge_truth(settings.db_path, cid2)
        nonce2, _ = solve_pow({"challenge_id": cid2, **r2["pow"]})
        v2 = tc.post(
            "/captcha/verify",
            json={"challenge_id": cid2, "x": target_x2, "pow_nonce": nonce2},
        )
        assert v2.status_code == 200
        token2 = v2.json()["token"]

        conn = connect(settings.db_path)
        try:
            clock.advance(20.0)
            cleanup(conn, clock(), RetentionConfig(challenge_retention_sec=10, token_retention_sec=600))
            assert conn.execute("SELECT COUNT(*) FROM challenges WHERE id = ?", (cid2,)).fetchone()[0] == 0
        finally:
            conn.close()

        # Exactly at token expiry -> rejected
        token_expires = (r2["expires_at"] - 120.0) + token_ttl
        clock.set(token_expires)
        assert tc.post("/submit", json={"captcha_token": token2}).status_code == 400

        # Fresh token submitted at token_expires - 1 -> accepted even without challenge row
        r3 = tc.post("/captcha/init").json()
        cid3 = r3["challenge_id"]
        target_x3, _sid, ttl3 = _read_challenge_truth(settings.db_path, cid3)
        nonce3, _ = solve_pow({"challenge_id": cid3, **r3["pow"]})
        t_verify = clock()
        v3 = tc.post(
            "/captcha/verify",
            json={"challenge_id": cid3, "x": target_x3, "pow_nonce": nonce3},
        )
        token3 = v3.json()["token"]

        conn = connect(settings.db_path)
        try:
            cleanup(conn, t_verify + 20.0, RetentionConfig(challenge_retention_sec=10, token_retention_sec=600))
        finally:
            conn.close()

        clock.set(t_verify + ttl3 - 1.0)
        ok_res = tc.post("/submit", json={"captcha_token": token3})
        assert ok_res.status_code == 200
        assert ok_res.json() == {"ok": True}


def test_http_concurrent_verify_and_submit(settings: Settings, clock) -> None:
    clock.set(1_700_000_000.0)
    application = create_app(settings, clock=clock)
    application.state.slider_rng = random.Random(21)

    with TestClient(application) as tc:
        r = tc.post("/captcha/init").json()
        cid = r["challenge_id"]
        target_x, _sid, _ttl = _read_challenge_truth(settings.db_path, cid)
        nonce, _ = solve_pow({"challenge_id": cid, **r["pow"]})

        cookies = dict(tc.cookies)
        barrier_v = threading.Barrier(2)
        verify_results: list[tuple[int, dict]] = []
        lock = threading.Lock()

        def do_verify() -> None:
            with TestClient(application, cookies=cookies) as c:
                barrier_v.wait(timeout=5.0)
                resp = c.post(
                    "/captcha/verify",
                    json={"challenge_id": cid, "x": target_x, "pow_nonce": nonce},
                )
                with lock:
                    verify_results.append((resp.status_code, resp.json()))

        tv1 = threading.Thread(target=do_verify)
        tv2 = threading.Thread(target=do_verify)
        tv1.start()
        tv2.start()
        tv1.join(timeout=5.0)
        tv2.join(timeout=5.0)

        statuses = sorted(item[0] for item in verify_results)
        assert statuses == [200, 400]
        token = next(item[1]["token"] for item in verify_results if item[0] == 200)

        barrier_s = threading.Barrier(2)
        submit_statuses: list[int] = []

        def do_submit() -> None:
            with TestClient(application, cookies=cookies) as c:
                barrier_s.wait(timeout=5.0)
                resp = c.post("/submit", json={"captcha_token": token})
                with lock:
                    submit_statuses.append(resp.status_code)

        ts1 = threading.Thread(target=do_submit)
        ts2 = threading.Thread(target=do_submit)
        ts1.start()
        ts2.start()
        ts1.join(timeout=5.0)
        ts2.join(timeout=5.0)

        assert sorted(submit_statuses) == [200, 400]
