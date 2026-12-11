CREATE TABLE IF NOT EXISTS runner_inventory (
  host TEXT NOT NULL,
  channel TEXT NOT NULL,
  received INTEGER NOT NULL,
  update_state TEXT NOT NULL,
  total INTEGER NOT NULL,
  payload TEXT NOT NULL,
  PRIMARY KEY (host, channel)
);
