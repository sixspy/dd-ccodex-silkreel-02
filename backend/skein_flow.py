"""丝绞入库与丝绞发运核验读模型。"""
from __future__ import annotations

from datetime import datetime

from backend import denier_seal_flow, mutex, store
from backend.policy import PolicyError, SR_F02_GATE


def list_lots(conn) -> list[dict]:
    return store.fetchall(
        conn,
        """
        SELECT l.*, ch.check_code, ch.cert_grade, ch.qualified, ch.is_formal, ch.is_shadow
        FROM skein_lots l
        JOIN cohesion_checks ch ON ch.id=l.check_id
        ORDER BY l.id DESC
        """,
    )


def get_lot(conn, lot_id: int) -> dict | None:
    return store.fetchone(conn, "SELECT * FROM skein_lots WHERE id=?", (lot_id,))


def store_skein(
    conn,
    *,
    lot_code: str,
    check_id: int,
    gross_kg: float,
    net_kg: float,
    remaining_m: float,
    warehouse_slot: str,
    actor: str,
) -> dict:
    check = store.fetchone(conn, "SELECT * FROM cohesion_checks WHERE id=?", (check_id,))
    if not check:
        raise LookupError("抱合检不存在")
    # silkreel-02 对账假绿闸：影子/非正式检证不得被丝绞台账列表抬成正式入库。
    if check.get("is_shadow") or not check.get("is_formal"):
        raise PolicyError("影子检证不得入库：丝绞台账只认抱合出证闸放行的正式合证")
    if not check.get("qualified"):
        raise PolicyError("抱合检未合格，禁止入库")
    if gross_kg < net_kg:
        raise PolicyError("净重不能大于毛重")
    now = datetime.now().isoformat()
    conn.execute(
        """INSERT INTO skein_lots(
             lot_code, check_id, gross_kg, net_kg, remaining_m,
             warehouse_slot, status, stored_at, operator)
           VALUES (?,?,?,?,?,?, '在库', ?, ?)""",
        (lot_code, check_id, gross_kg, net_kg, remaining_m, warehouse_slot, now, actor),
    )
    lid = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
    store.write_journal(
        conn,
        actor,
        "skein.store",
        f"lot:{lid}",
        {"lot_code": lot_code, "slot": warehouse_slot, "remaining_m": remaining_m,
         "check_code": check.get("check_code", "")},
    )
    conn.commit()
    return get_lot(conn, lid)


def lot_board(conn) -> dict:
    rows = list_lots(conn)
    in_stock = sum(1 for r in rows if r["status"] == "在库")
    return {"in_stock": in_stock, "total": len(rows), "rows": rows[:40]}


def shipping_readiness_board(
    conn, *, shift_code: str = denier_seal_flow.DEFAULT_SHIFT_CODE, shift_day: str | None = None
) -> dict:
    """丝绞发运页「出证核验栏」读模型（乙侧分栏，与写口事务不同构）。

    把每条抱合检/合证请求投影成发运台判定：
    - 影子检 → 红：影子检证不得被丝绞列表抬成正式；
    - 正式号但封存拓印不齐/缺章/借昨日 → 红：缺章不得映成可出证假绿；
    - 正式 + 当日本班齐套拓印 + 合格 → 绿：可出证。
    页面只渲染本投影的 verdict/shipping_cert_green，不自行猜测。
    """
    day = shift_day or datetime.now().date().isoformat()
    checks = store.fetchall(
        conn,
        """
        SELECT ch.*, sp.spool_code, c.curve_code, c.session_id,
               c.sealed AS curve_sealed, c.is_shadow AS curve_shadow,
               c.seal_token AS curve_seal_token, s.session_code
        FROM cohesion_checks ch
        JOIN bobbin_spools sp ON sp.id=ch.spool_id
        JOIN denier_curves c ON c.id=ch.curve_id
        JOIN cook_sessions s ON s.id=c.session_id
        ORDER BY ch.id DESC
        """,
    )
    rows: list[dict] = []
    for ch in checks:
        row_day = (ch.get("shift_day") or "").strip() or day
        row_shift = ch.get("shift_code") or shift_code
        curve_view = {
            "id": ch["curve_id"],
            "session_id": ch["session_id"],
            "sealed": ch["curve_sealed"],
            "is_shadow": ch["curve_shadow"],
            "seal_token": ch["curve_seal_token"],
        }
        base = {
            "check_id": ch["id"],
            "check_code": ch["check_code"],
            "spool_code": ch.get("spool_code"),
            "curve_code": ch.get("curve_code"),
            "session_code": ch.get("session_code"),
            "shift_code": row_shift,
            "shift_day": row_day,
            "formal": bool(ch["is_formal"]) and not ch["is_shadow"],
            "is_shadow": bool(ch["is_shadow"]),
            "qualified": bool(ch["qualified"]),
            "cert_grade": ch.get("cert_grade") or "",
            "gate_lock": ch.get("gate_lock") or "",
        }
        if ch["is_shadow"] or not ch["is_formal"]:
            base.update({
                "cert_state": "影子检证",
                "shipping_cert_green": False,
                "verdict": "拦截·影子检证不得抬正",
                "reason": "影子/试车检证不持正式合证，丝绞发运列表不得将其映为可出证",
            })
            rows.append(base)
            continue
        completeness = denier_seal_flow.seal_completeness(
            conn, curve_view, shift_code=row_shift, shift_day=row_day
        )
        if not completeness["complete"]:
            base.update({
                "cert_state": completeness["state"],
                "shipping_cert_green": False,
                "verdict": "拦截·缺封存章",
                "reason": "；".join(completeness["reasons"]),
            })
        elif not ch["qualified"]:
            base.update({
                "cert_state": "抱合未合格",
                "shipping_cert_green": False,
                "verdict": "拦截·抱合切断不达标",
                "reason": "抱合力/切断口距未达定级阈值，不得出合证",
            })
        else:
            base.update({
                "cert_state": "拓印齐套",
                "shipping_cert_green": True,
                "verdict": "可出证",
                "reason": f"本釜当日 {row_shift}/{row_day} 封存拓印齐套，"
                          f"合证 {ch['check_code']} 绑定本班曲线戳",
            })
        rows.append(base)

    return {
        "gate": mutex.GATE_NAME if hasattr(mutex, "GATE_NAME") else SR_F02_GATE,
        "case": "silkreel-02",
        "incident": "缺封存章却出合-02",
        "shift_code": shift_code,
        "shift_day": day,
        "rows": rows,
    }
