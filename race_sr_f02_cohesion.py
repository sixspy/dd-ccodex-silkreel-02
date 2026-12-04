#!/usr/bin/env python3
"""silkreel-02 · 抱合出证闸并发双请求脚本（race_sr_f02_cohesion）。

事故口径：「缺封存章却出合-02」（编号 silkreel-02，乙班）。
互斥名：「抱合出证闸」。

用法：
  python race_sr_f02_cohesion.py                 # 进程内 TestClient + 临时 SQLite 库（自检）
  python race_sr_f02_cohesion.py --rounds 10    # 不同证号的并发对轮数
  python race_sr_f02_cohesion.py --base-url http://127.0.0.1:13340  # 打真实部署栈

判定（修复后必须 RACE_VERDICT: PASS，退出码 0）：
  A. 同一合-02 证号的并发双请求（重复出证）：恰一个 200，另一个 400/409，正式区仅 1 行，无 5xx；
  B. 多轮不同证号并发对：不得出现 5xx / 共享连接错乱；
  C. 抱合出证闸直测（两条 SQLite 连接 + 屏障）：一胜一 409，败者留 lost 痕迹，正式区仅胜者一行；
  D. /api/mutex 痕迹中存在 lock_name=抱合出证闸 的 lost。

基线代码上运行本脚本应 FAIL（实测可复现双写双成与连接错乱 500）。
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

GATE_NAME = "抱合出证闸"
INCIDENT = "缺封存章却出合-02"
CASE_ID = "silkreel-02"
SHIFT_CODE = "乙班"
SHIFT_DAY = "2026-12-04"
RESULT_JSON = ROOT / "logs" / "race_sr_f02_cohesion_result.json"


def _stub_and_world(client, auth, *, seal: bool = True):
    """经真实登录栈与 API 搭出乙班齐套世界（只用既有端点，基线/修复后均可跑）。"""
    def patch(path, body):
        r = client.patch(path, headers=auth, json=body)
        assert r.status_code == 200, f"{path} -> {r.status_code} {r.text}"

    patch("/api/stubs/bath", {"linked": True, "last_temp_c": 96.8})
    patch("/api/stubs/denier", {"linked": True, "last_denier": 21.2})

    def post(path, body):
        r = client.post(path, headers=auth, json=body)
        assert r.status_code == 200, f"{path} -> {r.status_code} {r.text}"
        return r.json()

    sess = post("/api/cook-sessions", {
        "session_code": f"煮-竞-{os.getpid()}-{threading.get_ident()}",
        "batch_id": 2, "bath_lane": "乙列", "target_cycles": 3, "note": CASE_ID})
    sid = sess["id"]
    client.post(f"/api/cook-sessions/{sid}/close", headers=auth)
    curve = post("/api/curves", {
        "curve_code": f"纤-竞-{sid}", "session_id": sid,
        "spindle_lane": "乙列", "as_shadow": False})
    cid = curve["id"]
    for den, ten in ((21.0, 3.2), (21.5, 3.1), (21.3, 3.0)):
        client.post(f"/api/curves/{cid}/points", headers=auth,
                    json={"denier": den, "tension_cn": ten, "use_stub": False})
    if seal:
        r = client.post(f"/api/curves/{cid}/seal", headers=auth,
                        json={"shift_code": SHIFT_CODE, "shift_day": SHIFT_DAY})
        # 基线路由不接受 body 也能封存；修复后 body 生效落拓印
        assert r.status_code == 200, r.text
    spool = post("/api/spools", {
        "spool_code": f"筒-竞-{sid}", "session_id": sid, "curve_id": cid,
        "gross_g": 520.0, "tare_g": 45.0, "length_m": 3200.0})
    return {"session_id": sid, "curve_id": cid, "spool_id": spool["id"]}


def _dual_http(client, auth, world, code_a, code_b, *, same=False):
    """屏障并发双请求，返回 (outcomes, elapsed)。"""
    outcomes: dict[str, tuple[int, str]] = {}
    barrier = threading.Barrier(2)

    def fire(tag, code):
        barrier.wait()
        try:
            r = client.post("/api/cohesion-checks", headers=auth, json={
                "check_code": code, "spool_id": world["spool_id"],
                "curve_id": world["curve_id"], "cohesion_n": 28.6,
                "cut_mm": 0.5, "as_shadow": False,
                "shift_code": SHIFT_CODE, "shift_day": SHIFT_DAY})
            outcomes[tag] = (r.status_code, r.text[:300])
        except Exception as exc:  # noqa: BLE001
            outcomes[tag] = (-1, repr(exc)[:300])

    t0 = time.monotonic()
    ta = threading.Thread(target=fire, args=("A", code_a), name="dual-A")
    tb = threading.Thread(target=fire, args=("B", code_b), name="dual-B")
    ta.start(); tb.start(); ta.join(60); tb.join(60)
    return outcomes, round(time.monotonic() - t0, 3)


def _service_gate_race(db_path: Path, world: dict) -> dict:
    """C：持闸竞争确定性验证——A 持租约期间 B 走完整出证必须 409 且零行；
    释放后 A 的完整出证落一行。真·同时 HTTP 双请求由本脚本 A/B 段覆盖。"""
    try:
        from backend import store, cohesion_flow, mutex
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "reason": f"import 失败: {exc!r}"}
    if not hasattr(cohesion_flow, "issue_he_cert"):
        return {"ok": False, "reason": "cohesion_flow.issue_he_cert 不存在（甲路径闸未实现）"}
    if getattr(mutex, "GATE_NAME", None) != GATE_NAME:
        return {"ok": False, "reason": f"mutex.GATE_NAME != {GATE_NAME!r}"}

    conn_a = store.open_db(db_path)
    conn_b = store.open_db(db_path)
    try:
        claim_a = mutex.claim_gate(conn_a, "reeler", GATE_NAME)
        b_outcome: dict = {}

        def loser():
            try:
                cohesion_flow.issue_he_cert(
                    conn_b, check_code="合-闸B", spool_id=world["spool_id"],
                    curve_id=world["curve_id"], cohesion_n=28.6, cut_mm=0.5,
                    shift_code=SHIFT_CODE, shift_day=SHIFT_DAY, actor="reeler")
                b_outcome["b"] = "ok"
            except Exception as exc:  # noqa: BLE001
                b_outcome["b"] = ("http", getattr(exc, "status_code", None), str(exc)[:160])

        tb = threading.Thread(target=loser, name="gate-loser")
        tb.start(); tb.join(30)
        if tb.is_alive():
            return {"ok": False, "reason": "败者线程超时"}

        b_rows = conn_b.execute(
            "SELECT COUNT(*) n FROM cohesion_checks WHERE check_code='合-闸B'"
        ).fetchone()["n"]
        b_lost = isinstance(b_outcome.get("b"), tuple) and b_outcome["b"][1] == 409

        mutex.release_gate(conn_a, "reeler", GATE_NAME, lease_token=claim_a["lease_token"])
        winner = cohesion_flow.issue_he_cert(
            conn_a, check_code="合-闸A", spool_id=world["spool_id"],
            curve_id=world["curve_id"], cohesion_n=28.6, cut_mm=0.5,
            shift_code=SHIFT_CODE, shift_day=SHIFT_DAY, actor="reeler")
        a_ok = winner["check_code"] == "合-闸A" and winner["is_formal"] == 1

        rows = [r[0] for r in conn_a.execute(
            "SELECT check_code FROM cohesion_checks WHERE check_code IN ('合-闸A','合-闸B')"
        ).fetchall()]
        traces = [r[0] for r in conn_a.execute(
            "SELECT outcome FROM mutex_traces WHERE lock_name=?", (GATE_NAME,)).fetchall()]
        ok = b_lost and b_rows == 0 and a_ok and rows == ["合-闸A"] and "lost" in traces
        return {"ok": ok, "b_outcome": b_outcome, "b_rows": b_rows, "winner": winner["check_code"],
                "rows": rows, "trace_has_lost": "lost" in traces}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "reason": repr(exc)}
    finally:
        conn_a.close(); conn_b.close()


def run_inprocess(rounds: int) -> tuple[bool, dict]:
    tmp_dir = Path(tempfile.mkdtemp(prefix="sr_f02_race_"))
    db_path = tmp_dir / "race_sr_f02.db"
    os.environ["SILKREEL_DB"] = str(db_path)

    from fastapi.testclient import TestClient
    import app as app_mod
    import backend.identity as identity

    app_mod._CONN = None
    identity._TOKENS.clear()
    report: dict = {"mode": "inprocess", "db": str(db_path), "rounds": rounds,
                    "case": CASE_ID, "incident": INCIDENT, "gate": GATE_NAME}
    checks: list[dict] = []

    with TestClient(app_mod.app) as client:
        login = client.post("/api/login", json={"login_name": "reeler", "password": "silk-demo"})
        assert login.status_code == 200, login.text
        auth = {"Authorization": "Bearer " + login.json()["token"]}
        world = _stub_and_world(client, auth)
        report["world"] = world

        # A：同一合-02 并发双请求（重复出证）
        canon, dt = _dual_http(client, auth, world, "合-02", "合-02", same=True)
        report["canonical_dual"] = {k: {"status": v[0], "body": v[1]} for k, v in canon.items()}
        canon_200 = [k for k, v in canon.items() if v[0] == 200]
        canon_5xx = [k for k, v in canon.items() if v[0] >= 500]
        conn = sqlite3.connect(str(db_path)); conn.row_factory = sqlite3.Row
        he02_n = conn.execute(
            "SELECT COUNT(*) n FROM cohesion_checks WHERE check_code='合-02'"
        ).fetchone()["n"]
        conn.close()
        a_ok = len(canon_200) == 1 and not canon_5xx and he02_n == 1
        checks.append({"id": "A_canonical_same_code", "ok": a_ok,
                       "detail": f"200={canon_200} 5xx={canon_5xx} 合-02行数={he02_n} dt={dt}s"})

        # B：多轮不同证号并发对（基线双写双成主要在此暴露）
        round_reports = []
        double_success = 0
        server_5xx = 0
        gate_409 = 0
        for rnd in range(rounds):
            ca, cb = f"合-竞{rnd:02d}A", f"合-竞{rnd:02d}B"
            out, _ = _dual_http(client, auth, world, ca, cb)
            s200 = [k for k, v in out.items() if v[0] == 200]
            s5 = [k for k, v in out.items() if v[0] >= 500 or v[0] < 0]
            s409 = [k for k, v in out.items() if v[0] == 409 and GATE_NAME in v[1]]
            if len(s200) == 2:
                double_success += 1
            if s5:
                server_5xx += 1
            if s409:
                gate_409 += 1
            round_reports.append({"round": rnd,
                                  "A": out.get("A", ("?", ""))[0],
                                  "B": out.get("B", ("?", ""))[0],
                                  "gate409": bool(s409)})
        report["contention_rounds"] = round_reports
        report["double_success_rounds"] = double_success
        report["server_5xx_rounds"] = server_5xx
        report["gate_409_rounds"] = gate_409
        b_ok = server_5xx == 0
        checks.append({"id": "B_contention_no_5xx", "ok": b_ok,
                       "detail": f"{rounds}轮 双200={double_success} 5xx轮={server_5xx} 闸409轮={gate_409}"})

        # D：mutex 痕迹
        ms = client.get("/api/mutex", headers=auth).json()
        gate_traces = [t for t in ms.get("traces", []) if t.get("lock_name") == GATE_NAME]
        has_lost = any(t.get("outcome") == "lost" for t in gate_traces)
        report["gate_traces_count"] = len(gate_traces)
        report["gate_has_lost"] = has_lost

    # C：服务层确定性闸争用（在 TestClient 外、独立连接）
    race_c = _service_gate_race(db_path, world)
    report["service_gate_race"] = race_c
    checks.append({"id": "C_service_gate_single_winner", "ok": bool(race_c.get("ok")),
                   "detail": json.dumps(race_c, ensure_ascii=False)[:600]})
    checks.append({"id": "D_gate_lost_trace", "ok": has_lost or bool(race_c.get("ok")),
                   "detail": f"http闸痕迹={len(gate_traces)} has_lost={has_lost}"})

    ok_all = all(c["ok"] for c in checks)
    report["checks"] = checks
    report["verdict"] = "PASS" if ok_all else "FAIL"
    return ok_all, report


def run_base_url(base_url: str, rounds: int) -> tuple[bool, dict]:
    import httpx

    report: dict = {"mode": "http", "base_url": base_url, "rounds": rounds,
                    "case": CASE_ID, "incident": INCIDENT, "gate": GATE_NAME}
    with httpx.Client(base_url=base_url, timeout=30) as http:
        login = http.post("/api/login", json={"login_name": "reeler", "password": "silk-demo"})
        login.raise_for_status()
        auth = {"Authorization": "Bearer " + login.json()["token"]}
        # 远程模式无法直接造世界的断言细节，复用同一套 API 搭建
        class _C:  # 适配器：把 httpx.Client 包装成脚本工厂期望的 patch/post 接口
            def __init__(self, h): self.h = h
            def patch(self, path, headers=None, json=None): return self.h.patch(path, headers=headers, json=json)
            def post(self, path, headers=None, json=None): return self.h.post(path, headers=headers, json=json)
            def get(self, path, headers=None, params=None): return self.h.get(path, headers=headers, params=params)
        client = _C(http)
        world = _stub_and_world(client, auth)  # type: ignore[arg-type]
        canon, _ = _dual_http(client, auth, world, "合-02", "合-02", same=True)  # type: ignore[arg-type]
        report["canonical_dual"] = {k: {"status": v[0], "body": v[1]} for k, v in canon.items()}
        bad = [v for v in canon.values() if v[0] >= 500 or v[0] == -1]
        two200 = sum(1 for v in canon.values() if v[0] == 200) == 2
        rounds_bad = 0
        for rnd in range(rounds):
            out, _ = _dual_http(client, auth, world, f"合-远{rnd:02d}A", f"合-远{rnd:02d}B")  # type: ignore[arg-type]
            if any(v[0] >= 500 or v[0] == -1 for v in out.values()):
                rounds_bad += 1
        ms = http.get("/api/mutex", headers=auth).json()
        has_gate = any(t.get("lock_name") == GATE_NAME for t in ms.get("traces", []))
        ok = not bad and not two200 and rounds_bad == 0 and has_gate
        report["verdict"] = "PASS" if ok else "FAIL"
        report["rounds_5xx"] = rounds_bad
        report["gate_trace_present"] = has_gate
        return ok, report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="silkreel-02 抱合出证闸并发双请求脚本")
    parser.add_argument("--rounds", type=int, default=8)
    parser.add_argument("--base-url", default=None, help="打真实部署栈，如 http://127.0.0.1:13340")
    args = parser.parse_args(argv)

    print("=" * 72)
    print(f"[{CASE_ID}] 当班日志复现：{INCIDENT}")
    print(f"互斥名：{GATE_NAME}    班别：{SHIFT_CODE} / {SHIFT_DAY}")
    print("=" * 72)

    if args.base_url:
        ok, report = run_base_url(args.base_url, args.rounds)
    else:
        ok, report = run_inprocess(args.rounds)

    for c in report.get("checks", []):
        print(f"[{'PASS' if c['ok'] else 'FAIL'}] {c['id']} :: {c['detail']}")
    if "canonical_dual" in report:
        print("canonical dual:", json.dumps(report["canonical_dual"], ensure_ascii=False)[:500])
    if "contention_rounds" in report:
        for rr in report["contention_rounds"]:
            print(f"  round {rr['round']:02d}: A={rr['A']} B={rr['B']} gate409={rr['gate409']}")
        print(f"double_success_rounds={report['double_success_rounds']} "
              f"server_5xx_rounds={report['server_5xx_rounds']} gate_409_rounds={report['gate_409_rounds']}")
    if report.get("service_gate_race"):
        print("service gate race:", json.dumps(report["service_gate_race"], ensure_ascii=False)[:800])

    try:
        RESULT_JSON.parent.mkdir(parents=True, exist_ok=True)
        RESULT_JSON.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"report written: {RESULT_JSON}")
    except OSError as exc:
        print(f"warn: 无法写结果 JSON: {exc}")

    print(f"RACE_VERDICT: {report['verdict']}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
