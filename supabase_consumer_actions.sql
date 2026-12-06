BEGIN;

CREATE TABLE IF NOT EXISTS public.consumer_cases (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    access_token_hash text NOT NULL CHECK (access_token_hash ~ '^[0-9a-f]{64}$'),
    title text NOT NULL CHECK (char_length(title) BETWEEN 1 AND 160),
    status text NOT NULL DEFAULT 'draft'
        CHECK (status IN ('draft', 'ready', 'submitted', 'in_review', 'resolved', 'closed')),
    reference_number text,
    submitted_on date,
    next_step text,
    follow_up_on date,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS public.consumer_case_evidence (
    id uuid PRIMARY KEY,
    case_id uuid NOT NULL REFERENCES public.consumer_cases(id),
    kind text NOT NULL CHECK (kind IN ('invoice', 'receipt', 'photo', 'correspondence', 'other')),
    filename text NOT NULL CHECK (char_length(filename) BETWEEN 1 AND 160),
    media_type text NOT NULL CHECK (media_type IN ('application/pdf', 'image/jpeg', 'image/png', 'image/webp')),
    size_bytes integer NOT NULL CHECK (size_bytes BETWEEN 1 AND 8388608),
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS consumer_case_evidence_case_created_idx
    ON public.consumer_case_evidence (case_id, created_at DESC, id);

ALTER TABLE public.consumer_cases ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.consumer_case_evidence ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON TABLE public.consumer_cases, public.consumer_case_evidence FROM PUBLIC, anon, authenticated;
GRANT SELECT, INSERT, UPDATE ON TABLE public.consumer_cases TO service_role;
GRANT SELECT, INSERT ON TABLE public.consumer_case_evidence TO service_role;

INSERT INTO storage.buckets (id, name, public, file_size_limit, allowed_mime_types)
VALUES ('consumer-case-evidence', 'consumer-case-evidence', false, 8388608,
        ARRAY['application/pdf', 'image/jpeg', 'image/png', 'image/webp'])
ON CONFLICT (id) DO UPDATE
SET public = false, file_size_limit = EXCLUDED.file_size_limit, allowed_mime_types = EXCLUDED.allowed_mime_types;

COMMIT;
