import json

from infra.db import tx
from .booster import fit
from .rolls import lock_roll

LATEST_RUN = """SELECT signature,evaluation,fitted_at FROM model_runs WHERE roll_code=%s
ORDER BY fitted_at DESC,signature DESC LIMIT 1"""

FEATURE_COLS = "glare_pct,confidence,offset_mm,missing_ticks,contrast"


def _reading_cols(prefix):
    return ", ".join(f"{prefix}{column}" for column in FEATURE_COLS.split(","))


def latest(db, roll):
    row = db.one(LATEST_RUN, (roll,))
    return json.loads(row["evaluation"]) if row else None


def reading_risks(db, roll, code):
    """本次拟合下该印记各读数的风险，没有拟合记录时返回 None。"""
    run = db.one(LATEST_RUN + " FOR SHARE", (roll,))
    if not run:
        return None
    rows = db.all(
        "SELECT reading,risk FROM mark_risks WHERE signature=%s AND mark_code=%s FOR SHARE",
        (run["signature"], code),
    )
    return {row["reading"]: row["risk"] for row in rows}


def _training(db, roll):
    # 定性时选定的读数才入训练；未选定的旧样签沿用原扫。
    chosen = [
        f"CASE WHEN m.chosen_reading='rescan' AND r.mark_code IS NOT NULL THEN r.{column} ELSE m.{column} END AS {column}"
        for column in FEATURE_COLS.split(",")
    ]
    return db.all(
        f"""SELECT CONCAT('mark-', m.mark_code) AS sample_code, {', '.join(chosen)},
        CASE WHEN m.mark_state='scrapped' THEN 1 ELSE 0 END AS defect
        FROM pipe_marks m LEFT JOIN mark_rescans r ON r.mark_code=m.mark_code
        WHERE m.roll_code=%s AND m.mark_state IN ('accepted','scrapped')
        UNION ALL
        SELECT CONCAT('ref-', reference_code) AS sample_code, {FEATURE_COLS}, defect
        FROM reference_impressions WHERE roll_code=%s
        ORDER BY sample_code""",
        (roll, roll),
    )


def _pending(db, roll):
    # 同一刻印的原扫与补扫各自作为独立待判样本，在同一次拟合中分别评分。
    return db.all(
        f"""SELECT mark_code,'original' AS reading,{FEATURE_COLS}
        FROM pipe_marks WHERE roll_code=%s AND mark_state='pending'
        UNION ALL
        SELECT m.mark_code,'rescan' AS reading,{_reading_cols('r.')}
        FROM pipe_marks m JOIN mark_rescans r ON r.mark_code=m.mark_code
        WHERE m.roll_code=%s AND m.mark_state='pending'
        ORDER BY mark_code,reading""",
        (roll, roll),
    )


def compute(db, roll):
    result = fit(_training(db, roll), _pending(db, roll))
    db.execute(
        """INSERT INTO model_runs(signature,roll_code,evaluation) VALUES (%s,%s,%s)
        ON DUPLICATE KEY UPDATE signature=VALUES(signature)""",
        (result["signature"], roll, json.dumps(result, ensure_ascii=False)),
    )
    for mark in result["pending"]:
        db.execute(
            """INSERT INTO mark_risks(signature,mark_code,reading,risk) VALUES (%s,%s,%s,%s)
            ON DUPLICATE KEY UPDATE risk=VALUES(risk)""",
            (result["signature"], mark["mark_code"], mark["reading"], mark["risk"]),
        )
    return result


def job(payload):
    roll = payload["roll"]
    with tx() as db:
        lock_roll(db, roll)
        return compute(db, roll)
