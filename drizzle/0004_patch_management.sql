CREATE TABLE IF NOT EXISTS patch_management_request (
  id TEXT PRIMARY KEY,
  fingerprint TEXT NOT NULL,
  plan_id TEXT NOT NULL REFERENCES schedule_plan(id)
);
