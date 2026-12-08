BEGIN;

ALTER TABLE public.chats ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.messages ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.ai_request_logs ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.attachments ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.attachment_analyses ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS "Allow public read/write on chats" ON public.chats;
DROP POLICY IF EXISTS "Allow public read/write on messages" ON public.messages;
DROP POLICY IF EXISTS "Allow public read/write on ai_logs" ON public.ai_request_logs;
DROP POLICY IF EXISTS "Allow public read/write on attachments" ON public.attachments;
DROP POLICY IF EXISTS "Allow public read/write on attachment analyses" ON public.attachment_analyses;
DROP POLICY IF EXISTS "Allow phase1 chat image access" ON storage.objects;

REVOKE ALL ON TABLE public.chats, public.messages, public.ai_request_logs,
    public.attachments, public.attachment_analyses FROM PUBLIC, anon, authenticated;
GRANT ALL ON TABLE public.chats, public.messages, public.ai_request_logs,
    public.attachments, public.attachment_analyses TO service_role;

COMMIT;
