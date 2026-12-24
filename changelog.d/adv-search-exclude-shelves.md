### Fixed

- **Excluding shelves in Advanced Search now excludes books that are also on another shelf, and shelf membership no longer duplicates counts or pages.** The shelf filter previously used a row-level outer join against `book_shelf_link`, which kept excluded books whenever they also appeared on another shelf and multiplied result rows for books on multiple shelves. It now uses `EXISTS` / `NOT EXISTS` checks scoped to shelves visible to the current reader.
