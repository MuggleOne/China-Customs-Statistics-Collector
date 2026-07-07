# Changelog

## Unreleased

### Added

- Automatically split an oversized single-commodity query by month range.
- Recursively divide an annual query into half-year, quarter, and monthly tasks until each export contains no more than 10,000 records.
- Include the month range in generated task IDs and raw CSV filenames to prevent collisions between period-specific exports.
- Migrate existing state files by adding missing month-range fields without resetting completed work.
- Preserve month ordering when merging period-split CSV files.
- Validate configured month ranges with `1 <= start_month <= end_month <= 12`.
- Add unit tests for month splitting, single-month limits, generated URLs, and legacy-state migration.

### Compatibility

- Existing completed batches remain valid and are not downloaded again.
- Existing state files continue to use state format version 1 and are upgraded in place when the collector resumes.
- Legacy raw CSV filenames without month ranges remain merge-compatible.
