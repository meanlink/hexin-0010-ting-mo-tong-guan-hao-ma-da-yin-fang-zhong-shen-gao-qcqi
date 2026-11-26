-- 翻面补扫：同一刻印在自动扫读之外可再登记一份读数，只允许一次。
-- pipe_marks 保留原扫读数，mark_rescans 保存补扫读数；定性时记下入档读数。
ALTER TABLE pipe_marks ADD COLUMN chosen_reading VARCHAR(8) NULL;
ALTER TABLE pipe_marks ADD CONSTRAINT chk_pipe_marks_chosen_reading
    CHECK (chosen_reading IS NULL OR chosen_reading IN ('original','rescan'));

CREATE TABLE IF NOT EXISTS mark_rescans (
    mark_code VARCHAR(24) PRIMARY KEY,
    glare_pct DOUBLE NOT NULL CHECK (glare_pct BETWEEN 0 AND 100),
    confidence DOUBLE NOT NULL CHECK (confidence BETWEEN 0 AND 1),
    offset_mm DOUBLE NOT NULL CHECK (offset_mm BETWEEN 0 AND 10),
    missing_ticks INT NOT NULL CHECK (missing_ticks BETWEEN 0 AND 12),
    contrast DOUBLE NOT NULL CHECK (contrast BETWEEN 0 AND 1),
    recorded_by VARCHAR(150) NOT NULL,
    recorded_at TIMESTAMP(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    FOREIGN KEY(mark_code) REFERENCES pipe_marks(mark_code)
);

-- 同一次拟合分别给原扫和补扫评分，风险按读数区分。
ALTER TABLE mark_risks ADD COLUMN reading VARCHAR(8) NOT NULL DEFAULT 'original';
-- 扩展主键以容纳两份读数；signature 仍为主键最左列，外键索引不受影响。
ALTER TABLE mark_risks DROP PRIMARY KEY, ADD PRIMARY KEY(signature,mark_code,reading);
ALTER TABLE mark_risks ADD CONSTRAINT chk_mark_risks_reading
    CHECK (reading IN ('original','rescan'));
