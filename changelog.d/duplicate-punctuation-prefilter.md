### Fixed

- **Hybrid duplicate scans find copies whose titles differ only in punctuation.** `The Book!` and `The Book` by the same author were dropped by the SQL prefilter before the comparison that treats them as the same title, so the duplicate count after dismissing a group could be too low.
