ALTER TABLE schedule_result ADD COLUMN reservation TEXT;
ALTER TABLE schedule_result ADD COLUMN reservation_expires INTEGER;

PRAGMA user_version=2;
