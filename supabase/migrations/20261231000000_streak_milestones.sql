-- =====================================================
-- streak_milestones: celebrations already made (SB-479)
-- =====================================================
-- Milestones themselves are computed from runs, so this is NOT the list of
-- milestones reached. It records the one thing runs cannot tell us: that a
-- milestone was already celebrated, and whether the runner has seen it.
--
-- The unique key is what makes a celebration fire once. A sync inserts with
-- ON CONFLICT DO NOTHING and announces only the rows it created. streak_start
-- is part of the key so a later streak can reach day 100 again.

CREATE TABLE streak_milestones (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id UUID NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
    streak_start DATE NOT NULL,
    axis TEXT NOT NULL CHECK (axis IN ('days', 'miles')),
    threshold INTEGER NOT NULL CHECK (threshold > 0),
    reached_on DATE NOT NULL,
    seen_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (user_id, streak_start, axis, threshold)
);

COMMENT ON TABLE streak_milestones IS
    'Milestones already celebrated; history is computed from runs (SB-479)';
COMMENT ON COLUMN streak_milestones.seen_at IS
    'When the runner dismissed the celebration; NULL keeps it on the dashboard';

-- Written by the backend's service role, which bypasses RLS.
ALTER TABLE streak_milestones ENABLE ROW LEVEL SECURITY;

CREATE POLICY "own streak_milestones select" ON streak_milestones FOR SELECT
    USING (user_id = auth.uid());
