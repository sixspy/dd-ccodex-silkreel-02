#!/usr/bin/env python3
"""silkreel-02 当班日志落账：对原部署 SQLite（SILKREEL_DB 或 data/silkreel.db）
原地执行幂等迁移，并把「缺封存章却出合-02」事故口径与锁「抱合出证闸」抄入 event_journal。

用法：.venv/bin/python scripts/record_sr_f02_shift_log.py
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend import store  # noqa: E402
from backend.policy import SR_F02_CASE_ID, SR_F02_GATE, SR_F02_INCIDENT  # noqa: E402


def main() -> int:
    conn = store.bootstrap()  # init_schema + migrate，SQLite 路径保持原部署
    already = store.fetchone(
        conn,
        "SELECT id FROM event_journal WHERE verb='sr_f02.shift_log' LIMIT 1",
    )
    if not already:
        store.write_journal(
            conn,
            "乙班当班日志",
            "sr_f02.shift_log",
            "log:silkreel-02",
            {
                "case": SR_F02_CASE_ID,
                "shift": "乙班",
                "incident": SR_F02_INCIDENT,
                "gate": SR_F02_GATE,
                "write_path": (
                    "择甲（单事务出证闸）：封存拓印齐套核验与抱合合格证写入放进同一 "
                    "BEGIN IMMEDIATE 事务，未齐套/借昨日拓印/抄昨日合证号即回滚，正式区不增行；"
                    "互斥名「抱合出证闸」= 进程非阻塞闸 + mutex_holders 租约 + won/lost 痕迹。"
                    "未采用乙（影子合格证匣）路线，禁止两路并用。"
                ),
                "artifacts": {
                    "tests": [
                        "tests/sr_f02_denier_gate.py",
                        "tests/sr_f02_mirage_cert.py",
                        "tests/sr_f02_race_cohesion.py",
                    ],
                    "race_script": "race_sr_f02_cohesion.py",
                    "shift_log_md": "logs/silkreel-02-乙班当班日志.md",
                },
                "red_evidence": "基线 12 个新测全红；race 脚本 RACE_VERDICT=FAIL"
                "（实测 12 轮 6 轮双 200 双行、其余共享连接 500，痕迹仅 cohesion_formal:<id>）",
                "green_evidence": "修复后 pytest 15 passed（原 3 + 新 12）；"
                "race 脚本 RACE_VERDICT=PASS（进程内 HTTP 8/8 闸 409、双 200=0；"
                "活 uvicorn 15 轮 14 轮一胜一 409；C 段确定性一胜一败）",
            },
        )
        conn.commit()
        print("sr_f02 shift log journal row inserted.")
    else:
        print("sr_f02 shift log already recorded (id=%s), skip." % already["id"])

    cols = {r["name"] for r in conn.execute("PRAGMA table_info(cohesion_checks)")}
    holder_cols = {r["name"] for r in conn.execute("PRAGMA table_info(mutex_holders)")}
    tables = [
        r[0]
        for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
        )
    ]
    print("db:", store.resolve_db())
    print("cohesion_checks new cols:", sorted(c for c in ("shift_code", "shift_day", "gate_lock") if c in cols))
    print("mutex_holders lease_token:", "lease_token" in holder_cols)
    print("curve_seal_rubbings table:", "curve_seal_rubbings" in tables)
    print("event_journal count:", conn.execute("SELECT COUNT(*) FROM event_journal").fetchone()[0])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
