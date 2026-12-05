-- Add meta JSONB column to favorites
ALTER TABLE favorites ADD COLUMN IF NOT EXISTS meta JSONB DEFAULT '{}';

-- Create fusions table
CREATE TABLE IF NOT EXISTS fusions (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    name VARCHAR(200) NOT NULL,
    sources JSONB NOT NULL DEFAULT '[]',
    idea JSONB,
    status VARCHAR(20) NOT NULL DEFAULT 'draft',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
