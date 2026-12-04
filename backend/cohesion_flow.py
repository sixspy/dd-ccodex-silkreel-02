"""抱合与切断检。

silkreel-02 择路甲（单事务出证闸）：
正式合字头检证的唯一写口是 ``issue_he_cert`` —— 先原子认领全局互斥闸
「抱合出证闸」，再在同一个 BEGIN IMMEDIATE 事务内完成「封存拓印齐套核验 +
合证号簿校验 + 合格证写入 + 流水账」。未齐套/借昨日拓印/抄昨日合证号时
事务回滚，正式区 cohesion_checks 不增行，拒写另落 sr_f02.gate_block 日志。

影子检（as_shadow=True）仍是试车记录，is_formal=0/is_shadow=1，
不经过出证闸，也永远不得被丝绞台账抬成正式。
"""
from __future__ import annotations

from datetime import datetime

from backend import denier_seal_flow, mutex, store
from backend.policy import PolicyError, SR_F02_CASE_ID, SR_F02_INCIDENT
from backend.silk_rules import cohesion_qualified, grade_from_denier

HE_CERT_PREFIX = "合-"


def list_checks(conn) -> list[dict]:
    return store.fetchall(
        conn,
        """
        SELECT ch.*, sp.spool_code, c.curve_code, c.avg_denier, c.cv_pct, c.sealed
        FROM cohesion_checks ch
        JOIN bobbin_spools sp ON sp.id=ch.spool_id
        JOIN denier_curves c ON c.id=ch.curve_id
        ORDER BY ch.id DESC
        """,
    )


def get_check(conn, check_id: int) -> dict | None:
    return store.fetchone(conn, "SELECT * FROM cohesion_checks WHERE id=?", (check_id,))


def _today_shift_day() -> str:
    return datetime.now().date().isoformat()


def _check_he_cert_book(conn, check_code: str, shift_day: str) -> None:
    """合字头检证号簿：合证号禁抄昨日簿；当日同号亦不得重复出证。"""
    if not check_code.startswith(HE_CERT_PREFIX):
        return
    rows = store.fetchall(
        conn,
        "SELECT check_code, shift_day FROM cohesion_checks "
        "WHERE check_code=? AND is_formal=1",
        (check_code,),
    )
    for row in rows:
        old_day = (row.get("shift_day") or "").strip()
        if old_day and old_day != shift_day:
            raise PolicyError(
                f"合证号 {check_code} 已在 {old_day} 昨日簿登记，合证号禁抄昨日簿；"
                f"须按 {shift_day} 本班当日拓印簿顺序取新号"
            )
        raise PolicyError(f"合证号 {check_code} 在 {shift_day} 当班簿已使用，禁止重复出证")


def _audit_gate_block(
    conn,
    *,
    actor: str,
    check_code: str,
    shift_code: str,
    shift_day: str,
    reason: Exception | str,
) -> None:
    """闸口拒写留痕：独立短事务落事件账，事故原文与闸名逐字可检索。"""
    store.write_journal(
        conn,
        actor,
        "sr_f02.gate_block",
        f"cert:{check_code}",
        {
            "case": SR_F02_CASE_ID,
            "incident": SR_F02_INCIDENT,
            "gate": mutex.GATE_NAME,
            "check_code": check_code,
            "shift_code": shift_code,
            "shift_day": shift_day,
            "outcome": "blocked",
            "reason": str(reason),
        },
    )
    conn.commit()


def issue_he_cert(
    conn,
    *,
    check_code: str,
    spool_id: int,
    curve_id: int,
    cohesion_n: float,
    cut_mm: float,
    shift_code: str = denier_seal_flow.DEFAULT_SHIFT_CODE,
    shift_day: str | None = None,
    actor: str,
) -> dict:
    """甲路径唯一正式出证写口（抱合出证闸 + 单事务齐套核验与写入）。"""
    day = shift_day or _today_shift_day()

    # 1) 全局闸原子认领：并发双请求在此一胜一败；败者 409 并留 lost 痕迹。
    #    claim_gate 自带提交，且其内部 BEGIN IMMEDIATE 使认领在多连接下串行。
    claim = mutex.claim_gate(conn, actor, mutex.GATE_NAME)
    try:
        cid: int | None = None
        # 2) 核验 + 写入同一事务：任一核验失败即回滚，正式区不增行。
        with store.immediate_transaction(conn):
            spool = store.fetchone(
                conn, "SELECT * FROM bobbin_spools WHERE id=?", (spool_id,)
            )
            if not spool:
                raise LookupError("筒管不存在")
            curve = store.fetchone(
                conn, "SELECT * FROM denier_curves WHERE id=?", (curve_id,)
            )
            if not curve:
                raise LookupError("纤度曲线不存在")
            if spool.get("curve_id") and spool["curve_id"] != curve_id:
                raise PolicyError("筒管已绑其它曲线")
            if curve.get("is_shadow"):
                raise PolicyError("影子曲线不得出具合字头正式抱合合格证")

            # 3) 封存拓印齐套核验：本釜(session)、本班(shift)、当日(day) 拓印簿。
            denier_seal_flow.require_seal_set_complete(
                conn, curve, shift_code=shift_code, shift_day=day
            )

            # 4) 合证号簿校验：禁抄昨日簿、当日不重号。
            _check_he_cert_book(conn, check_code, day)

            grade = grade_from_denier(curve["avg_denier"], curve["cv_pct"])
            qualified = 1 if cohesion_qualified(cohesion_n, cut_mm, grade) else 0
            now = datetime.now().isoformat()
            cur = conn.execute(
                """INSERT INTO cohesion_checks(
                     check_code, spool_id, curve_id, cohesion_n, cut_mm,
                     qualified, is_formal, is_shadow, cert_grade, operator, checked_at,
                     shift_code, shift_day, gate_lock)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    check_code,
                    spool_id,
                    curve_id,
                    cohesion_n,
                    cut_mm,
                    qualified,
                    1,
                    0,
                    grade,
                    actor,
                    now,
                    shift_code,
                    day,
                    mutex.GATE_NAME,
                ),
            )
            cid = int(cur.lastrowid)
            if not spool.get("curve_id"):
                conn.execute(
                    "UPDATE bobbin_spools SET curve_id=? WHERE id=?",
                    (curve_id, spool_id),
                )
            store.write_journal(
                conn,
                actor,
                "cohesion.gate_issue",
                f"check:{cid}",
                {
                    "case": SR_F02_CASE_ID,
                    "incident": SR_F02_INCIDENT,
                    "gate": mutex.GATE_NAME,
                    "check_code": check_code,
                    "qualified": qualified,
                    "grade": grade,
                    "shift_code": shift_code,
                    "shift_day": day,
                    "curve_id": curve_id,
                    "rubbing_bound": True,
                },
            )
        return get_check(conn, cid)
    except Exception as exc:
        # 事务已回滚；拒写审计单独落账（含事故原文与闸名，供当班日志检索）。
        try:
            _audit_gate_block(
                conn,
                actor=actor,
                check_code=check_code,
                shift_code=shift_code,
                shift_day=day,
                reason=exc,
            )
        except Exception:
            pass
        raise
    finally:
        try:
            mutex.release_gate(
                conn, actor, mutex.GATE_NAME, lease_token=claim.get("lease_token")
            )
        except Exception:
            pass


def record_check(
    conn,
    *,
    check_code: str,
    spool_id: int,
    curve_id: int,
    cohesion_n: float,
    cut_mm: float,
    as_shadow: bool,
    actor: str,
    shift_code: str = denier_seal_flow.DEFAULT_SHIFT_CODE,
    shift_day: str | None = None,
) -> dict:
    """API 入口：正式检一律走甲路径出证闸；影子检保留试车记录路径。"""
    if not as_shadow:
        return issue_he_cert(
            conn,
            check_code=check_code,
            spool_id=spool_id,
            curve_id=curve_id,
            cohesion_n=cohesion_n,
            cut_mm=cut_mm,
            shift_code=shift_code,
            shift_day=shift_day,
            actor=actor,
        )

    # 影子检：不核验封存、不占出证闸、不写正式区语义（is_formal=0/is_shadow=1）。
    spool = store.fetchone(conn, "SELECT * FROM bobbin_spools WHERE id=?", (spool_id,))
    if not spool:
        raise LookupError("筒管不存在")
    curve = store.fetchone(conn, "SELECT * FROM denier_curves WHERE id=?", (curve_id,))
    if not curve:
        raise LookupError("纤度曲线不存在")
    if spool.get("curve_id") and spool["curve_id"] != curve_id:
        raise PolicyError("筒管已绑其它曲线")
    grade = grade_from_denier(curve["avg_denier"], curve["cv_pct"])
    qualified = 1 if cohesion_qualified(cohesion_n, cut_mm, grade) else 0
    day = shift_day or _today_shift_day()
    now = datetime.now().isoformat()
    conn.execute(
        """INSERT INTO cohesion_checks(
             check_code, spool_id, curve_id, cohesion_n, cut_mm,
             qualified, is_formal, is_shadow, cert_grade, operator, checked_at,
             shift_code, shift_day, gate_lock)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            check_code,
            spool_id,
            curve_id,
            cohesion_n,
            cut_mm,
            qualified,
            0,
            1,
            grade,
            actor,
            now,
            shift_code,
            day,
            "",
        ),
    )
    cid = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
    if not spool.get("curve_id"):
        conn.execute(
            "UPDATE bobbin_spools SET curve_id=? WHERE id=?",
            (curve_id, spool_id),
        )
    store.write_journal(
        conn,
        actor,
        "cohesion.shadow_check",
        f"check:{cid}",
        {"qualified": qualified, "formal": 0, "grade": grade, "shift_day": day},
    )
    conn.commit()
    return get_check(conn, cid)


def check_board(conn) -> dict:
    rows = list_checks(conn)
    formal_ok = sum(1 for r in rows if r["is_formal"] and r["qualified"])
    return {"total": len(rows), "formal_ok": formal_ok, "rows": rows[:40]}
