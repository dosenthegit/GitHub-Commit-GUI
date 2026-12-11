CREATE TABLE IF NOT EXISTS schedule_runner (
  host TEXT NOT NULL,
  channel TEXT NOT NULL,
  token_hash BLOB NOT NULL UNIQUE,
  last_seen INTEGER,
  PRIMARY KEY (host, channel)
);
CREATE TABLE IF NOT EXISTS schedule_plan (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  action TEXT NOT NULL,
  packages TEXT NOT NULL,
  targets TEXT NOT NULL,
  wall TEXT NOT NULL,
  repeat TEXT NOT NULL,
  window_minutes INTEGER NOT NULL,
  parallel INTEGER NOT NULL,
  next_due INTEGER,
  cancelled INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS schedule_run (
  id TEXT PRIMARY KEY,
  plan_id TEXT NOT NULL REFERENCES schedule_plan(id),
  due INTEGER NOT NULL,
  deadline INTEGER NOT NULL,
  UNIQUE (plan_id, due)
);
CREATE TABLE IF NOT EXISTS schedule_result (
  run_id TEXT NOT NULL REFERENCES schedule_run(id),
  host TEXT NOT NULL,
  hostname TEXT NOT NULL,
  channel TEXT NOT NULL,
  state TEXT NOT NULL,
  started INTEGER,
  finished INTEGER,
  report TEXT,
  PRIMARY KEY (run_id, host)
);
CREATE INDEX IF NOT EXISTS schedule_ready ON schedule_result(host, state, channel);
CREATE INDEX IF NOT EXISTS schedule_runs ON schedule_run(due DESC);
