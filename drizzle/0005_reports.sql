CREATE TABLE IF NOT EXISTS report_definition (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  recipients TEXT NOT NULL,
  scope TEXT NOT NULL,
  days INTEGER NOT NULL,
  cadence TEXT NOT NULL,
  wall TEXT NOT NULL,
  next_due INTEGER,
  enabled INTEGER NOT NULL,
  revision INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS report_due ON report_definition (enabled,next_due);

CREATE TABLE IF NOT EXISTS report_delivery (
  id TEXT PRIMARY KEY,
  report_id TEXT NOT NULL,
  name TEXT NOT NULL,
  recipients TEXT NOT NULL,
  sender TEXT NOT NULL,
  trigger TEXT NOT NULL,
  due INTEGER,
  started INTEGER NOT NULL,
  finished INTEGER,
  status TEXT NOT NULL,
  detail TEXT NOT NULL DEFAULT '',
  UNIQUE (report_id,due)
);
CREATE INDEX IF NOT EXISTS report_delivery_recency ON report_delivery (started DESC);
