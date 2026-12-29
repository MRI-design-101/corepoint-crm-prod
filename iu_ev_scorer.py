from __future__ import annotations

import math
import random
import sqlite3
from pathlib import Path
from typing import Iterable

DEFAULT_DB = Path("/opt/corepoint_crm/instance/corepoint_system_b.db")

OPENER_FRAMES = (
    "loss_aversion",    # Frame around stopping accruing loss/fees/escalation
    "control_options",  # Two pre-approved profitable options (self-generated choice)
    "status_dignity",   # Low-threat "close this file cleanly" framing
    "direct_proof",     # Immediate concrete fact/reference from telemetry
)

TIME_BUCKETS = ("morning", "midday", "afternoon", "evening")

# Conservative Beta priors to prevent small-sample overfitting
PRIOR_CONN_A, PRIOR_CONN_B = 2.0, 6.0   # ~25% baseline connect
PRIOR_PAID_A, PRIOR_PAID_B = 1.5, 10.0  # ~13% baseline paid | connect


def _conn(db_path: Path = DEFAULT_DB) -> sqlite3.Connection:
    con = sqlite3.connect(str(db_path), timeout=10.0)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL;")
    con.execute("PRAGMA foreign_keys=ON;")
    return con


def init_schema(
    schema_path: Path = Path("/opt/corepoint_crm/ev_scoring_schema.sql"),
    db_path: Path = DEFAULT_DB,
) -> None:
    sql = schema_path.read_text(encoding="utf-8")
    with _conn(db_path) as con:
        con.executescript(sql)


def record_event(
    lead_id: int,
    time_bucket: str,
    opener_frame: str,
    connected: bool,
    duration_sec: int = 0,
    ptp_made: bool = False,
    ptp_due_date: str | None = None,
    cash_collected: float = 0.0,
    segment: str = "default",
    agent_username: str = "",
    db_path: Path = DEFAULT_DB,
) -> int:
    if time_bucket not in TIME_BUCKETS:
        time_bucket = "midday"
    if opener_frame not in OPENER_FRAMES:
        opener_frame = "control_options"

    with _conn(db_path) as con:
        cur = con.execute(
            """
            INSERT INTO ev_call_events (
                lead_id, agent_username, time_bucket, opener_frame, segment,
                connected, duration_sec, ptp_made, ptp_due_date, cash_collected,
                collected_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, CASE WHEN ? > 0 THEN datetime('now') ELSE NULL END)
            """,
            (
                lead_id, agent_username, time_bucket, opener_frame, segment,
                int(connected), max(0, int(duration_sec)), int(ptp_made),
                ptp_due_date, max(0.0, float(cash_collected)), float(cash_collected),
            ),
        )
        return int(cur.lastrowid)


def record_verified_payment(event_id: int, amount: float, db_path: Path = DEFAULT_DB) -> None:
    """Attach verified cash back to the exact opener_frame & call that produced it."""
    with _conn(db_path) as con:
        con.execute(
            """
            UPDATE ev_call_events
            SET cash_collected = cash_collected + ?,
                collected_at = datetime('now')
            WHERE id = ?
            """,
            (max(0.0, float(amount)), int(event_id)),
        )


def _pick_frame_thompson(con: sqlite3.Connection, segment: str) -> tuple[str, str]:
    """Multi-armed bandit: exploits winning frames while lightly testing under-sampled ones."""
    rows = {
        r["opener_frame"]: r
        for r in con.execute(
            """
            SELECT opener_frame,
                   COUNT(*) AS connects,
                   SUM(CASE WHEN cash_collected > 0 THEN 1 ELSE 0 END) AS paid
            FROM ev_call_events
            WHERE segment = ? AND connected = 1
            GROUP BY opener_frame
            """,
            (segment,),
        ).fetchall()
    }
    best_frame, best_draw, best_info = "control_options", -1.0, ""
    for f in OPENER_FRAMES:
        r = rows.get(f)
        paid = float(r["paid"]) if r else 0.0
        connects = float(r["connects"]) if r else 0.0
        a = PRIOR_PAID_A + paid
        b = PRIOR_PAID_B + max(0.0, connects - paid)
        draw = random.betavariate(a, b)
        if draw > best_draw:
            best_draw = draw
            best_frame = f
            best_info = f"paid={int(paid)}/{int(connects)} (draw={draw:.3f})"
    return best_frame, best_info


def _best_time_bucket(con: sqlite3.Connection, segment: str) -> tuple[str, float]:
    rows = con.execute(
        """
        SELECT time_bucket,
               COUNT(*) AS attempts,
               SUM(connected) AS connects
        FROM ev_call_events
        WHERE segment = ?
        GROUP BY time_bucket
        """,
        (segment,),
    ).fetchall()
    if not rows:
        return "morning", PRIOR_CONN_A / (PRIOR_CONN_A + PRIOR_CONN_B)
    best_b, best_p = "morning", -1.0
    for r in rows:
        p = (PRIOR_CONN_A + float(r["connects"])) / (
            PRIOR_CONN_A + PRIOR_CONN_B + float(r["attempts"])
        )
        if p > best_p:
            best_p, best_b = p, r["time_bucket"]
    return best_b, best_p


def recompute_frame_stats(db_path: Path = DEFAULT_DB) -> None:
    with _conn(db_path) as con:
        rows = con.execute(
            """
            SELECT segment, opener_frame,
                   COUNT(*) AS connects,
                   SUM(ptp_made) AS ptps,
                   SUM(CASE WHEN cash_collected > 0 THEN 1 ELSE 0 END) AS paid_outcomes,
                   SUM(duration_sec) / 60.0 AS total_minutes,
                   SUM(cash_collected) AS total_cash
            FROM ev_call_events
            WHERE connected = 1
            GROUP BY segment, opener_frame
            """
        ).fetchall()
        con.execute("DELETE FROM ev_frame_stats")
        for r in rows:
            mins = max(0.5, float(r["total_minutes"] or 0.0))
            cash = float(r["total_cash"] or 0.0)
            connects = float(r["connects"] or 0.0)
            paid = float(r["paid_outcomes"] or 0.0)
            shrunk = (PRIOR_PAID_A + paid) / (PRIOR_PAID_A + PRIOR_PAID_B + connects)
            con.execute(
                """
                INSERT INTO ev_frame_stats (
                    segment, opener_frame, connects, ptps, paid_outcomes,
                    total_minutes, total_cash, cash_per_minute, conversion_rate_shrunk
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    r["segment"], r["opener_frame"], int(connects), int(r["ptps"] or 0),
                    int(paid), round(mins, 2), round(cash, 2),
                    round(cash / mins, 2), round(shrunk, 4),
                ),
            )


def rescore_all_leads(
    leads: Iterable[dict],
    db_path: Path = DEFAULT_DB,
) -> dict:
    """
    leads items: {"lead_id": int, "balance_due": float, "segment": str,
                  "expected_margin_rate": float (optional)}
    """
    recompute_frame_stats(db_path)
    scored: list[dict] = []

    with _conn(db_path) as con:
        for item in leads:
            lid = int(item["lead_id"])
            bal = max(0.0, float(item.get("balance_due", 0.0)))
            seg = str(item.get("segment") or "default")
            margin = float(item.get("expected_margin_rate", 1.0))

            hist = con.execute(
                """
                SELECT COUNT(*) AS touches,
                       SUM(connected) AS connects,
                       SUM(CASE WHEN cash_collected > 0 THEN 1 ELSE 0 END) AS paid,
                       AVG(CASE WHEN connected = 1 AND duration_sec > 0 THEN duration_sec / 60.0 END) AS avg_min
                FROM ev_call_events
                WHERE lead_id = ?
                """,
                (lid,),
            ).fetchone()

            touches = int(hist["touches"] or 0)
            l_conn = float(hist["connects"] or 0.0)
            l_paid = float(hist["paid"] or 0.0)
            avg_min = float(hist["avg_min"] or 3.5)

            best_bucket, seg_p_conn = _best_time_bucket(con, seg)
            frame, frame_info = _pick_frame_thompson(con, seg)

            p_conn = (PRIOR_CONN_A + l_conn + seg_p_conn * 2.0) / (
                PRIOR_CONN_A + PRIOR_CONN_B + touches + 2.0
            )
            p_paid = (PRIOR_PAID_A + l_paid) / (PRIOR_PAID_A + PRIOR_PAID_B + l_conn)

            ev_min = (p_conn * p_paid * bal * margin) / max(1.0, avg_min)
            if touches >= 5 and l_conn == 0:
                ev_min *= math.exp(-0.25 * (touches - 4))

            scored.append(
                {
                    "lead_id": lid,
                    "balance_due": bal,
                    "expected_margin_rate": margin,
                    "segment": seg,
                    "best_time_bucket": best_bucket,
                    "p_connect": round(p_conn, 4),
                    "p_close_given_connect": round(p_paid, 4),
                    "est_handle_min": round(avg_min, 2),
                    "ev_per_minute": round(ev_min, 2),
                    "recommended_frame": frame,
                    "recommended_reason": frame_info,
                    "total_touches": touches,
                }
            )

        scored.sort(key=lambda x: x["ev_per_minute"], reverse=True)
        n = len(scored)
        for idx, row in enumerate(scored):
            pct = (idx + 1) / n if n else 1.0
            if row["total_touches"] >= 5 and row["p_connect"] < 0.12:
                tier = "AUTO_ONLY"
            elif pct <= 0.30:
                tier = "DIAL_TOP"
            elif pct <= 0.70:
                tier = "DIAL_STD"
            else:
                tier = "AUTO_ONLY"
            row["queue_tier"] = tier

            con.execute(
                """
                INSERT INTO ev_lead_scores (
                    lead_id, balance_due, expected_margin_rate, segment,
                    best_time_bucket, p_connect, p_close_given_connect,
                    est_handle_min, ev_per_minute, queue_tier,
                    recommended_frame, recommended_reason, total_touches,
                    last_scored_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, datetime('now'))
                ON CONFLICT(lead_id) DO UPDATE SET
                    balance_due=excluded.balance_due,
                    expected_margin_rate=excluded.expected_margin_rate,
                    segment=excluded.segment,
                    best_time_bucket=excluded.best_time_bucket,
                    p_connect=excluded.p_connect,
                    p_close_given_connect=excluded.p_close_given_connect,
                    est_handle_min=excluded.est_handle_min,
                    ev_per_minute=excluded.ev_per_minute,
                    queue_tier=excluded.queue_tier,
                    recommended_frame=excluded.recommended_frame,
                    recommended_reason=excluded.recommended_reason,
                    total_touches=excluded.total_touches,
                    last_scored_at=datetime('now')
                """,
                (
                    row["lead_id"], row["balance_due"], row["expected_margin_rate"],
                    row["segment"], row["best_time_bucket"], row["p_connect"],
                    row["p_close_given_connect"], row["est_handle_min"],
                    row["ev_per_minute"], row["queue_tier"],
                    row["recommended_frame"], row["recommended_reason"],
                    row["total_touches"],
                ),
            )

    return {
        "scored_count": n,
        "dial_top": sum(1 for r in scored if r["queue_tier"] == "DIAL_TOP"),
        "dial_std": sum(1 for r in scored if r["queue_tier"] == "DIAL_STD"),
        "auto_only": sum(1 for r in scored if r["queue_tier"] == "AUTO_ONLY"),
    }


def get_top_dial_queue(limit: int = 25, db_path: Path = DEFAULT_DB) -> list[dict]:
    with _conn(db_path) as con:
        rows = con.execute(
            """
            SELECT * FROM ev_lead_scores
            WHERE queue_tier IN ('DIAL_TOP', 'DIAL_STD')
            ORDER BY ev_per_minute DESC
            LIMIT ?
            """,
            (int(limit),),
        ).fetchall()
        return [dict(r) for r in rows]


if __name__ == "__main__":
    init_schema()
    print("EV schema initialized cleanly.")
