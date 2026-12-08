-- Snipe pools: groups of target accounts with detection rules
CREATE TABLE IF NOT EXISTS snipe_pools (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    name VARCHAR(200) NOT NULL,
    plateforme VARCHAR(10) NOT NULL DEFAULT 'th',
    status VARCHAR(20) NOT NULL DEFAULT 'active',
    targets JSONB NOT NULL DEFAULT '[]'::jsonb,
    likes_threshold DOUBLE PRECISION NOT NULL DEFAULT 2.0,
    replies_ratio_min DOUBLE PRECISION NOT NULL DEFAULT 0.15,
    check_delay_hours INTEGER NOT NULL DEFAULT 6,
    sample_size INTEGER NOT NULL DEFAULT 20,
    seen_pks JSONB NOT NULL DEFAULT '[]'::jsonb,
    last_checked TIMESTAMPTZ,
    last_hits INTEGER NOT NULL DEFAULT 0,
    total_hits INTEGER NOT NULL DEFAULT 0,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Add pool_id + detection context to existing snipes table
ALTER TABLE snipes ADD COLUMN IF NOT EXISTS pool_id UUID;
ALTER TABLE snipes ADD COLUMN IF NOT EXISTS score DOUBLE PRECISION;
ALTER TABLE snipes ADD COLUMN IF NOT EXISTS avg_likes INTEGER;
ALTER TABLE snipes ADD COLUMN IF NOT EXISTS replies_ratio DOUBLE PRECISION;

-- Index for scheduler (find pools due for checking)
CREATE INDEX IF NOT EXISTS idx_snipe_pools_status ON snipe_pools (status);
CREATE INDEX IF NOT EXISTS idx_snipe_pools_last_checked ON snipe_pools (last_checked);
CREATE INDEX IF NOT EXISTS idx_snipes_pool_id ON snipes (pool_id);
