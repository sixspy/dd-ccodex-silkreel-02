"""silkreel-02 · 失败测乙：丝绞发运页把「缺封存章」映成可出证假绿。

与甲文件 tests/sr_f02_denier_gate.py 分栏：
- 甲断言写口落库边界（缺章不得插入正式抱合合格证）；
- 乙断言读模型/丝绞发运页的出证判定（缺章不得被映射成「可出证」绿灯，
  影子检证不得被丝绞台账列表抬成正式）。

写口假绿与对账假绿不得同构：本文件只钉读侧投影 /api/skein-shipping-board
与 skein.html + app.js 的独立「出证核验栏」，不复用甲的事务断言。
"""
from __future__ import annotations

import os
import sqlite3
from datetime import datetime, timezone

INCIDENT = "缺封存章却出合-02"
GATE_NAME = "抱合出证闸"
SHIFT_CODE = "乙班"
SHIFT_DAY = "2026-12-04"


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
    client, auth, *, sealed=True, seal_day=SHIFT_DAY,
    curve_code="纤-乙-幻影", session_code="煮-乙-幻影", spool_code="筒-乙-幻影",
):
    link_stubs(client, auth)
    sess = client.post(
        "/api/cook-sessions", headers=auth,
        json={"session_code": session_code, "batch_id": 2, "bath_lane": "乙列",
              "target_cycles": 3, "note": "sr_f02 mirage"},
    )
    assert sess.status_code == 200, sess.text
    session_id = sess.json()["id"]
    assert client.post(f"/api/cook-sessions/{session_id}/close", headers=auth).status_code == 200
    curve = client.post(
        "/api/curves", headers=auth,
        json={"curve_code": curve_code, "session_id": session_id,
              "spindle_lane": "乙列", "as_shadow": False},
    )
    assert curve.status_code == 200, curve.text
    curve_id = curve.json()["id"]
    for den, ten in ((21.0, 3.2), (21.5, 3.1), (21.3, 3.0)):
        assert client.post(
            f"/api/curves/{curve_id}/points", headers=auth,
            json={"denier": den, "tension_cn": ten, "use_stub": False},
        ).status_code == 200
    if sealed:
        r = client.post(
            f"/api/curves/{curve_id}/seal", headers=auth,
            json={"shift_code": SHIFT_CODE, "shift_day": seal_day},
        )
        assert r.status_code == 200, r.text
    spool = client.post(
        "/api/spools", headers=auth,
        json={"spool_code": spool_code, "session_id": session_id, "curve_id": curve_id,
              "gross_g": 520.0, "tare_g": 45.0, "length_m": 3200.0},
    )
    assert spool.status_code == 200, spool.text
    return {"session_id": session_id, "curve_id": curve_id, "spool_id": spool.json()["id"]}


def raw_db() -> sqlite3.Connection:
    conn = sqlite3.connect(os.environ["SILKREEL_DB"])
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def seed_historical_bogus_he02(world):
    """把当班日志里发现的事故行落进夹具库：缺封存章曲线却已有正式合-02。

    这是事故现场的历史账（旧部署写口失控留下的行），读侧投影必须把它判红，
    而不是让丝绞发运页把它映成可出证假绿。
    """
    now = datetime.now(timezone.utc).isoformat()
    conn = raw_db()
    try:
        conn.execute(
            """INSERT INTO cohesion_checks(
                 check_code, spool_id, curve_id, cohesion_n, cut_mm,
                 qualified, is_formal, is_shadow, cert_grade, operator,
                 checked_at, shift_code, shift_day, gate_lock)
               VALUES ('合-02', ?, ?, 28.6, 0.50, 1, 1, 0, '合格', 'reeler', ?, ?, ?, ?)""",
            (world["spool_id"], world["curve_id"], now, SHIFT_CODE, SHIFT_DAY, GATE_NAME),
        )
        conn.commit()
    finally:
        conn.close()


def board_row(board: dict, code: str) -> dict:
    for row in board["rows"]:
        if row.get("check_code") == code:
            return row
    raise AssertionError(f"发运核验板缺少检证行 {code}: {board['rows']}")


# ---------------------------------------------------------------- 红灯复现

def test_f02_b_shipping_board_maps_missing_seal_to_red(client, auth):
    """乙核心：缺章的合-02 在发运核验投影中必须是红灯「拦截·缺封存章」。"""
    world = build_yiban_world(client, auth, sealed=False)
    seed_historical_bogus_he02(world)

    r = client.get(
        "/api/skein-shipping-board", headers=auth,
        params={"shift_code": SHIFT_CODE, "shift_day": SHIFT_DAY},
    )
    assert r.status_code == 200, r.text  # 基线无此读模型 → 404 红
    board = r.json()
    assert board["gate"] == GATE_NAME

    he02 = board_row(board, "合-02")
    assert he02["shipping_cert_green"] is False, he02
    assert he02["formal"] is True  # 历史行本身是正式号，但缺章不得判可出证
    blob = f"{he02['verdict']} {he02['reason']} {he02.get('cert_state','')}"
    assert "缺封存章" in blob or "拓印" in blob, he02
    assert "可出证" not in he02["verdict"], he02

    # 全板不得把任何缺章行映成绿灯
    for row in board["rows"]:
        if row.get("check_code") == "合-02":
            assert row["shipping_cert_green"] is False


def test_f02_b_shadow_check_cannot_be_elevated_into_skein_ledger(client, auth):
    """对账假绿：影子检证合格也不得经丝绞台账入库被列表抬成正式。"""
    world = build_yiban_world(client, auth, sealed=True)

    shadow = client.post(
        "/api/cohesion-checks", headers=auth,
        json={
            "check_code": "抱-影-02",
            "spool_id": world["spool_id"],
            "curve_id": world["curve_id"],
            "cohesion_n": 28.5,
            "cut_mm": 0.55,
            "as_shadow": True,
            "shift_code": SHIFT_CODE,
            "shift_day": SHIFT_DAY,
        },
    )
    assert shadow.status_code == 200, shadow.text
    assert shadow.json()["is_shadow"] == 1

    lot = client.post(
        "/api/skein-lots", headers=auth,
        json={
            "lot_code": "绞-影-02",
            "check_id": shadow.json()["id"],
            "gross_kg": 12.5,
            "net_kg": 12.0,
            "remaining_m": 3000.0,
            "warehouse_slot": "南缫-01-上",
        },
    )
    # 基线 store_skein 只看 qualified → 影子检证会入库（200，假绿）；修复后必须 400
    assert lot.status_code == 400, lot.text
    assert "影子" in lot.json()["detail"] or "正式" in lot.json()["detail"]

    conn = raw_db()
    try:
        assert conn.execute("SELECT COUNT(*) AS n FROM skein_lots").fetchone()["n"] == 0
    finally:
        conn.close()

    board = client.get("/api/skein-shipping-board", headers=auth).json()
    srow = board_row(board, "抱-影-02")
    assert srow["shipping_cert_green"] is False
    assert "影子" in srow["verdict"] or "影子" in srow["reason"]


def test_f02_b_green_only_for_formal_complete_qualified_cert(client, auth):
    """对照栏：齐套当日拓印 + 正式 + 合格的合证才允许绿灯「可出证」。"""
    world = build_yiban_world(client, auth, sealed=True)
    west = client.post(
        f"/api/curves/{world['curve_id']}/rubbings", headers=auth,
        json={"stamp_role": "西检台核验章", "shift_code": SHIFT_CODE, "shift_day": SHIFT_DAY},
    )
    assert west.status_code == 200, west.text
    cert = client.post(
        "/api/cohesion-checks", headers=auth,
        json={
            "check_code": "合-03", "spool_id": world["spool_id"], "curve_id": world["curve_id"],
            "cohesion_n": 28.8, "cut_mm": 0.5, "as_shadow": False,
            "shift_code": SHIFT_CODE, "shift_day": SHIFT_DAY,
        },
    )
    assert cert.status_code == 200, cert.text

    board = client.get(
        "/api/skein-shipping-board", headers=auth,
        params={"shift_code": SHIFT_CODE, "shift_day": SHIFT_DAY},
    ).json()
    row = board_row(board, "合-03")
    assert row["shipping_cert_green"] is True, row
    assert row["verdict"] == "可出证", row


def test_f02_b_skein_page_has_separate_cert_gate_column(client):
    """丝绞发运页必须有独立于「在库丝绞」表的出证核验栏（分栏，禁只改角标）。"""
    html = client.get("/skein.html").text
    js = client.get("/assets/app.js").text
    css = client.get("/assets/app.css").text

    # 两个独立容器：台账列表 + 出证核验栏
    assert 'id="lot-list"' in html
    assert 'id="cert-gate-list"' in html
    assert "出证核验" in html and "抱合出证闸" in html

    # 页面消费读模型并按服务端判定着色，而不是前端自行把缺章猜成绿
    assert "/api/skein-shipping-board" in js
    assert "shipping_cert_green" in js
    assert "cert-gate-list" in js
    assert "缺封存章" in js
    assert "可出证" in js
    assert "gate-red" in css and "gate-green" in css

    # 甲侧写口口径不得被抄进乙页当成同一套逻辑（两栏不同构）
    assert "curve_seal_rubbings" not in js  # 前端只认投影字段，不直连拓印表
