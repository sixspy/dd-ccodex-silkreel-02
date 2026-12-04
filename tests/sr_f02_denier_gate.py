"""silkreel-02 · 失败测甲：纤度曲线缺封存章仍插入抱合合格证（写口边界）。

主链路：「纤度曲线缺封存章仍出具抱合合格证」（编号 silkreel-02，乙班，合-02）。
择路甲：封存章齐套核验与抱合合格证写入必须在同一数据库事务内；
未齐套则事务失败、正式区 cohesion_checks 不增行。互斥名固定为「抱合出证闸」。

本文件在修复前必须先红：基线代码没有封存拓印簿、没有抱合出证闸事务，
缺章尝试的错误口径与落库审计也不满足本契约。
"""
from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path

import pytest

CASE_ID = "silkreel-02"
INCIDENT = "缺封存章却出合-02"
GATE_NAME = "抱合出证闸"
SHIFT_CODE = "乙班"
SHIFT_DAY = "2026-12-04"      # 乙班当班当日（夹具固定班次日，不依赖运行时钟）
YESTERDAY = "2026-12-03"


# ---------------------------------------------------------------- 夹具工厂

def link_stubs(client, auth):
    assert client.patch(
        "/api/stubs/bath", headers=auth,
        json={"linked": True, "last_temp_c": 96.8},
    ).status_code == 200
    assert client.patch(
        "/api/stubs/denier", headers=auth,
        json={"linked": True, "last_denier": 21.2},
    ).status_code == 200


def build_yiban_world(
    client,
    auth,
    *,
    sealed: bool = False,
    seal_day: str = SHIFT_DAY,
    curve_code: str = "纤-乙-02",
    session_code: str = "煮-乙-02",
    spool_code: str = "筒-乙-02",
):
    """构造乙班一个釜次：锁定茧批(种子 batch 2) → 煮茧(乙列) → 收锅 → 纤度曲线 → 3 点 → 筒管。

    sealed=True 时走封存（甲路径修复后封存动作会落「曲线封存章」拓印）。
    """
    link_stubs(client, auth)
    sess = client.post(
        "/api/cook-sessions", headers=auth,
        json={
            "session_code": session_code,
            "batch_id": 2,
            "bath_lane": "乙列",
            "target_cycles": 3,
            "note": "silkreel-02 乙班夹具",
        },
    )
    assert sess.status_code == 200, sess.text
    session_id = sess.json()["id"]
    assert client.post(f"/api/cook-sessions/{session_id}/close", headers=auth).status_code == 200

    curve = client.post(
        "/api/curves", headers=auth,
        json={
            "curve_code": curve_code,
            "session_id": session_id,
            "spindle_lane": "乙列",
            "as_shadow": False,
        },
    )
    assert curve.status_code == 200, curve.text
    curve_id = curve.json()["id"]

    for den, ten in ((21.0, 3.2), (21.5, 3.1), (21.3, 3.0)):
        p = client.post(
            f"/api/curves/{curve_id}/points", headers=auth,
            json={"denier": den, "tension_cn": ten, "use_stub": False},
        )
        assert p.status_code == 200, p.text

    seal_resp = None
    if sealed:
        seal_resp = client.post(
            f"/api/curves/{curve_id}/seal", headers=auth,
            json={"shift_code": SHIFT_CODE, "shift_day": seal_day},
        )
        assert seal_resp.status_code == 200, seal_resp.text

    spool = client.post(
        "/api/spools", headers=auth,
        json={
            "spool_code": spool_code,
            "session_id": session_id,
            "curve_id": curve_id,
            "gross_g": 520.0,
            "tare_g": 45.0,
            "length_m": 3200.0,
        },
    )
    assert spool.status_code == 200, spool.text
    return {
        "session_id": session_id,
        "curve_id": curve_id,
        "spool_id": spool.json()["id"],
        "seal": seal_resp.json() if seal_resp is not None else None,
    }


def raw_db() -> sqlite3.Connection:
    path = os.environ["SILKREEL_DB"]
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def post_he_cert(client, auth, world, code="合-02", *, day=SHIFT_DAY, **over):
    body = {
        "check_code": code,
        "spool_id": world["spool_id"],
        "curve_id": world["curve_id"],
        "cohesion_n": 28.6,
        "cut_mm": 0.5,
        "as_shadow": False,
        "shift_code": SHIFT_CODE,
        "shift_day": day,
    }
    body.update(over)
    return client.post("/api/cohesion-checks", headers=auth, json=body)


# ---------------------------------------------------------------- 红灯复现

def test_f02_a_reproduce_incident_missing_seal_still_inserts_he02(client, auth):
    """先用夹具「缺封存章却出合-02」复现事故，再断言甲路径闸口与落库边界。"""
    world = build_yiban_world(client, auth, sealed=False)

    # 事故动作：缺封存章的乙班曲线，出证席打出合字头合格证 合-02
    r = post_he_cert(client, auth, world, code="合-02")

    # 甲路径：未齐套必须拒写（400 政策拒写或 409 闸争用），口径必须是封存拓印齐套
    assert r.status_code in (400, 409), r.text
    detail = r.json().get("detail", "")
    assert "封存" in detail, detail
    assert ("拓印" in detail or "齐套" in detail or "缺封存章" in detail), detail

    # 落库边界可断言：正式区不得增行
    conn = raw_db()
    try:
        tables = {row[0] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        assert "curve_seal_rubbings" in tables, "封存拓印簿表缺失"
        he02_formal = conn.execute(
            "SELECT COUNT(*) AS n FROM cohesion_checks "
            "WHERE check_code=? AND is_formal=1",
            ("合-02",),
        ).fetchone()["n"]
        assert he02_formal == 0, "缺封存章却插入了正式抱合合格证 合-02"
        assert conn.execute("SELECT COUNT(*) AS n FROM cohesion_checks").fetchone()["n"] == 0
        rubbings = conn.execute(
            "SELECT COUNT(*) AS n FROM curve_seal_rubbings WHERE curve_id=?",
            (world["curve_id"],),
        ).fetchone()["n"]
        assert rubbings == 0, "缺章曲线不应存在封存拓印记录"
        holders = conn.execute(
            "SELECT lock_name FROM mutex_holders WHERE lock_name=?", (GATE_NAME,)
        ).fetchall()
        assert holders == [] or all(h["lock_name"] == GATE_NAME for h in holders)
    finally:
        conn.close()

    # 日志必须另抄事故口径与锁名（禁止只改角标）
    journal = client.get("/api/journal?limit=200", headers=auth).json()
    blob = json.dumps(journal, ensure_ascii=False)
    assert INCIDENT in blob, "当班日志/事件账缺少事故原文「缺封存章却出合-02」"
    assert GATE_NAME in blob, "当班日志/事件账缺少锁名「抱合出证闸」"


def test_f02_a_gate_issues_he02_only_after_today_rubbings_complete(client, auth):
    """齐套（封存章 + 西检台核验拓印，绑定本班本釜当日）后，甲路径单事务写入正式区。"""
    world = build_yiban_world(client, auth, sealed=True)

    west = client.post(
        f"/api/curves/{world['curve_id']}/rubbings",
        headers=auth,
        json={
            "stamp_role": "西检台核验章",
            "shift_code": SHIFT_CODE,
            "shift_day": SHIFT_DAY,
            "note": "西检台核验封存拓印齐套",
        },
    )
    assert west.status_code == 200, west.text
    assert west.json()["stamp_role"] == "西检台核验章"

    r = post_he_cert(client, auth, world, code="合-02")
    assert r.status_code == 200, r.text
    cert = r.json()
    assert cert["check_code"] == "合-02"
    assert cert["is_formal"] == 1 and cert["is_shadow"] == 0 and cert["qualified"] == 1
    assert cert.get("shift_code") == SHIFT_CODE
    assert cert.get("shift_day") == SHIFT_DAY
    assert cert.get("gate_lock") == GATE_NAME

    conn = raw_db()
    try:
        chk = conn.execute(
            "SELECT * FROM cohesion_checks WHERE check_code='合-02'"
        ).fetchone()
        assert chk is not None
        # 合字头检证必须绑定本班曲线戳（外键指向当日封存曲线）
        assert chk["curve_id"] == world["curve_id"]
        assert chk["gate_lock"] == GATE_NAME

        rubs = conn.execute(
            "SELECT * FROM curve_seal_rubbings WHERE curve_id=?",
            (world["curve_id"],),
        ).fetchall()
        roles = {r["stamp_role"] for r in rubs}
        assert "曲线封存章" in roles and "西检台核验章" in roles
        # 封存拓印与检证号不得互相顶替主键/业务号：
        # 拓印走自己的表主键 id 与拓印号 stamp_code（TY/TYX 前缀），
        # 合证走 cohesion_checks.id 与检证号 check_code（合- 前缀），
        # 二者仅通过 curve_id 外键绑定到同一条本班曲线戳。
        assert chk["check_code"].startswith("合-")
        assert all(r["stamp_code"].startswith(("TY-", "TYX-")) for r in rubs)
        assert all(r["stamp_code"] != chk["check_code"] for r in rubs)
        assert all(r["curve_id"] == chk["curve_id"] for r in rubs)
        # 正式区只有这一笔合证
        assert conn.execute(
            "SELECT COUNT(*) AS n FROM cohesion_checks WHERE is_formal=1"
        ).fetchone()["n"] == 1
        traces = conn.execute(
            "SELECT outcome FROM mutex_traces WHERE lock_name=?", (GATE_NAME,)
        ).fetchall()
        assert any(t["outcome"] == "won" for t in traces), "抱合出证闸缺少 won 痕迹"
    finally:
        conn.close()

    mutex_state = client.get("/api/mutex", headers=auth).json()
    assert any(t["lock_name"] == GATE_NAME for t in mutex_state["traces"])


def test_f02_a_reject_borrowed_yesterday_rubbing(client, auth):
    """出证席只认本釜当日拓印簿：拿昨日拓印给今日曲线出合证必须红。"""
    # 昨日乙班的合-02 已在昨日簿
    w_y = build_yiban_world(
        client, auth, sealed=True, seal_day=YESTERDAY,
        curve_code="纤-乙-昨", session_code="煮-乙-昨", spool_code="筒-乙-昨",
    )
    r_y = post_he_cert(client, auth, w_y, code="合-02", day=YESTERDAY)
    assert r_y.status_code == 200, r_y.text

    # 今日曲线却挂着昨日日期的封存拓印（借昨日拓印），用全新合证号也必须拒
    w_borrow = build_yiban_world(
        client, auth, sealed=True, seal_day=YESTERDAY,
        curve_code="纤-乙-借", session_code="煮-乙-借", spool_code="筒-乙-借",
    )
    r = post_he_cert(client, auth, w_borrow, code="合-09", day=SHIFT_DAY)
    assert r.status_code in (400, 409), r.text
    detail = r.json().get("detail", "")
    assert "拓印" in detail and ("昨日" in detail or "当日" in detail), detail

    conn = raw_db()
    try:
        assert conn.execute(
            "SELECT COUNT(*) AS n FROM cohesion_checks WHERE curve_id=?",
            (w_borrow["curve_id"],),
        ).fetchone()["n"] == 0, "借昨日拓印仍写入了今日合证"
        assert conn.execute(
            "SELECT COUNT(*) AS n FROM cohesion_checks WHERE is_formal=1"
        ).fetchone()["n"] == 1, "正式区应只有昨日那笔合-02"
    finally:
        conn.close()


def test_f02_a_he_cert_number_must_not_copy_yesterday_book(client, auth):
    """合证号禁抄昨日簿：今日齐套曲线不得复用昨日已发的合-02 号。"""
    w_y = build_yiban_world(
        client, auth, sealed=True, seal_day=YESTERDAY,
        curve_code="纤-乙-簿昨", session_code="煮-乙-簿昨", spool_code="筒-乙-簿昨",
    )
    assert post_he_cert(client, auth, w_y, code="合-02", day=YESTERDAY).status_code == 200

    w_today = build_yiban_world(
        client, auth, sealed=True, seal_day=SHIFT_DAY,
        curve_code="纤-乙-簿今", session_code="煮-乙-簿今", spool_code="筒-乙-簿今",
    )
    copied = post_he_cert(client, auth, w_today, code="合-02", day=SHIFT_DAY)
    assert copied.status_code in (400, 409), copied.text
    detail = copied.json().get("detail", "")
    assert "昨日" in detail and ("簿" in detail or "号" in detail), detail

    # 今日新号合-03 合规放行
    fresh = post_he_cert(client, auth, w_today, code="合-03", day=SHIFT_DAY)
    assert fresh.status_code == 200, fresh.text

    conn = raw_db()
    try:
        codes = [r["check_code"] for r in conn.execute(
            "SELECT check_code FROM cohesion_checks ORDER BY id")]
        assert codes.count("合-02") == 1 and "合-03" in codes
    finally:
        conn.close()


def test_f02_a_viewer_cannot_pass_gate(client):
    """只读巡台账号不得写出证（登录栈与角色闸保持原部署）。"""
    r = client.post("/api/login", json={"login_name": "viewer", "password": "silk-demo"})
    assert r.status_code == 200
    viewer_auth = {"Authorization": "Bearer " + r.json()["token"]}
    # 写角色校验在进服务前拦截，403 且不会触碰落库边界
    r = client.post(
        "/api/cohesion-checks", headers=viewer_auth,
        json={
            "check_code": "合-02", "spool_id": 1, "curve_id": 1,
            "cohesion_n": 28.6, "cut_mm": 0.5, "as_shadow": False,
            "shift_code": SHIFT_CODE, "shift_day": SHIFT_DAY,
        },
    )
    assert r.status_code == 403
