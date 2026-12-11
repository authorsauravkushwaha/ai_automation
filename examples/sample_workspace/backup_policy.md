# Backup Policy

## Schedule
- Database backups run every day at 02:00 UTC.
- File storage backups run every day at 03:00 UTC.

## Retention
- Daily backups are kept for 14 days.
- Weekly backups are kept for 8 weeks.

## Restore test
- A restore test is performed on the first Monday of each month.
- The on-call engineer documents the result in the operations log.
