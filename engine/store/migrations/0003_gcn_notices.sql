-- Every cosmic alert message, so updates and withdrawals are understood in any order.
CREATE TABLE gcn_notices (
    id INTEGER PRIMARY KEY,
    alert TEXT NOT NULL,
    issued TEXT NOT NULL,
    kind TEXT NOT NULL,
    topic TEXT NOT NULL,
    received_at TEXT NOT NULL,
    body TEXT NOT NULL,
    UNIQUE (alert, issued, kind)
);
