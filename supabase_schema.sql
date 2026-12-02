-- ========================================================
-- Tüketici Hakları ve Ürün Analiz Platformu
-- Supabase SQL Tablo Tanımları (chats & messages)
-- ========================================================

-- 1. CHATS TABLOSU (Sohbetler ve Hafıza Özeti)
CREATE TABLE IF NOT EXISTS public.chats (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id UUID,                                    -- Kullanıcı ID (auth.users id'si veya serbest uuid)
    title TEXT NOT NULL DEFAULT 'Yeni Danışma',      -- Sohbet başlığı
    summary TEXT DEFAULT '',                         -- Güncel sohbet özeti (AI hafızası)
    created_at TIMESTAMPTZ DEFAULT NOW() NOT NULL,   -- Oluşturulma tarihi
    updated_at TIMESTAMPTZ DEFAULT NOW() NOT NULL    -- Son güncelleme tarihi
);

-- Chats Indexleri (Performans için)
CREATE INDEX IF NOT EXISTS idx_chats_user_id ON public.chats(user_id);
CREATE INDEX IF NOT EXISTS idx_chats_updated_at ON public.chats(updated_at DESC);


-- 2. MESSAGES TABLOSU (Sohbet Mesajları)
CREATE TABLE IF NOT EXISTS public.messages (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    chat_id UUID NOT NULL REFERENCES public.chats(id) ON DELETE CASCADE, -- İlgili sohbet ID
    role TEXT NOT NULL CHECK (role IN ('user', 'assistant')),            -- 'user' veya 'assistant'
    content TEXT NOT NULL,                                               -- Mesaj içeriği
    created_at TIMESTAMPTZ DEFAULT NOW() NOT NULL,                       -- Mesaj tarihi
    sequence BIGINT DEFAULT 1                                            -- Mesaj sırası (her chat için 1'den başlar, trigger ile set edilir)
);

-- Messages Indexleri
CREATE INDEX IF NOT EXISTS idx_messages_chat_id ON public.messages(chat_id);
CREATE INDEX IF NOT EXISTS idx_messages_sequence ON public.messages(chat_id, sequence ASC);


-- 3. AI_REQUEST_LOGS TABLOSU (Telemetri, Model ve Token Takibi)
CREATE TABLE IF NOT EXISTS public.ai_request_logs (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    chat_id UUID REFERENCES public.chats(id) ON DELETE SET NULL,
    provider TEXT NOT NULL,                          -- 'gemini', 'groq', 'openrouter'
    model TEXT NOT NULL,                             -- 'gemini-2.0-flash' vb.
    input_tokens INTEGER,                            -- Giriş token sayısı
    output_tokens INTEGER,                           -- Çıkış token sayısı
    total_tokens INTEGER,                            -- Toplam token
    latency_ms NUMERIC(10, 2),                       -- İstek süresi (milisaniye)
    status TEXT NOT NULL,                            -- 'success' veya 'failed'
    error_type TEXT,                                 -- Kota veya API hata türü
    attempts_count INTEGER DEFAULT 1,
    created_at TIMESTAMPTZ DEFAULT NOW() NOT NULL
);

-- 4. ATTACHMENTS (Mesajlara bağlı kalıcı görsel metadata kayıtları)
CREATE TABLE IF NOT EXISTS public.attachments (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    message_id UUID NOT NULL REFERENCES public.messages(id) ON DELETE CASCADE,
    chat_id UUID NOT NULL REFERENCES public.chats(id) ON DELETE CASCADE,
    storage_path TEXT NOT NULL UNIQUE,
    mime_type TEXT NOT NULL CHECK (mime_type IN ('image/jpeg', 'image/png', 'image/webp')),
    file_name TEXT NOT NULL,
    file_size BIGINT NOT NULL CHECK (file_size > 0),
    created_at TIMESTAMPTZ DEFAULT NOW() NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_attachments_message_id ON public.attachments(message_id);
CREATE INDEX IF NOT EXISTS idx_attachments_chat_id ON public.attachments(chat_id);

-- 5. ATTACHMENT_ANALYSES (İlk fazda her görsel için tek başarılı analiz)
CREATE TABLE IF NOT EXISTS public.attachment_analyses (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    attachment_id UUID NOT NULL UNIQUE REFERENCES public.attachments(id) ON DELETE CASCADE,
    model TEXT NOT NULL,
    result JSONB NOT NULL,
    created_at TIMESTAMPTZ DEFAULT NOW() NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_attachment_analyses_attachment_id
    ON public.attachment_analyses(attachment_id);


-- 4. OTOMATİK UPDATED_AT TETİKLEYİCİSİ (TRIGGER)
CREATE OR REPLACE FUNCTION public.handle_updated_at()
RETURNS TRIGGER AS $$
BEGIN
    NEW.updated_at = NOW();
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS set_chats_updated_at ON public.chats;
CREATE TRIGGER set_chats_updated_at
    BEFORE UPDATE ON public.chats
    FOR EACH ROW
    EXECUTE FUNCTION public.handle_updated_at();

-- 5. HER SOHBET İÇİN AYRI 1'DEN BAŞLAYAN SEQUENCE FONKSİYONU VE TETİKLEYİCİSİ
ALTER TABLE public.messages ALTER COLUMN sequence DROP IDENTITY IF EXISTS;
ALTER TABLE public.messages ALTER COLUMN sequence SET DEFAULT 1;

CREATE OR REPLACE FUNCTION public.set_message_sequence()
RETURNS TRIGGER AS $$
BEGIN
    SELECT COALESCE(MAX(sequence), 0) + 1
    INTO NEW.sequence
    FROM public.messages
    WHERE chat_id = NEW.chat_id;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS set_message_sequence_trigger ON public.messages;
CREATE TRIGGER set_message_sequence_trigger
    BEFORE INSERT ON public.messages
    FOR EACH ROW
    EXECUTE FUNCTION public.set_message_sequence();

-- Tabloları genel erişime ve RLS kullanımına aç
ALTER TABLE public.chats ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.messages ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.ai_request_logs ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.attachments ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.attachment_analyses ENABLE ROW LEVEL SECURITY;

-- Anonim/Public erişim politikaları (Frontend ve Backend rahat çalışabilsin)
DROP POLICY IF EXISTS "Allow public read/write on chats" ON public.chats;
CREATE POLICY "Allow public read/write on chats" ON public.chats FOR ALL USING (true);

DROP POLICY IF EXISTS "Allow public read/write on messages" ON public.messages;
CREATE POLICY "Allow public read/write on messages" ON public.messages FOR ALL USING (true);

DROP POLICY IF EXISTS "Allow public read/write on ai_logs" ON public.ai_request_logs;
CREATE POLICY "Allow public read/write on ai_logs" ON public.ai_request_logs FOR ALL USING (true);

DROP POLICY IF EXISTS "Allow public read/write on attachments" ON public.attachments;
DROP POLICY IF EXISTS "Allow public read/write on attachment analyses" ON public.attachment_analyses;

-- Faz 1 özel Storage bucket'ı. Veritabanında signed URL değil yalnızca storage_path tutulur.
INSERT INTO storage.buckets (id, name, public, file_size_limit, allowed_mime_types)
VALUES (
    'chat-images',
    'chat-images',
    false,
    8388608,
    ARRAY['image/jpeg', 'image/png', 'image/webp']
)
ON CONFLICT (id) DO UPDATE SET
    public = EXCLUDED.public,
    file_size_limit = EXCLUDED.file_size_limit,
    allowed_mime_types = EXCLUDED.allowed_mime_types;

DROP POLICY IF EXISTS "Allow phase1 chat image access" ON storage.objects;

-- Rol yetkileri (anon ve authenticated rollerinin tablolara erişebilmesi için)
GRANT USAGE ON SCHEMA public TO anon, authenticated, service_role;
GRANT ALL ON TABLE public.chats, public.messages, public.ai_request_logs TO anon, authenticated, service_role;
REVOKE ALL ON TABLE public.attachments, public.attachment_analyses FROM anon, authenticated;
GRANT ALL ON TABLE public.attachments, public.attachment_analyses TO service_role;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO anon, authenticated, service_role;

