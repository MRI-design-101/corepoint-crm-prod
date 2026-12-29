PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS ev_lead_scores (
    lead_id               INTEGER PRIMARY KEY,
    balance_due           REAL    NOT NULL DEFAULT 0.0,
    expected_margin_rate  REAL    NOT NULL DEFAULT 1.0,
    segment               TEXT    NOT NULL DEFAULT 'default',
    best_time_bucket      TEXT    NOT NULL DEFAULT 'any',
    p_connect             REAL    NOT NULL DEFAULT 0.25,
    p_close_given_connect REAL    NOT NULL DEFAULT 0.15,
    est_handle_min        REAL    NOT NULL DEFAULT 3.5,
    ev_per_minute         REAL    NOT NULL DEFAULT 0.0,
    queue_tier            TEXT    NOT NULL DEFAULT 'DIAL_STD',
    recommended_frame     TEXT    NOT NULL DEFAULT 'control_options',
    recommended_reason    TEXT    NOT NULL DEFAULT '',
    total_touches         INTEGER NOT NULL DEFAULT 0,
    last_scored_at        TEXT    NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS ev_call_events (
    id                    INTEGER PRIMARY KEY AUTOINCREMENT,
    lead_id               INTEGER NOT NULL,
    agent_username        TEXT    NOT NULL DEFAULT '',
    time_bucket           TEXT    NOT NULL,
    opener_frame          TEXT    NOT NULL,
    segment               TEXT    NOT NULL DEFAULT 'default',
    connected             INTEGER NOT NULL DEFAULT 0,
    duration_sec          INTEGER NOT NULL DEFAULT 0,
    ptp_made              INTEGER NOT NULL DEFAULT 0,
    ptp_due_date          TEXT,
    cash_collected        REAL    NOT NULL DEFAULT 0.0,
    collected_at          TEXT,
    created_at            TEXT    NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_ev_events_lead ON ev_call_events(lead_id);
CREATE INDEX IF NOT EXISTS idx_ev_events_frame ON ev_call_events(segment, opener_frame);
CREATE INDEX IF NOT EXISTS idx_ev_events_bucket ON ev_call_events(segment, time_bucket);

CREATE TABLE IF NOT EXISTS ev_frame_stats (
    segment                TEXT    NOT NULL,
    opener_frame           TEXT    NOT NULL,
    connects               INTEGER NOT NULL DEFAULT 0,
    ptps                   INTEGER NOT NULL DEFAULT 0,
    paid_outcomes          INTEGER NOT NULL DEFAULT 0,
    total_minutes          REAL    NOT NULL DEFAULT 0.0,
    total_cash             REAL    NOT NULL DEFAULT 0.0,
    cash_per_minute        REAL    NOT NULL DEFAULT 0.0,
    conversion_rate_shrunk REAL    NOT NULL DEFAULT 0.0,
    updated_at             TEXT    NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (segment, opener_frame)
);
