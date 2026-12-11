ALTER TABLE schedule_plan ADD COLUMN revision INTEGER NOT NULL DEFAULT 0;
ALTER TABLE schedule_plan ADD COLUMN deleted INTEGER NOT NULL DEFAULT 0;

ALTER TABLE schedule_run ADD COLUMN name TEXT NOT NULL DEFAULT '';
ALTER TABLE schedule_run ADD COLUMN action TEXT NOT NULL DEFAULT '';
ALTER TABLE schedule_run ADD COLUMN packages TEXT NOT NULL DEFAULT '[]';
ALTER TABLE schedule_run ADD COLUMN parallel INTEGER NOT NULL DEFAULT 1;

UPDATE schedule_run
SET (name, action, packages, parallel) = (
  SELECT p.name, p.action, p.packages, p.parallel FROM schedule_plan p WHERE p.id = schedule_run.plan_id
);

PRAGMA user_version=1;
