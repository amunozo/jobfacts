-- Scout explorer (experimental): boards the scout found and added by itself, and its runs.
CREATE TABLE scout_explorations (
    id            bigserial   PRIMARY KEY,
    started_at    timestamptz NOT NULL DEFAULT now(),
    finished_at   timestamptz,
    status        text        NOT NULL DEFAULT 'running' CHECK (status IN ('running','ok','failed')),
    provider      text        NOT NULL,
    model         text        NOT NULL,
    steps         integer,     -- model calls
    searches      integer,
    probes        integer,
    added         integer,
    input_tokens  bigint,
    output_tokens bigint,
    note          text,        -- why the loop ended, e.g. "stopped: step limit reached"
    report        text         -- the model's closing text (shown on the page, cut to 2000 chars)
);
CREATE TABLE scout_boards (
    id             bigserial   PRIMARY KEY,
    exploration_id bigint      NOT NULL REFERENCES scout_explorations (id),
    name           text        NOT NULL,
    ats            text        NOT NULL,
    board_id       text        NOT NULL,
    extra          jsonb       NOT NULL DEFAULT '{}',
    reason         text        NOT NULL,   -- the model's sentence, why this employer
    postings_seen  integer     NOT NULL,   -- counted by code when the board was probed
    swiss_seen     integer     NOT NULL,
    sample_titles  text[]      NOT NULL DEFAULT '{}',
    status         text        NOT NULL DEFAULT 'added' CHECK (status IN ('added','removed')),
    added_at       timestamptz NOT NULL DEFAULT now(),
    removed_at     timestamptz,
    UNIQUE (ats, board_id)
);
