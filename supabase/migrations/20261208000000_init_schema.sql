-- Migration inicial: criação dos enums e tabelas do Calotiei
-- Compatível com Supabase / PostgreSQL 15+

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_type WHERE typname = 'loan_request_status') THEN
        CREATE TYPE public.loan_request_status AS ENUM ('pending', 'approved', 'denied');
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_type WHERE typname = 'loan_status') THEN
        CREATE TYPE public.loan_status AS ENUM ('open', 'in progress', 'paid');
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_type WHERE typname = 'installments_status') THEN
        CREATE TYPE public.installments_status AS ENUM ('open', 'partially_paid', 'paid');
    END IF;
END
$$;

CREATE TABLE IF NOT EXISTS public.users (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    name VARCHAR NULL,
    phone VARCHAR NOT NULL,
    email VARCHAR NULL,
    notes TEXT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS public.loan_request (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    "userId" UUID NOT NULL REFERENCES public.users(id),
    "requestAmount" NUMERIC NOT NULL,
    "pixKey" VARCHAR NOT NULL,
    "installmentCount" BIGINT NULL,
    "firstDueDate" DATE NULL,
    description TEXT NULL,
    status public.loan_request_status NOT NULL DEFAULT 'pending',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    "approvedAt" TIMESTAMPTZ NULL,
    "deniedAt" TIMESTAMPTZ NULL
);

CREATE TABLE IF NOT EXISTS public.loans (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    "loanRequestId" UUID NOT NULL UNIQUE REFERENCES public.loan_request(id),
    "principalAmount" NUMERIC NOT NULL,
    "totalToReceive" NUMERIC NOT NULL,
    "amountReceived" NUMERIC NOT NULL DEFAULT 0.00,
    "loadDate" DATE NOT NULL,
    notes TEXT NULL,
    status public.loan_status NOT NULL DEFAULT 'open'
);

CREATE TABLE IF NOT EXISTS public.installments (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    "loanId" UUID NOT NULL REFERENCES public.loans(id),
    number INTEGER NOT NULL,
    amount NUMERIC NOT NULL,
    "dueDate" DATE NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    status public.installments_status NOT NULL DEFAULT 'open'
);

CREATE TABLE IF NOT EXISTS public.payments (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    "installmentId" BIGINT NOT NULL REFERENCES public.installments(id),
    amount NUMERIC NOT NULL,
    "receivedAt" DATE NULL,
    "receiptKey" TEXT NOT NULL,
    description TEXT NULL,
    "senderPixKey" TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_loan_request_user_id ON public.loan_request ("userId");
CREATE INDEX IF NOT EXISTS idx_installments_loan_id ON public.installments ("loanId");
CREATE INDEX IF NOT EXISTS idx_payments_installment_id ON public.payments ("installmentId");
