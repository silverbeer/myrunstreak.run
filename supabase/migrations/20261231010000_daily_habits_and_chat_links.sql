-- =====================================================
-- Daily habits, and the chat accounts that log them (SB-385)
-- =====================================================
-- A habit is a metric with a target per day. metric_goals cannot say this: its
-- periods start at a week and its streaks count any entry, so one push-up would
-- keep a 25-a-day chain alive. Entries still go to metric_entries, so web, stk
-- and chat all read the same log.

INSERT INTO metric_types (key, display_name, unit, aggregation, higher_is_better) VALUES
    ('dog_walk', 'Dog walks', 'walk', 'sum', TRUE),
    ('water', 'Water', 'glass', 'sum', TRUE)
ON CONFLICT (key) DO NOTHING;

CREATE TABLE daily_habits (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id UUID NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
    metric_key TEXT NOT NULL REFERENCES metric_types(key),
    target NUMERIC(12, 3) NOT NULL CHECK (target > 0),
    rest_budget INTEGER NOT NULL DEFAULT 1 CHECK (rest_budget >= 0),
    position INTEGER NOT NULL DEFAULT 0,
    active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (user_id, metric_key)
);

COMMENT ON TABLE daily_habits IS 'What a user wants to do every day, and how much (SB-385)';
COMMENT ON COLUMN daily_habits.rest_budget IS
    'Consecutive missed days a habit streak survives';

CREATE TABLE chat_links (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id UUID NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
    channel TEXT NOT NULL CHECK (channel IN ('telegram', 'slack')),
    external_id TEXT NOT NULL,                  -- the platform's numeric user id
    paused BOOLEAN NOT NULL DEFAULT FALSE,
    checklist_ref TEXT,                         -- latest checklist message, edited as habits are logged
    checklist_day DATE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (channel, external_id),
    UNIQUE (user_id, channel)
);

COMMENT ON TABLE chat_links IS 'Which chat account may log and read for which user (SB-385)';
COMMENT ON COLUMN chat_links.paused IS 'TRUE stops scheduled messages; logging still works';

-- Both are written by the backend's service role, which bypasses RLS.
ALTER TABLE daily_habits ENABLE ROW LEVEL SECURITY;
CREATE POLICY "own daily_habits select" ON daily_habits FOR SELECT
    USING (user_id = auth.uid());

ALTER TABLE chat_links ENABLE ROW LEVEL SECURITY;
CREATE POLICY "own chat_links select" ON chat_links FOR SELECT
    USING (user_id = auth.uid());

-- security_invoker: the view obeys the caller's RLS on metric_entries.
CREATE VIEW metric_daily_totals
    WITH (security_invoker = true)
AS
SELECT user_id, metric_key, occurred_on, SUM(value) AS total
FROM metric_entries
GROUP BY user_id, metric_key, occurred_on;

COMMENT ON VIEW metric_daily_totals IS 'Entries summed per day; what a daily target is judged on';
