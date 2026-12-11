CREATE TABLE IF NOT EXISTS agent_enrollment (
  host TEXT NOT NULL,
  channel TEXT NOT NULL,
  token_hash BLOB UNIQUE NOT NULL,
  fingerprint TEXT NOT NULL,
  expires INTEGER NOT NULL,
  PRIMARY KEY(host,channel)
);
CREATE TABLE IF NOT EXISTS agent_identity (
  host TEXT NOT NULL,
  channel TEXT NOT NULL,
  fingerprint TEXT NOT NULL,
  PRIMARY KEY(host,channel)
);
