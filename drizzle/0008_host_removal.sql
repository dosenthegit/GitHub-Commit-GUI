CREATE TABLE IF NOT EXISTS host_removal (
  id TEXT PRIMARY KEY,
  host TEXT NOT NULL UNIQUE,
  hostname TEXT NOT NULL,
  requested INTEGER NOT NULL,
  finished INTEGER
);
CREATE TABLE IF NOT EXISTS host_removal_channel (
  removal_id TEXT NOT NULL REFERENCES host_removal(id),
  channel TEXT NOT NULL,
  state TEXT NOT NULL,
  detail TEXT NOT NULL DEFAULT '',
  updated INTEGER NOT NULL,
  PRIMARY KEY(removal_id,channel)
);
