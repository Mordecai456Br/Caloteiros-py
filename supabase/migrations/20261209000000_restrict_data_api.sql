-- O backend usa uma conexão PostgreSQL direta; estas tabelas não usam a Data API.
REVOKE ALL PRIVILEGES ON TABLE
    public.users, public.loan_request, public.loans, public.installments, public.payments
    FROM PUBLIC;

DO $$
DECLARE
    api_role name;
BEGIN
    FOR api_role IN
        SELECT rolname FROM pg_roles WHERE rolname IN ('anon', 'authenticated')
    LOOP
        EXECUTE format(
            'REVOKE ALL PRIVILEGES ON TABLE
             public.users, public.loan_request, public.loans, public.installments, public.payments
             FROM %I', api_role
        );
    END LOOP;
END
$$;
