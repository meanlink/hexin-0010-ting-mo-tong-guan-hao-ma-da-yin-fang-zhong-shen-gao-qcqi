from fastapi import HTTPException

from .analytics import reading_risks
from .enums import CellState, Reading, Verdict
from .features import FEATURES, Impression
from .rolls import cells_for_span, lock_roll

HIGH_RISK = .7
READ = """SELECT m.*, r.glare_pct AS rescan_glare_pct, r.confidence AS rescan_confidence,
r.offset_mm AS rescan_offset_mm, r.missing_ticks AS rescan_missing_ticks,
r.contrast AS rescan_contrast, r.recorded_at AS rescan_recorded_at
FROM pipe_marks m LEFT JOIN mark_rescans r ON r.mark_code=m.mark_code
WHERE m.roll_code=%s ORDER BY m.ordinal_num DESC"""
RESCANS = "SELECT * FROM mark_rescans WHERE mark_code=%s"


def listing(db, roll):
    rows = db.all(READ, (roll,))
    for row in rows:
        recorded_at = row.pop("rescan_recorded_at")
        rescan = {key: row.pop(f"rescan_{key}") for key in FEATURES}
        row["rescan"] = rescan if recorded_at else None
    return rows


def _impression(values):
    return Impression.read({key: getattr(values, key) for key in FEATURES}).vector


def submit(db, roll, values):
    lock_roll(db, roll)
    current = cells_for_span(db, roll, values.ordinal_num, values.ordinal_num)[0]
    if current["cell_state"] != CellState.ISSUED or current["mark_code"]:
        raise HTTPException(409, "编号未发放或已有印记。重复刻印不能登记。")
    if current["machine"] != values.machine:
        raise HTTPException(409, "实际打印机和号段领用工位不一致。")
    if db.one("SELECT mark_code FROM pipe_marks WHERE mark_code=%s", (values.mark_code,)):
        raise HTTPException(409, "印记登记号已使用。")
    inserted = db.execute(
        """INSERT INTO pipe_marks(mark_code,roll_code,ordinal_num,machine,pipe_alias,glare_pct,
        confidence,offset_mm,missing_ticks,contrast,mark_state) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'pending')
        ON DUPLICATE KEY UPDATE mark_code=mark_code""",
        (values.mark_code, roll, values.ordinal_num, values.machine.value, values.pipe_alias,
         *_impression(values)),
    )
    if not inserted:
        raise HTTPException(409, "印记号或管件号码已使用。")
    db.execute(
        "UPDATE serial_cells SET cell_state='marked' WHERE roll_code=%s AND ordinal_num=%s",
        (roll, values.ordinal_num),
    )
    return db.one("SELECT * FROM pipe_marks WHERE mark_code=%s", (values.mark_code,))


def rescan(db, code, values, actor):
    mark = db.one("SELECT roll_code FROM pipe_marks WHERE mark_code=%s", (code,))
    if not mark:
        raise HTTPException(404, "找不到这个管件印记。")
    roll = mark["roll_code"]
    lock_roll(db, roll)
    mark = db.one("SELECT * FROM pipe_marks WHERE mark_code=%s FOR UPDATE", (code,))
    if mark["mark_state"] != "pending":
        raise HTTPException(409, "印记已经定性，补扫不再受理，保留原复核记录。")
    # 锁定读读取最新已提交状态，避免可重复读快照漏掉并发登记的补扫。
    if db.one(RESCANS + " FOR SHARE", (code,)):
        raise HTTPException(409, "同一刻印只补扫一次，原扫与补扫读数都已留存。")
    db.execute(
        """INSERT INTO mark_rescans(mark_code,glare_pct,confidence,offset_mm,missing_ticks,contrast,recorded_by)
        VALUES (%s,%s,%s,%s,%s,%s,%s)""",
        (code, *_impression(values), actor["email"]),
    )
    return db.one(RESCANS, (code,))


def _fresh_score(db, roll, code, has_rescan):
    """返回该印记各读数风险；补扫后旧分失效，须有纳入补扫的最新拟合。"""
    risks = reading_risks(db, roll, code)
    if risks is None:
        raise HTTPException(409, "须先计算该印记的模型风险。")
    # 最新一次拟合只要包含补扫读数，就会为它登记风险；缺这一行即说明
    # 补扫晚于最近拟合，原扫旧分同样失效，需重新拟合后再判。
    if has_rescan and Reading.RESCAN not in risks:
        raise HTTPException(409, "补扫已登记，旧分失效。重新拟合评分后再留号。")
    return risks


def review(db, code, values, actor):
    mark = db.one("SELECT roll_code FROM pipe_marks WHERE mark_code=%s", (code,))
    if not mark:
        raise HTTPException(404, "找不到这个管件印记。")
    roll = mark["roll_code"]
    lock_roll(db, roll)
    mark = db.one("SELECT * FROM pipe_marks WHERE mark_code=%s FOR UPDATE", (code,))
    if mark["mark_state"] != "pending":
        raise HTTPException(409, "印记已经定性，保留原复核记录。")
    # 锁定读取得最新补扫状态：补扫先入账则此处可见并触发旧分失效。
    has_rescan = db.one(RESCANS + " FOR SHARE", (code,)) is not None
    reading = values.reading or Reading.ORIGINAL
    if reading == Reading.RESCAN and not has_rescan:
        raise HTTPException(409, "该印记没有补扫读数，只能选定原扫入档。")
    if values.decision == Verdict.ACCEPTED:
        risks = _fresh_score(db, roll, code, has_rescan)
        if not risks:
            raise HTTPException(409, "须先计算该印记的模型风险。")
        # 原扫与补扫分别评分，任一分达到高风险线仍归主值复核。
        if max(risks.values()) >= HIGH_RISK and actor["role"] != "admin":
            raise HTTPException(403, "高风险样签由主值复核，普通工位不可判合格。")
    db.execute(
        """UPDATE pipe_marks SET mark_state=%s,chosen_reading=%s,review_note=%s,reviewed_by=%s
        WHERE mark_code=%s""",
        (values.decision.value, reading.value, values.note, actor["email"], code),
    )
    cell_state = CellState.RETAINED if values.decision == Verdict.ACCEPTED else CellState.QUARANTINE
    db.execute(
        "UPDATE serial_cells SET cell_state=%s WHERE roll_code=%s AND ordinal_num=%s",
        (cell_state.value, roll, mark["ordinal_num"]),
    )
    return db.one("SELECT * FROM pipe_marks WHERE mark_code=%s", (code,))
