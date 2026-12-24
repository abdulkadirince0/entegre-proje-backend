-- Mevcut projelerde eski alanları kaldırmadan önce SQL Editor'da bir kez çalıştırın.
-- Mevcut dolu özetleri korur. Yeni kurulumlar için supabase_schema.sql yeterlidir.
BEGIN;

ALTER TABLE public.chats
    ADD COLUMN IF NOT EXISTS model_summary TEXT NOT NULL DEFAULT '',
    ADD COLUMN IF NOT EXISTS user_summary TEXT NOT NULL DEFAULT '';

-- Eski düz metin hafızasını ve geçiş dönemindeki çift özetleri taşı.
-- Eski iç bağlamı kullanıcı zaman çizelgesine kopyalama.
DO $migration$
DECLARE
    chat RECORD;
    memory JSONB;
    previous_context TEXT;
    previous_timeline TEXT;
    preserve_order BOOLEAN;
BEGIN
    SELECT EXISTS (
        SELECT 1 FROM pg_trigger
        WHERE tgrelid = 'public.chats'::regclass
          AND tgname = 'set_chats_updated_at' AND tgenabled = 'O'
    ) INTO preserve_order;
    IF preserve_order THEN
        ALTER TABLE public.chats DISABLE TRIGGER set_chats_updated_at;
    END IF;
    FOR chat IN
        SELECT c.id, to_jsonb(c)->>'summary' AS legacy, to_jsonb(c)->>'assistant_summary' AS prior
        FROM public.chats AS c
        WHERE COALESCE(c.model_summary, '') = ''
    LOOP
        previous_context := COALESCE(NULLIF(chat.prior, ''), chat.legacy, '');
        previous_timeline := '';
        IF chat.legacy LIKE '{"chat_memory_v1":%' THEN
            BEGIN
                memory := chat.legacy::jsonb->'chat_memory_v1';
                previous_context := COALESCE(NULLIF(chat.prior, ''), memory->>'assistant_summary', '');
                previous_timeline := COALESCE(memory->>'user_summary', '');
            EXCEPTION WHEN invalid_text_representation THEN
                -- Bozuk eski kayıt model bağlamı olarak düz metin kalır.
                NULL;
            END;
        END IF;
        IF previous_context <> '' OR previous_timeline <> '' THEN
            UPDATE public.chats SET
                model_summary = previous_context,
                user_summary = COALESCE(NULLIF(user_summary, ''), previous_timeline)
            WHERE id = chat.id;
        END IF;
    END LOOP;
    IF preserve_order THEN
        ALTER TABLE public.chats ENABLE TRIGGER set_chats_updated_at;
    END IF;
END
$migration$;

NOTIFY pgrst, 'reload schema';

COMMIT;
