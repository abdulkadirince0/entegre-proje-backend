BEGIN;

ALTER TABLE public.chats
    ADD COLUMN IF NOT EXISTS assistant_summary TEXT,
    ADD COLUMN IF NOT EXISTS user_summary TEXT NOT NULL DEFAULT '';

-- Eski sohbetlerde ilk güncellemeye kadar summary okunur. Böylece sıralama korunur.
NOTIFY pgrst, 'reload schema';

COMMIT;
