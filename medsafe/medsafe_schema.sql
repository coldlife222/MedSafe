-- =====================================================================
-- MedSafe 处方智能审查台 · 数据库设计脚本
-- 课程：数据库应用系统设计 · 大实验
-- DBMS：SQLite 3（轻量嵌入式关系数据库，单文件部署）
-- 说明：本脚本为规范化关系模型，含主键、外键、唯一约束、检查约束、
--       索引与触发器。外键在 PRAGMA foreign_keys=ON 时强制生效。
--       english 列采用 COLLATE NOCASE，使阿司匹林 Aspirin / aspirin 等价。
-- =====================================================================

PRAGMA foreign_keys = ON;

-- ---------------------------------------------------------------------
-- 1. 药品表 drugs：存储 96 种药品的个体化审查参数
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS drugs (
    drug_id                  TEXT PRIMARY KEY,                -- 药品编号（主键）
    name                     TEXT NOT NULL UNIQUE,            -- 中文通用名（唯一）
    english                  TEXT NOT NULL UNIQUE COLLATE NOCASE, -- 英文通用名（唯一，忽略大小写）
    aliases                  TEXT,                            -- 别名（分隔符连接）
    brand_names              TEXT,                            -- 商品名
    category                 TEXT,                            -- 药品大类
    class_detail             TEXT,                            -- 细分类别
    indications              TEXT,                            -- 适应症
    common_dosage            TEXT,                            -- 常用剂量
    route                    TEXT,                            -- 给药途径
    pregnancy_category       TEXT,                            -- 妊娠安全分级
    max_single_mg            REAL CHECK (max_single_mg IS NULL OR max_single_mg > 0), -- 单次最大剂量(mg)
    max_daily_mg             REAL CHECK (max_daily_mg  IS NULL OR max_daily_mg  > 0), -- 日最大剂量(mg)
    allergy_class            TEXT,                            -- 过敏交叉类别
    renal_adjust             INTEGER NOT NULL DEFAULT 0 CHECK (renal_adjust  IN (0,1)), -- 是否需肾功能调量
    hepatic_adjust           INTEGER NOT NULL DEFAULT 0 CHECK (hepatic_adjust IN (0,1)), -- 是否需肝功能调量
    food_relation            TEXT,                            -- 食物关系（如间隔服用）
    interval_hours           REAL,                            -- 建议间隔(小时)
    contraindicated_conditions TEXT,                          -- 禁忌症
    adverse_reactions        TEXT,                            -- 不良反应
    precautions              TEXT,                            -- 注意事项
    contraindications        TEXT,                            -- 绝对禁忌
    pediatric                TEXT,                            -- 儿童用药说明
    notes                    TEXT,                            -- 备注
    source                   TEXT,                            -- 溯源（说明书来源）
    collected_at             TEXT NOT NULL,                   -- 采集时间
    updated_at               TEXT NOT NULL,                   -- 更新时间
    content_hash             TEXT                             -- 内容哈希（防重复）
);

-- ---------------------------------------------------------------------
-- 2. 来源表 sources：说明书/数据库等权威溯源清单
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS sources (
    source_id   INTEGER PRIMARY KEY AUTOINCREMENT,            -- 来源编号（自增主键）
    name        TEXT NOT NULL UNIQUE,                         -- 来源名称（唯一）
    url         TEXT,                                         -- 来源链接
    accessed_at TEXT NOT NULL                                 -- 访问时间
);

-- ---------------------------------------------------------------------
-- 3. 相互作用表 interactions：药物-药物 / 药物-食物 / 药物-疾病
--    subject_a 始终为药品 → 外键关联 drugs.english
--    subject_b 为多态：drug-drug 时为药品，其余为食物/疾病名（文本）
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS interactions (
    interaction_id TEXT PRIMARY KEY,                          -- 相互作用编号（主键）
    type        TEXT NOT NULL CHECK (type IN ('drug-drug','drug-food','drug-disease')), -- 相互作用类型
    subject_a   TEXT NOT NULL COLLATE NOCASE,                 -- 主体药品（英文名）→ 外键
    subject_b   TEXT,                                         -- 客体（另一药品/食物/疾病）
    severity    TEXT CHECK (severity IN ('禁忌','严重','中等','轻度','提示')), -- 严重度
    mechanism_class TEXT,                                     -- 机制分类（如 P450酶）
    mechanism   TEXT,                                         -- 作用机制说明
    recommendation TEXT,                                      -- 临床处理建议
    source      TEXT,                                         -- 溯源
    collected_at TEXT NOT NULL,
    updated_at  TEXT NOT NULL,
    content_hash TEXT,
    CONSTRAINT fk_inter_drug_a FOREIGN KEY (subject_a)
        REFERENCES drugs (english)
        ON UPDATE CASCADE ON DELETE RESTRICT                  -- 外键：主体必须是已登记药品
);

-- ---------------------------------------------------------------------
-- 4. 审计日志表 audit_log：记录各业务表的变更轨迹
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS audit_log (
    log_id         INTEGER PRIMARY KEY AUTOINCREMENT,         -- 日志编号（自增主键）
    table_name     TEXT NOT NULL,                             -- 被操作表
    record_id      TEXT NOT NULL,                             -- 被操作记录主键
    operation      TEXT NOT NULL CHECK (operation IN ('INSERT','UPDATE','DELETE')), -- 操作类型
    changed_fields TEXT,                                      -- 变更字段
    actor          TEXT,                                      -- 操作者
    timestamp      TEXT NOT NULL                              -- 操作时间
);

-- ---------------------------------------------------------------------
-- 索引：加速名称、类别、类型、严重度、机制等高频检索
-- ---------------------------------------------------------------------
CREATE INDEX IF NOT EXISTS idx_drug_name       ON drugs(name);
CREATE INDEX IF NOT EXISTS idx_drug_category   ON drugs(category);
CREATE INDEX IF NOT EXISTS idx_inter_type      ON interactions(type);
CREATE INDEX IF NOT EXISTS idx_inter_severity  ON interactions(severity);
CREATE INDEX IF NOT EXISTS idx_inter_a         ON interactions(subject_a);
CREATE INDEX IF NOT EXISTS idx_inter_b         ON interactions(subject_b);
CREATE INDEX IF NOT EXISTS idx_inter_mech_class ON interactions(mechanism_class);

-- ---------------------------------------------------------------------
-- 触发器（条件外键）：仅 drug-drug 类型时，客体 subject_b 也必须是已登记药品
-- 弥补 subject_b 多态无法直接建外键的问题，保证参照完整性。
-- ---------------------------------------------------------------------
CREATE TRIGGER IF NOT EXISTS trg_inter_drug_b_insert
BEFORE INSERT ON interactions
WHEN NEW.type = 'drug-drug'
 AND NEW.subject_b IS NOT NULL
 AND NOT EXISTS (SELECT 1 FROM drugs WHERE english = NEW.subject_b COLLATE NOCASE)
BEGIN
    SELECT RAISE(ABORT, 'drug-drug 的 subject_b 必须是已登记药品');
END;

CREATE TRIGGER IF NOT EXISTS trg_inter_drug_b_update
BEFORE UPDATE OF subject_b, type ON interactions
WHEN NEW.type = 'drug-drug'
 AND NEW.subject_b IS NOT NULL
 AND NOT EXISTS (SELECT 1 FROM drugs WHERE english = NEW.subject_b COLLATE NOCASE)
BEGIN
    SELECT RAISE(ABORT, 'drug-drug 的 subject_b 必须是已登记药品');
END;

-- ---------------------------------------------------------------------
-- 视图：相互作用完整信息（关联药品中文名，便于展示与联表查询）
-- ---------------------------------------------------------------------
CREATE VIEW IF NOT EXISTS v_interaction_detail AS
SELECT i.interaction_id, i.type,
       d.name AS drug_a_name, i.subject_a, i.subject_b,
       i.severity, i.mechanism_class, i.mechanism, i.recommendation
FROM interactions i
JOIN drugs d ON d.english = i.subject_a COLLATE NOCASE;
