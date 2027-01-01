# Legacy Test Scripts

These 19 standalone test scripts were archived from the repository root during the `mivi/` package reorganization. They are intentionally placed in a folder without `__init__.py` so `python -m unittest discover -s tests` runs only the clean, mocked regression suite in `tests/`.

Run individual scripts only after reviewing them, since some older scripts predate the `mivi.*` package layout and current mock fixtures.
