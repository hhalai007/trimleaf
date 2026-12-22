# Contributing

Thank you! Bug reports, phone compatibility notes and pull requests are all welcome.

## Reporting a bug

Say which phone, Android version and Trimleaf version you use. If you paste `dumpsys` output, **remove private details
first**: app lists, account names, file names and addresses.

## Working on the code

```
pip install -e .[dev]
python -m pytest
```

- Put parsing in `parsers.py` as a pure function, with a test based on real output (with private details removed).
- Anything that changes the phone needs a confirmation, a clear result and, where possible, an undo.
- Never treat missing data as zero.

**Live tests** (`tests/test_live*.py`) delete things, so they only accept an emulator. Set `LIVE_EMULATOR` (such as
`emulator-5554`), `LIVE_APKS` and `LIVE_MEDIA`; each file explains what it needs.

**Pictures:** `python branding/build.py` renders the logo and icons, `python docs/make_screenshots.py` the screenshots.

**Building the exe:** `pyinstaller packaging/trimleaf.spec`

**Releasing:** raise `VERSION` in `trimleaf/about.py`, update `CHANGELOG.md`, and push a tag such as `v1.0.1`.

Contributions are accepted under the project's licence, GPL-3.0-or-later.
