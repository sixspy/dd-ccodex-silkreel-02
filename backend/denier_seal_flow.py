"""纤度曲线采样与封存。"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
import secrets

from backend import denier_stub, mutex, store
from backend.policy import PolicyError, assert_cook_closed
from backend.silk_rules import denier_stats, explain_grade, grade_from_denier

# silkreel-02 乙班口径：出证席只认本釜当日拓印簿。
DEFAULT_SHIFT_CODE = "乙班"
SEAL_STAMP_ROLE = "曲线封存章"        # 封存动作生成的必备拓印位
WEST_CHECK_STAMP_ROLE = "西检台核验章"  # 西检台齐套核验拓印位
REQUIRED_STAMP_ROLES = (SEAL_STAMP_ROLE,)


def today_shift_day() -> str:
    """班次日取本机日历日（夹具与测试显式传日，不依赖时钟）。"""
    return datetime.now().date().isoformat()


def list_curves(conn) -> list[dict]:
    return store.fetchall(
        conn,
        """
        SELECT c.*, s.session_code,
               (SELECT COUNT(*) FROM curve_seal_rubbings r WHERE r.curve_id=c.id) AS rubbing_count
        FROM denier_curves c
        JOIN cook_sessions s ON s.id=c.session_id
        ORDER BY c.id DESC
        """,
    )


def get_curve(conn, curve_id: int) -> dict | None:
    return store.fetchone(conn, "SELECT * FROM denier_curves WHERE id=?", (curve_id,))


def open_curve(
    conn,
    *,
    curve_code: str,
    session_id: int,
    spindle_lane: str,
    as_shadow: bool,
    actor: str,
) -> dict:
    session = store.fetchone(conn, "SELECT * FROM cook_sessions WHERE id=?", (session_id,))
    if not session:
        raise LookupError("煮茧场次不存在")
    if not as_shadow:
        assert_cook_closed(session)
    now = datetime.now(timezone.utc).isoformat()
    cur = conn.execute(
        """INSERT INTO denier_curves(
             curve_code, session_id, spindle_lane, avg_denier, cv_pct,
             sealed, is_shadow, status, operator, created_at)
           VALUES (?,?,?,0,0,0,?,?,?,?)""",
        (
            curve_code,
            session_id,
            spindle_lane,
            1 if as_shadow else 0,
            "影子" if as_shadow else "草稿",
            actor,
            now,
        ),
    )
    cid = cur.lastrowid
    store.write_journal(
        conn,
        actor,
        "denier.open",
        f"curve:{cid}",
        {"curve_code": curve_code, "shadow": as_shadow},
    )
    conn.commit()
    return get_curve(conn, cid)


def add_point(
    conn,
    curve_id: int,
    *,
    denier: float,
    tension_cn: float,
    use_stub: bool,
    actor: str,
) -> dict:
    curve = get_curve(conn, curve_id)
    if not curve:
        raise LookupError("曲线不存在")
    if curve.get("sealed"):
        raise PolicyError("曲线已封存，禁止加点")
    source = "人工"
    if use_stub:
        if not denier_stub.is_linked(conn):
            raise PolicyError("纤度仪空桩未接通，禁止伪联机写点")
        live = denier_stub.pull_live(conn)
        if live is None:
            raise PolicyError("纤度仪无实时读数")
        denier = float(live)
        source = "纤度仪"
    now = datetime.now(timezone.utc).isoformat()
    seq_row = store.fetchone(
        conn,
        "SELECT COALESCE(MAX(seq),0) AS mx FROM denier_points WHERE curve_id=?",
        (curve_id,),
    )
    seq = int(seq_row["mx"]) + 1
    conn.execute(
        """INSERT INTO denier_points(curve_id, seq, denier, tension_cn, source, captured_at)
           VALUES (?,?,?,?,?,?)""",
        (curve_id, seq, denier, tension_cn, source, now),
    )
    points = store.fetchall(
        conn, "SELECT denier FROM denier_points WHERE curve_id=?", (curve_id,)
    )
    avg, cv = denier_stats(p["denier"] for p in points)
    conn.execute(
        "UPDATE denier_curves SET avg_denier=?, cv_pct=? WHERE id=?",
        (avg, cv, curve_id),
    )
    store.write_journal(
        conn,
        actor,
        "denier.point",
        f"curve:{curve_id}",
        {"seq": seq, "denier": denier, "source": source},
    )
    conn.commit()
    return store.fetchone(
        conn,
        "SELECT * FROM denier_points WHERE curve_id=? AND seq=?",
        (curve_id, seq),
    )


def curve_points(conn, curve_id: int) -> list[dict]:
    return store.fetchall(
        conn,
        "SELECT * FROM denier_points WHERE curve_id=? ORDER BY seq",
        (curve_id,),
    )


def seal_curve(
    conn,
    curve_id: int,
    actor: str,
    *,
    shift_code: str = DEFAULT_SHIFT_CODE,
    shift_day: str | None = None,
) -> dict:
    curve = get_curve(conn, curve_id)
    if not curve:
        raise LookupError("曲线不存在")
    if curve.get("sealed"):
        raise PolicyError("曲线已封存")
    if curve.get("is_shadow"):
        raise PolicyError("影子曲线不得正式封存")
    session = store.fetchone(
        conn, "SELECT * FROM cook_sessions WHERE id=?", (curve["session_id"],)
    )
    assert_cook_closed(session)
    pts = curve_points(conn, curve_id)
    if len(pts) < 3:
        raise PolicyError("采样点不足，禁止封存")
    mutex.acquire(conn, f"denier_seal:{curve_id}", actor)
    now = datetime.now(timezone.utc).isoformat()
    seal_day = shift_day or today_shift_day()
    token = secrets.token_hex(10)
    grade = grade_from_denier(curve["avg_denier"], curve["cv_pct"])
    # 封存动作与「曲线封存章」拓印同一事务落账：封存戳即拓印簿首条记录。
    stamp_code = f"TY-{curve_id}-{token}"
    conn.execute(
        """UPDATE denier_curves
           SET sealed=1, seal_token=?, sealed_at=?, status=?, operator=?
           WHERE id=?""",
        (token, now, f"已封存·{grade}", actor, curve_id),
    )
    conn.execute(
        """INSERT INTO curve_seal_rubbings(
             curve_id, session_id, shift_code, seal_day, stamp_role, stamp_code,
             actor, rubbed_at, note)
           VALUES (?,?,?,?,?,?,?,?,?)""",
        (
            curve_id,
            curve["session_id"],
            shift_code or DEFAULT_SHIFT_CODE,
            seal_day,
            SEAL_STAMP_ROLE,
            stamp_code,
            actor,
            now,
            "纤度曲线封存动作生成封存拓印",
        ),
    )
    store.write_journal(
        conn,
        actor,
        "denier.seal",
        f"curve:{curve_id}",
        {
            "token": token,
            "stamp_code": stamp_code,
            "stamp_role": SEAL_STAMP_ROLE,
            "shift_code": shift_code or DEFAULT_SHIFT_CODE,
            "shift_day": seal_day,
            "explain": explain_grade(curve["avg_denier"], curve["cv_pct"]),
        },
    )
    conn.commit()
    mutex.release(conn, f"denier_seal:{curve_id}", actor)
    return get_curve(conn, curve_id)


def rubbing_book(conn, curve_id: int) -> list[dict]:
    return store.fetchall(
        conn,
        """
        SELECT * FROM curve_seal_rubbings
        WHERE curve_id=? ORDER BY id
        """,
        (curve_id,),
    )


def record_rubbing(
    conn,
    curve_id: int,
    *,
    stamp_role: str = WEST_CHECK_STAMP_ROLE,
    shift_code: str = DEFAULT_SHIFT_CODE,
    shift_day: str | None = None,
    stamp_code: str | None = None,
    actor: str,
    note: str = "",
) -> dict:
    """西检台/出证席登记封存拓印（拓印簿追加，不与检证号共用主键）。"""
    curve = get_curve(conn, curve_id)
    if not curve:
        raise LookupError("曲线不存在")
    if curve.get("is_shadow"):
        raise PolicyError("影子曲线不得登记正式封存拓印")
    if not curve.get("sealed"):
        raise PolicyError("纤度曲线尚未封存，缺封存章，禁止登记核验拓印")
    day = shift_day or today_shift_day()
    code = stamp_code or f"TYX-{curve_id}-{day}-{secrets.token_hex(4)}"
    now = datetime.now(timezone.utc).isoformat()
    try:
        cur = conn.execute(
            """INSERT INTO curve_seal_rubbings(
                 curve_id, session_id, shift_code, seal_day, stamp_role, stamp_code,
                 actor, rubbed_at, note)
               VALUES (?,?,?,?,?,?,?,?,?)""",
            (
                curve_id,
                curve["session_id"],
                shift_code or DEFAULT_SHIFT_CODE,
                day,
                stamp_role,
                code,
                actor,
                now,
                note,
            ),
        )
    except sqlite3.IntegrityError as exc:
        raise PolicyError(f"拓印登记重复（章位或拓印号冲突）：{exc}") from exc
    rid = cur.lastrowid
    store.write_journal(
        conn,
        actor,
        "denier.rubbing",
        f"rubbing:{rid}",
        {"curve_id": curve_id, "stamp_role": stamp_role, "stamp_code": code,
         "shift_code": shift_code, "shift_day": day},
    )
    conn.commit()
    return store.fetchone(conn, "SELECT * FROM curve_seal_rubbings WHERE id=?", (rid,))


def seal_completeness(conn, curve: dict, *, shift_code: str, shift_day: str) -> dict:
    """封存拓印齐套核验：有封存章拓印，且拓印属于本釜(session)、本班(shift)、当日(day)。

    出证席只认本釜当日拓印簿；昨日/异班拓印不得顶替。
    """
    rubs = rubbing_book(conn, curve["id"])
    reasons: list[str] = []
    state = "齐套"
    if curve.get("is_shadow"):
        return {
            "complete": False,
            "state": "影子曲线",
            "reasons": ["影子曲线不得出具合字头正式检证"],
            "rubbings": rubs,
        }
    if not curve.get("sealed") or not curve.get("seal_token"):
        state = "缺封存章"
        reasons.append("纤度曲线缺封存章（sealed=0 且无封存令牌）")
    mandatory = [r for r in rubs if r["stamp_role"] == SEAL_STAMP_ROLE]
    if not mandatory:
        if state == "齐套":
            state = "拓印不齐"
        reasons.append(f"封存拓印簿无「{SEAL_STAMP_ROLE}」记录，封存拓印未齐套")
    else:
        mismatched = [
            r
            for r in mandatory
            if r["session_id"] != curve["session_id"]
            or r["shift_code"] != shift_code
            or r["seal_day"] != shift_day
        ]
        if mismatched:
            state = "借昨日/异班拓印"
            reasons.append(
                f"封存拓印非本釜当日 {shift_code}/{shift_day} 拓印簿记录，"
                "禁借昨日拓印（出证席只认本釜当日拓印簿）"
            )
    return {"complete": not reasons, "state": state if reasons else "齐套",
            "reasons": reasons, "rubbings": rubs}


def require_seal_set_complete(conn, curve: dict, *, shift_code: str, shift_day: str) -> dict:
    status = seal_completeness(conn, curve, shift_code=shift_code, shift_day=shift_day)
    if not status["complete"]:
        raise PolicyError(
            "封存拓印未齐套，禁止出具抱合合格证：" + "；".join(status["reasons"])
        )
    return status


def seal_book_board(conn, *, shift_code: str = DEFAULT_SHIFT_CODE, shift_day: str | None = None) -> dict:
    day = shift_day or today_shift_day()
    rows = store.fetchall(
        conn,
        """
        SELECT r.*, c.curve_code, c.spindle_lane, c.sealed AS curve_sealed,
               s.session_code, s.bath_lane
        FROM curve_seal_rubbings r
        JOIN denier_curves c ON c.id=r.curve_id
        JOIN cook_sessions s ON s.id=r.session_id
        ORDER BY r.id DESC
        """,
    )
    curves = []
    for curve in list_curves(conn):
        status = seal_completeness(conn, curve, shift_code=shift_code, shift_day=day)
        curves.append(
            {
                "id": curve["id"],
                "curve_code": curve["curve_code"],
                "session_id": curve["session_id"],
                "sealed": curve["sealed"],
                "rubbing_count": curve.get("rubbing_count", 0),
                "complete": status["complete"],
                "state": status["state"],
                "reasons": status["reasons"],
            }
        )
    return {
        "shift_code": shift_code,
        "shift_day": day,
        "required_stamp_role": SEAL_STAMP_ROLE,
        "west_stamp_role": WEST_CHECK_STAMP_ROLE,
        "rows": rows,
        "curves": curves,
    }


def curve_board(conn) -> dict:
    rows = list_curves(conn)
    sealed = sum(1 for r in rows if r["sealed"])
    return {"total": len(rows), "sealed": sealed, "draft": len(rows) - sealed}