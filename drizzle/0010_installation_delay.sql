ALTER TABLE schedule_plan ADD COLUMN host_delay_minutes INTEGER NOT NULL DEFAULT 0;
ALTER TABLE schedule_run ADD COLUMN host_delay_minutes INTEGER NOT NULL DEFAULT 0;
ALTER TABLE schedule_result ADD COLUMN target_order INTEGER NOT NULL DEFAULT 0;
