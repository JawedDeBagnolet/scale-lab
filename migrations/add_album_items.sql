-- Create album_items table
CREATE TABLE IF NOT EXISTS album_items (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    album_id UUID NOT NULL REFERENCES albums(id) ON DELETE CASCADE,
    kind VARCHAR(10) NOT NULL,  -- 'fav' or 'fus'
    ref VARCHAR(200) NOT NULL,  -- inspiration_id or fusion_id
    sent BOOLEAN NOT NULL DEFAULT false,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_album_items_album_id ON album_items(album_id);
CREATE UNIQUE INDEX IF NOT EXISTS idx_album_items_unique ON album_items(album_id, kind, ref);
