-- Scout (experimental): fit verdicts of a chat model on new postings for one private profile,
-- and the owner's yes/no on each. The profile itself is never stored, only a key derived from it.
CREATE TABLE scout_runs (
    id            bigserial   PRIMARY KEY,
    started_at    timestamptz NOT NULL DEFAULT now(),
    finished_at   timestamptz,
    status        text        NOT NULL DEFAULT 'running' CHECK (status IN ('running','ok','failed')),
    provider      text        NOT NULL,
    model         text        NOT NULL,
    candidates    integer,     -- postings gathered for this run
    triaged       integer,     -- verdicts stored
    errors        integer,     -- postings the model failed on (retried by a later run)
    input_tokens  bigint,
    output_tokens bigint,
    note          text         -- e.g. "stopped: token budget reached"
);
CREATE TABLE scout_items (
    id            bigserial   PRIMARY KEY,
    run_id        bigint      NOT NULL REFERENCES scout_runs (id),
    posting_id    bigint      NOT NULL REFERENCES postings (id),
    content_hash  text        NOT NULL,   -- the posting text the verdict was made for
    verdict_key   text        NOT NULL,   -- profile summary + prompt version (see scout/triage.py)
    fit           text        NOT NULL CHECK (fit IN ('strong','possible','no')),
    summary       text        NOT NULL,   -- the model's one or two sentences
    quotes        text[]      NOT NULL DEFAULT '{}',  -- posting lines copied by code
    input_tokens  integer     NOT NULL DEFAULT 0,
    output_tokens integer     NOT NULL DEFAULT 0,
    created_at    timestamptz NOT NULL DEFAULT now(),
    decision      text        CHECK (decision IN ('yes','no')),  -- the owner's answer; NULL = open
    decided_at    timestamptz,
    UNIQUE (posting_id, content_hash, verdict_key)
);
CREATE INDEX scout_items_created_idx ON scout_items (created_at DESC);
