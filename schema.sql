-- TSC TOOL schema
-- MariaDB / MySQL

CREATE DATABASE IF NOT EXISTS tsc_tool
    CHARACTER SET utf8mb4
    COLLATE utf8mb4_unicode_ci;

USE tsc_tool;

-- Generic key-value settings shared across users.
-- Currently used for the exclude-devices list.
CREATE TABLE IF NOT EXISTS settings (
    `name` VARCHAR(100) PRIMARY KEY,
    `value` TEXT,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Seed default exclude devices (idempotent)
INSERT INTO settings (`name`, `value`) VALUES
    ('exclude_devices', 'MGZ_NG_PORT_02,MGZ_NG_PORT_03,MGZ_NG_PORT_04,CST_NG_PORT_02')
ON DUPLICATE KEY UPDATE `name` = `name`;

-- ============================================================
-- Vehicle-log analysis: TSC/AGVL Spec versions + per-message
-- byte layout. Field defs stored as JSON so future spec versions
-- can define new field shapes without schema migration.
-- ============================================================
CREATE TABLE IF NOT EXISTS spec_versions (
    id INT AUTO_INCREMENT PRIMARY KEY,
    `version` VARCHAR(20) NOT NULL UNIQUE,
    label VARCHAR(200) NOT NULL,
    source VARCHAR(200),
    is_default TINYINT(1) NOT NULL DEFAULT 0,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS spec_messages (
    id INT AUTO_INCREMENT PRIMARY KEY,
    spec_id INT NOT NULL,
    msg_id VARCHAR(10) NOT NULL,
    description VARCHAR(300),
    direction VARCHAR(20),
    structure VARCHAR(100),
    fields JSON,
    raw_text TEXT,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    UNIQUE KEY uq_spec_msg (spec_id, msg_id),
    FOREIGN KEY (spec_id) REFERENCES spec_versions(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ============================================================
-- Dispatch pipeline events (feature B: 派令流量分析)
-- Populated by dispatch_ingest.py from acsbridge/tsc/Gyro_tsc/
-- action_logger/mythread logs. Resumable via log_ingest_state.
-- ============================================================
CREATE TABLE IF NOT EXISTS dispatch_events (
    id BIGINT AUTO_INCREMENT PRIMARY KEY,
    command_id VARCHAR(32) NOT NULL,
    event_type VARCHAR(40) NOT NULL,
    ts DATETIME(3) NOT NULL,
    source_port VARCHAR(64) NULL,
    dest_port VARCHAR(64) NULL,
    carrier_id VARCHAR(64) NULL,
    carrier_type VARCHAR(32) NULL,
    priority INT NULL,
    zone_id VARCHAR(64) NULL,
    sub_zone VARCHAR(64) NULL,
    vehicle_id VARCHAR(16) NULL,
    alarm_id INT NULL,
    alarm_level VARCHAR(16) NULL,
    alarm_sub_code VARCHAR(32) NULL,
    raw TEXT NULL,
    source_file VARCHAR(160) NOT NULL,
    UNIQUE KEY uq_evt (command_id, event_type, ts, vehicle_id),
    INDEX idx_ts (ts),
    INDEX idx_type_ts (event_type, ts),
    INDEX idx_agv (vehicle_id, ts),
    INDEX idx_src_port (source_port),
    INDEX idx_dst_port (dest_port),
    INDEX idx_cmd (command_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS dispatch_allowed_agv (
    id BIGINT AUTO_INCREMENT PRIMARY KEY,
    command_id VARCHAR(32) NOT NULL,
    vehicle_id VARCHAR(16) NOT NULL,
    ts DATETIME(3) NOT NULL,
    source_file VARCHAR(160) NOT NULL,
    UNIQUE KEY uq_cmd_agv (command_id, vehicle_id),
    INDEX idx_agv (vehicle_id),
    INDEX idx_ts (ts)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS log_ingest_state (
    source_file VARCHAR(160) PRIMARY KEY,
    file_size BIGINT NOT NULL DEFAULT 0,
    file_mtime DATETIME NULL,
    last_offset BIGINT NOT NULL DEFAULT 0,
    rows_ingested BIGINT NOT NULL DEFAULT 0,
    last_ingested_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    status VARCHAR(16) NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ============================================================
-- Project snapshots (per-site archive of the project/ directory).
-- Files live in projects/<id>/ on disk; this table holds metadata.
-- ============================================================
CREATE TABLE IF NOT EXISTS project_snapshots (
    id INT AUTO_INCREMENT PRIMARY KEY,
    site VARCHAR(80) NOT NULL,
    label VARCHAR(200) NULL,
    file_count INT NOT NULL DEFAULT 0,
    total_bytes BIGINT NOT NULL DEFAULT 0,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    INDEX idx_site_created (site, created_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ============================================================
-- routemap.json snapshots fetched from AMRs via SSH/SFTP.
-- Files live in routemaps/<id>.json on disk.
-- ============================================================
CREATE TABLE IF NOT EXISTS routemap_snapshots (
    id INT AUTO_INCREMENT PRIMARY KEY,
    vehicle_id VARCHAR(32) NOT NULL,
    ip VARCHAR(64) NOT NULL,
    size_bytes BIGINT NOT NULL DEFAULT 0,
    fetched_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    note VARCHAR(200) NULL,
    INDEX idx_vehicle_fetched (vehicle_id, fetched_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ============================================================
-- TSC server registry (site name → IP for remote log fetch).
-- Credentials are NOT stored here; they come from config.ini
-- so the web UI never receives or transmits the password.
-- ============================================================
CREATE TABLE IF NOT EXISTS tsc_servers (
    id INT AUTO_INCREMENT PRIMARY KEY,
    site VARCHAR(80) NOT NULL,
    ip VARCHAR(64) NOT NULL,
    port INT NOT NULL DEFAULT 22,
    note VARCHAR(200) NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    UNIQUE KEY uq_site (site),
    INDEX idx_ip (ip)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ============================================================
-- Snapshots of server logs fetched via SSH/SFTP or journalctl.
-- Files live at server_logs/<id>.log (or .txt for journalctl).
-- ============================================================
CREATE TABLE IF NOT EXISTS tsc_server_log_snapshots (
    id INT AUTO_INCREMENT PRIMARY KEY,
    server_id INT NOT NULL,
    site VARCHAR(80) NOT NULL,        -- denormalized for easier querying
    ip VARCHAR(64) NOT NULL,
    source VARCHAR(32) NOT NULL,      -- 'ui_mgmt' / 'tsc' / 'acsbridge_k11' / 'jcat_tsc' / 'jcat_ui_mgmt'
    remote_filename VARCHAR(200) NULL, -- original path (file-based) or NULL for journalctl
    log_date DATE NOT NULL,           -- date requested
    size_bytes BIGINT NOT NULL DEFAULT 0,
    fetched_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    note VARCHAR(200) NULL,
    INDEX idx_server_source (server_id, source, log_date),
    INDEX idx_fetched (fetched_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ============================================================
-- 驗收清單 (acceptance checklist) for tsc / acsbridge updates.
-- acceptance_items is the per-component template; each run
-- snapshots the enabled items into acceptance_results so later
-- template edits don't rewrite past records.
-- ============================================================
CREATE TABLE IF NOT EXISTS acceptance_items (
    id INT AUTO_INCREMENT PRIMARY KEY,
    component VARCHAR(20) NOT NULL,   -- 'tsc' / 'acsbridge'
    category VARCHAR(80) NOT NULL,
    title VARCHAR(200) NOT NULL,
    expected VARCHAR(500) NULL,
    log_key VARCHAR(64) NULL,         -- acsbridge: CMD_ID or S020:<CEID>; tsc: S6F11 name (trailing * = prefix)
    sample_log TEXT NULL,             -- Spec (log lines without timestamp) shown beside pasted evidence
    sort_order INT NOT NULL DEFAULT 0,
    enabled TINYINT(1) NOT NULL DEFAULT 1,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    INDEX idx_component_order (component, sort_order)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS acceptance_runs (
    id INT AUTO_INCREMENT PRIMARY KEY,
    component VARCHAR(20) NOT NULL,
    `version` VARCHAR(80) NOT NULL,
    site VARCHAR(80) NULL,
    tester VARCHAR(80) NULL,
    note VARCHAR(500) NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    closed_at DATETIME NULL,          -- set by 完成驗收; results are read-only while set
    evidence_at DATETIME NULL,        -- last 從 LOGS 比對
    evidence_files TEXT NULL,
    evidence_range VARCHAR(60) NULL,
    INDEX idx_component_created (component, created_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS acceptance_results (
    id INT AUTO_INCREMENT PRIMARY KEY,
    run_id INT NOT NULL,
    item_id INT NULL,                 -- template row (NULL once deleted)
    category VARCHAR(80) NOT NULL,
    title VARCHAR(200) NOT NULL,
    expected VARCHAR(500) NULL,
    log_key VARCHAR(64) NULL,
    sample_log TEXT NULL,             -- snapshot of the item's Spec
    sort_order INT NOT NULL DEFAULT 0,
    result VARCHAR(8) NULL,           -- 'pass' / 'fail' / 'na'; NULL = 未驗
    note VARCHAR(500) NULL,
    log_count INT NULL,
    checked_at DATETIME NULL,
    pasted_log MEDIUMTEXT NULL,       -- log lines the tester pasted as proof
    pasted_hits INT NULL,             -- lines in pasted_log matching log_key (NULL = manual item / none)
    pasted_at DATETIME NULL,
    pasted_auto TINYINT(1) NOT NULL DEFAULT 0,  -- 1 = filled by a log comparison (the next one refreshes it); 0 = tester's own
    INDEX idx_run (run_id, sort_order),
    INDEX idx_item (item_id),
    FOREIGN KEY (run_id) REFERENCES acceptance_runs(id) ON DELETE CASCADE,
    FOREIGN KEY (item_id) REFERENCES acceptance_items(id) ON DELETE SET NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Config file pulled over SSH for a run (acsbridge: acsbridge_K11/config.py),
-- shown read-only next to the manual Config items. One per run; re-fetch replaces.
CREATE TABLE IF NOT EXISTS acceptance_configs (
    run_id INT PRIMARY KEY,
    server_id INT NULL,
    site VARCHAR(80) NOT NULL,
    ip VARCHAR(64) NOT NULL,
    remote_path VARCHAR(200) NOT NULL,
    content MEDIUMTEXT NOT NULL,
    size_bytes INT NOT NULL DEFAULT 0,
    fetched_at DATETIME NOT NULL,
    FOREIGN KEY (run_id) REFERENCES acceptance_runs(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
