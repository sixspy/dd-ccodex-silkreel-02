"""缫丝写口互斥。"""
from __future__ import annotations

import secrets
import threading
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException

from backend import store

# silkreel-02：抱合出证唯一互斥闸名（全局单闸，不再按 curve_id 另起锁名）。
GATE_NAME = "抱合出证闸"

# 单进程部署（uvicorn 单 worker / TestClient / pytest / race 脚本同构）下的
# 进程内非阻塞闸：并发双请求在此原子定一胜一败，杜绝 DB 锁排队导致的释放后漏判。
# DB mutex_holders/mutex_traces 仍是可断言的持久边界与审计痕迹。
_PROCESS_GATE = threading.Lock()
_PROCESS_GATE_HOLDER: dict[str, str] = {"actor": ""}


def acquire(conn, lock_name: str, actor: str, ttl_seconds: int = 120) -> dict:
    now = datetime.now(timezone.utc)
    held = store.fetchone(conn, "SELECT * FROM mutex_holders WHERE lock_name=?", (lock_name,))
    if held and held["holder"] != actor:
        exp = held.get("expires_at")
        if exp and datetime.fromisoformat(exp) > now:
            conn.execute(
                "INSERT INTO mutex_traces(lock_name, actor, outcome, created_at) VALUES (?,?,?,?)",
                (lock_name, actor, "lost", now.isoformat()),
            )
            conn.commit()
            raise HTTPException(status_code=409, detail="互斥锁被占用")
    gen = (int(held["generation"]) + 1) if held else 1
    expires = (now + timedelta(seconds=ttl_seconds)).isoformat()
    conn.execute(
        """
        INSERT INTO mutex_holders(lock_name, holder, generation, expires_at)
        VALUES (?,?,?,?)
        ON CONFLICT(lock_name) DO UPDATE SET
          holder=excluded.holder,
          generation=excluded.generation,
          expires_at=excluded.expires_at
        """,
        (lock_name, actor, gen, expires),
    )
    conn.execute(
        "INSERT INTO mutex_traces(lock_name, actor, outcome, created_at) VALUES (?,?,?,?)",
        (lock_name, actor, "won", now.isoformat()),
    )
    conn.commit()
    return {"lock_name": lock_name, "holder": actor, "generation": gen, "expires_at": expires}


def _holder_active(held: dict | None, now: datetime) -> bool:
    if not held:
        return False
    exp = held.get("expires_at")
    return bool(exp) and datetime.fromisoformat(exp) > now


def _record_trace(conn, lock_name: str, actor: str, outcome: str, now: datetime) -> None:
    conn.execute(
        "INSERT INTO mutex_traces(lock_name, actor, outcome, created_at) VALUES (?,?,?,?)",
        (lock_name, actor, outcome, now.isoformat()),
    )
    conn.commit()


def _gate_busy(held: dict, actor: str) -> HTTPException:
    return HTTPException(
        status_code=409,
        detail=f"{GATE_NAME}被 {held['holder']} 工位占用：落败工位只记痕迹，"
               "不得继续写正式行（抱合出证闸双写双成已拦截）",
    )


def _release_process_gate() -> None:
    try:
        _PROCESS_GATE.release()
    except RuntimeError:
        pass
    _PROCESS_GATE_HOLDER["actor"] = ""


def claim_gate(conn, actor: str, lock_name: str = GATE_NAME, ttl_seconds: int = 120) -> dict:
    """抱合出证闸 try-lock 认领（互斥与 actor 工号无关，按租约区分每次请求）。

    同进程：进程级非阻塞锁先仲裁，并发双请求必然一胜一败，败者立即 409。
    持久层：DB 租约行 + won/lost 痕迹供落库边界断言与 /api/mutex 对账；
    读优先 + BEGIN IMMEDIATE 复核兜底跨进程/旧库竞争。
    """
    now = datetime.now(timezone.utc)
    proc_acquired = False
    if lock_name == GATE_NAME:
        if not _PROCESS_GATE.acquire(blocking=False):
            holder_name = _PROCESS_GATE_HOLDER.get("actor") or "另一出证工位"
            held = {"holder": holder_name}
            _record_trace(conn, lock_name, actor, "lost", now)
            raise _gate_busy(held, actor)
        proc_acquired = True
        _PROCESS_GATE_HOLDER["actor"] = actor

    lease_token = secrets.token_hex(12)
    expires = (now + timedelta(seconds=ttl_seconds)).isoformat()
    try:
        # 1) 快速 try-read：活跃持锁 → 记 lost 并拒绝（不开启阻塞事务）。
        held = store.fetchone(conn, "SELECT * FROM mutex_holders WHERE lock_name=?", (lock_name,))
        if _holder_active(held, now):
            _record_trace(conn, lock_name, actor, "lost", now)
            raise _gate_busy(held, actor)

        # 2) 原子认领：IMMEDIATE 串行化并发首认领，并在事务内复核一次。
        conn.execute("BEGIN IMMEDIATE")
        held = store.fetchone(conn, "SELECT * FROM mutex_holders WHERE lock_name=?", (lock_name,))
        if _holder_active(held, now):
            _record_trace(conn, lock_name, actor, "lost", now)
            raise _gate_busy(held, actor)
        gen = (int(held["generation"]) + 1) if held else 1
        conn.execute(
            """
            INSERT INTO mutex_holders(lock_name, holder, generation, expires_at, lease_token)
            VALUES (?,?,?,?,?)
            ON CONFLICT(lock_name) DO UPDATE SET
              holder=excluded.holder,
              generation=excluded.generation,
              expires_at=excluded.expires_at,
              lease_token=excluded.lease_token
            """,
            (lock_name, actor, gen, expires, lease_token),
        )
        conn.execute(
            "INSERT INTO mutex_traces(lock_name, actor, outcome, created_at) VALUES (?,?,?,?)",
            (lock_name, actor, "won", now.isoformat()),
        )
        conn.commit()
        return {
            "lock_name": lock_name,
            "holder": actor,
            "generation": gen,
            "expires_at": expires,
            "lease_token": lease_token,
        }
    except HTTPException:
        if proc_acquired:
            _release_process_gate()
        raise
    except Exception:
        conn.rollback()
        if proc_acquired:
            _release_process_gate()
        raise


def release_gate(
    conn,
    actor: str,
    lock_name: str = GATE_NAME,
    lease_token: str | None = None,
) -> dict:
    """释放本次租约：带 lease_token 时只删匹配租约，避免删掉后来者的闸；
    同时释放进程内非阻塞闸。"""
    held = store.fetchone(conn, "SELECT * FROM mutex_holders WHERE lock_name=?", (lock_name,))
    if held:
        if lease_token:
            if held.get("lease_token") and held["lease_token"] != lease_token:
                if lock_name == GATE_NAME:
                    _release_process_gate()
                return {"ok": False, "reason": "租约已易主，不得释放"}
            conn.execute(
                "DELETE FROM mutex_holders WHERE lock_name=? AND lease_token=?",
                (lock_name, lease_token),
            )
        else:
            if held["holder"] != actor:
                return {"ok": False, "reason": "非持锁人"}
            conn.execute("DELETE FROM mutex_holders WHERE lock_name=?", (lock_name,))
        conn.execute(
            "INSERT INTO mutex_traces(lock_name, actor, outcome, created_at) VALUES (?,?,?,?)",
            (lock_name, actor, "released", datetime.now(timezone.utc).isoformat()),
        )
        conn.commit()
    if lock_name == GATE_NAME:
        _release_process_gate()
    return {"ok": True}


def release(conn, lock_name: str, actor: str) -> dict:
    held = store.fetchone(conn, "SELECT * FROM mutex_holders WHERE lock_name=?", (lock_name,))
    if not held:
        return {"ok": True}
    if held["holder"] != actor:
        raise HTTPException(status_code=403, detail="非持锁人")
    conn.execute("DELETE FROM mutex_holders WHERE lock_name=?", (lock_name,))
    conn.commit()
    return {"ok": True}


def require_holder(conn, lock_name: str, actor: str) -> dict:
    held = store.fetchone(conn, "SELECT * FROM mutex_holders WHERE lock_name=?", (lock_name,))
    if not held or held["holder"] != actor:
        raise HTTPException(status_code=409, detail="未持锁不得写正式行")
    return held


def list_state(conn) -> dict:
    return {
        "holders": store.fetchall(conn, "SELECT * FROM mutex_holders"),
        "traces": store.fetchall(
            conn, "SELECT * FROM mutex_traces ORDER BY id DESC LIMIT 80"
        ),
    }