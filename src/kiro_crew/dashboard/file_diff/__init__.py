"""Any-size, any-format file diffs for the dashboard's file viewer.

The gateway computes every diff the viewer shows: a request names a file and a
base, the engine turns both sides into comparable text (or serves them as media),
runs git's own diff over them and keeps the result in a content-addressed cache,
so the browser fetches one page of hunks at a time instead of two whole files.

Modules:

- ``formats``    -- detect a file's kind and turn one side into diffable text.
- ``blob_store`` -- whole before/after snapshots of the files a chat turn changed.
- ``engine``     -- the diff computation, its cache and the hunk index.
- ``handlers``   -- the ``/api/file-diff/*`` routes.
"""
