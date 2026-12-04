"""silkreel-02 · 争用失败测：互斥名「抱合出证闸」双写双成必须红。

断言三层：
1. 锁名唯一且为「抱合出证闸」，出证写口走该闸（基线是 per-curve 的
   cohesion_formal:<id> 且 check-then-upsert 有竞态）；
2. 两个并发出证（两条独立 SQLite 连接 + 屏障）必须一胜一败：
   胜者写正式行，败者拿 409 并留 lost 痕迹，绝不允许双写双成；
3. 仓库根的并发双请求脚本 race_sr_f02_cohesion.py 端到端跑通且判 PASS。

修复前本文件必须红：GATE_NAME/issue_he_cert 不存在，基线并发实测会双 200。
"""
from __future__ import annotations

import os
import subprocess
import sys
import threading
from pathlib import Path

import pytest
from fastapi import HTTPException

ROOT = Path(__file__).resolve().parents[1]
GATE_NAME = "抱合出证闸"
SHIFT_CODE = "乙班"
SHIFT_DAY = "2026-12-04"


def link_stubs(client, auth):
    client.patch("/api/stubs/bath", headers=auth,
                 json={"linked": True, "last_temp_c": 96.8})
    client.patch("/api/stubs/denier", headers=auth,
                 json={"linked": True, "last_denier": 21.2})


def build_complete_world(client, auth):
    """齐套当日世界：锁批 → 乙列煮茧收锅 → 曲线三点 → 当日封存（含封存拓印）→ 筒管。"""
    link_stubs(client, auth)
    sess = client.post("/api/cook-sessions", headers=auth, json={
        "session_code": "煮-竞", "batch_id": 2, "bath_lane": "乙列",
        "target_cycles": 3, "note": "sr_f02 race"})
    assert sess.status_code == 200, sess.text
    sid = sess.json()["id"]
    client.post(f"/api/cook-sessions/{sid}/close", headers=auth)
    curve = client.post("/api/curves", headers=auth, json={
        "curve_code": "纤-竞", "session_id": sid, "spindle_lane": "乙列", "as_shadow": False})
    assert curve.status_code == 200, curve.text
    cid = curve.json()["id"]
    for den, ten in ((21.0, 3.2), (21.5, 3.1), (21.3, 3.0)):
        client.post(f"/api/curves/{cid}/points", headers=auth,
                    json={"denier": den, "tension_cn": ten, "use_stub": False})
    seal = client.post(f"/api/curves/{cid}/seal", headers=auth,
                       json={"shift_code": SHIFT_CODE, "shift_day": SHIFT_DAY})
    assert seal.status_code == 200, seal.text
    spool = client.post("/api/spools", headers=auth, json={
        "spool_code": "筒-竞", "session_id": sid, "curve_id": cid,
        "gross_g": 520.0, "tare_g": 45.0, "length_m": 3200.0})
    assert spool.status_code == 200, spool.text
    return {"session_id": sid, "curve_id": cid, "spool_id": spool.json()["id"]}


def test_f02_race_gate_name_is_single_named_lock():
    from backend import mutex, cohesion_flow

    assert getattr(mutex, "GATE_NAME", None) == GATE_NAME
    gate_src = (ROOT / "backend" / "mutex.py").read_text(encoding="utf-8")
    coh_src = (ROOT / "backend" / "cohesion_flow.py").read_text(encoding="utf-8")
    assert GATE_NAME in gate_src
    # 出证服务必须引用同一闸名常量，新写口走全局闸，不再使用 per-curve 旧锁名
    assert "GATE_NAME" in coh_src
    assert "cohesion_formal:" not in coh_src
    # 新写口函数必须存在（甲路径单事务闸）
    assert callable(getattr(cohesion_flow, "issue_he_cert", None))


def test_f02_race_gate_excludes_concurrent_second_writer(client, auth):
    """持闸期间的第二个并发出证必须被「抱合出证闸」409 拦截且正式区零行。

    用已提交的活跃租约模拟胜者正在出证事务中（真并发由 race 脚本的 HTTP
    双请求端到端覆盖）：败者走完整 issue_he_cert 也在认领处被挡，绝不双写双成。
    """
    from backend import store, cohesion_flow, mutex

    world = build_complete_world(client, auth)
    db_path = Path(os.environ["SILKREEL_DB"])
    conn_a = store.open_db(db_path)
    conn_b = store.open_db(db_path)

    # 胜者 A 原子认领并持有闸（不立即释放，模拟出证临界区进行中）
    claim_a = mutex.claim_gate(conn_a, "reeler", mutex.GATE_NAME)
    assert claim_a["lease_token"]

    # 败者 B 在另一连接/线程走完整出证写口 → 必须 409
    b_outcome: dict[str, tuple] = {}

    def loser():
        try:
            cohesion_flow.issue_he_cert(
                conn_b,
                check_code="合-竞B",
                spool_id=world["spool_id"],
                curve_id=world["curve_id"],
                cohesion_n=28.6,
                cut_mm=0.5,
                shift_code=SHIFT_CODE,
                shift_day=SHIFT_DAY,
                actor="reeler",
            )
            b_outcome["b"] = ("ok",)
        except HTTPException as exc:
            b_outcome["b"] = ("http", int(exc.status_code), str(exc.detail))
        except Exception as exc:  # noqa: BLE001
            b_outcome["b"] = ("error", repr(exc))

    t_b = threading.Thread(target=loser, name="gate-loser")
    t_b.start(); t_b.join(timeout=30)
    assert not t_b.is_alive()
    assert b_outcome["b"][0] == "http" and b_outcome["b"][1] == 409, b_outcome
    assert GATE_NAME in b_outcome["b"][2]

    # 直接认领同样被挡（锁原语层面的互斥）
    with pytest.raises(HTTPException) as ei:
        mutex.claim_gate(conn_b, "reeler", mutex.GATE_NAME)
    assert ei.value.status_code == 409

    # 败者不得落任何正式行
    rows_b = conn_b.execute(
        "SELECT COUNT(*) AS n FROM cohesion_checks WHERE check_code='合-竞B'"
    ).fetchone()["n"]
    assert rows_b == 0

    # 胜者释放租约后，其完整出证写口才落正式行（一胜一行）
    assert mutex.release_gate(
        conn_a, "reeler", mutex.GATE_NAME, lease_token=claim_a["lease_token"]
    )["ok"]
    winner = cohesion_flow.issue_he_cert(
        conn_a,
        check_code="合-竞A",
        spool_id=world["spool_id"],
        curve_id=world["curve_id"],
        cohesion_n=28.6,
        cut_mm=0.5,
        shift_code=SHIFT_CODE,
        shift_day=SHIFT_DAY,
        actor="reeler",
    )
    assert winner["check_code"] == "合-竞A" and winner["is_formal"] == 1

    rows = conn_a.execute(
        "SELECT check_code FROM cohesion_checks WHERE check_code IN ('合-竞A','合-竞B')"
    ).fetchall()
    assert [r[0] for r in rows] == ["合-竞A"]

    trace_outcomes = [
        r[0]
        for r in conn_a.execute(
            "SELECT outcome FROM mutex_traces WHERE lock_name=? ORDER BY id", (GATE_NAME,)
        ).fetchall()
    ]
    assert "won" in trace_outcomes and "lost" in trace_outcomes, trace_outcomes
    conn_a.close(); conn_b.close()


def test_f02_race_script_end_to_end_passes():
    """仓库根并发双请求脚本必须可独立运行并给出 RACE_VERDICT: PASS。"""
    script = ROOT / "race_sr_f02_cohesion.py"
    assert script.is_file(), "缺少并发双请求脚本 race_sr_f02_cohesion.py"
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT)
    env.pop("SILKREEL_DB", None)  # 脚本自管临时库，避免借测试库
    proc = subprocess.run(
        [sys.executable, str(script), "--rounds", "6"],
        cwd=str(ROOT), env=env, capture_output=True, text=True, timeout=240,
    )
    print("\n--- race script stdout ---\n" + proc.stdout)
    if proc.stderr.strip():
        print("--- race script stderr ---\n" + proc.stderr[-2000:])
    assert proc.returncode == 0, (
        f"race 脚本退出码 {proc.returncode}\nSTDOUT:{proc.stdout[-3000:]}\nSTDERR:{proc.stderr[-3000:]}"
    )
    assert "RACE_VERDICT: PASS" in proc.stdout
    assert GATE_NAME in proc.stdout
