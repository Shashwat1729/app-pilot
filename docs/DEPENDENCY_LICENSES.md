# Dependency license review (2026-11-25)

Method: `scripts/licenses.py` (Python, full venv incl. dev tools; raw output in `docs/licenses-python.txt`) and `license-checker-rseidelsohn --production` (npm). Re-run before each release.

**Python:** MIT, BSD, Apache-2.0, PSF and similar permissive licenses, plus two MPL-2.0 packages (`certifi`, `pathspec`). MPL-2.0 is file-level copyleft; we use both unmodified as libraries, which imposes no obligation on AppPilot's own code. No GPL/AGPL found.

**npm (production):** MIT, Apache-2.0, ISC, BSD-3-Clause, 0BSD, plus:
- `@img/sharp-win32-x64` — Apache-2.0 AND LGPL-3.0-or-later (the bundled libvips binary). Pulled in by Next.js image optimisation; dynamically used as an unmodified binary, which LGPL permits. AppPilot does not use image optimisation; if LGPL is unacceptable for your distribution, set `images.unoptimized` and drop the package.
- `caniuse-lite` — CC-BY-4.0 (data; attribution is satisfied by keeping its package notice).

**Browsers:** Playwright downloads Chromium at install time (BSD-style + bundled third-party licenses); it is not redistributed in this repository.

This is an engineering review, not legal advice.
