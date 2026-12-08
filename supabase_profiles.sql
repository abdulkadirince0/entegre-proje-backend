BEGIN;

CREATE TABLE IF NOT EXISTS public.profiles (
    id uuid PRIMARY KEY REFERENCES auth.users(id) ON DELETE CASCADE,
    full_name text CHECK (char_length(full_name) BETWEEN 1 AND 120),
    email text,
    age smallint CHECK (age BETWEEN 1 AND 120),
    gender text CHECK (char_length(gender) BETWEEN 1 AND 120),
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);

ALTER TABLE public.profiles ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON public.profiles FROM PUBLIC, anon, authenticated;
GRANT SELECT ON public.profiles TO authenticated, service_role;

DROP POLICY IF EXISTS profiles_read_own ON public.profiles;
CREATE POLICY profiles_read_own ON public.profiles
    FOR SELECT TO authenticated
    USING (id = (SELECT auth.uid()));

-- This function runs as its caller. Only the migration owner and the
-- trigger below need to execute it.
CREATE OR REPLACE FUNCTION public.sync_profile_from_auth_user(
    auth_user_id uuid, auth_email text, metadata jsonb, auth_created_at timestamptz
)
RETURNS void
LANGUAGE sql
SET search_path = ''
AS $$
    INSERT INTO public.profiles (id, full_name, email, age, gender, created_at)
    VALUES (
        auth_user_id,
        CASE WHEN jsonb_typeof(metadata -> 'full_name') = 'string'
             THEN NULLIF(left(btrim(metadata ->> 'full_name'), 120), '') END,
        auth_email,
        CASE WHEN (metadata ->> 'age') ~ '^([1-9][0-9]?|1[01][0-9]|120)$'
             THEN (metadata ->> 'age')::smallint END,
        CASE WHEN jsonb_typeof(metadata -> 'gender') = 'string'
             THEN NULLIF(left(btrim(metadata ->> 'gender'), 120), '') END,
        COALESCE(auth_created_at, now())
    )
    ON CONFLICT (id) DO UPDATE SET
        full_name = EXCLUDED.full_name,
        email = EXCLUDED.email,
        age = EXCLUDED.age,
        gender = EXCLUDED.gender,
        updated_at = now()
    WHERE (profiles.full_name, profiles.email, profiles.age, profiles.gender)
          IS DISTINCT FROM
          (EXCLUDED.full_name, EXCLUDED.email, EXCLUDED.age, EXCLUDED.gender);
$$;

CREATE OR REPLACE FUNCTION public.handle_auth_profile_sync()
RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = ''
AS $$
BEGIN
    PERFORM public.sync_profile_from_auth_user(
        NEW.id, NEW.email, NEW.raw_user_meta_data, NEW.created_at
    );
    RETURN NEW;
END;
$$;

REVOKE ALL ON FUNCTION public.sync_profile_from_auth_user(uuid, text, jsonb, timestamptz)
    FROM PUBLIC, anon, authenticated;
REVOKE ALL ON FUNCTION public.handle_auth_profile_sync() FROM PUBLIC, anon, authenticated;

DROP TRIGGER IF EXISTS sync_auth_profile ON auth.users;
CREATE TRIGGER sync_auth_profile
    AFTER INSERT OR UPDATE OF email, raw_user_meta_data ON auth.users
    FOR EACH ROW EXECUTE FUNCTION public.handle_auth_profile_sync();

SELECT public.sync_profile_from_auth_user(id, email, raw_user_meta_data, created_at)
FROM auth.users;

COMMIT;
