# drhome-slides

Two things live in this repo:
- Slide/carousel generators (`render.py`, `slides/`, `wealth/`, `content.json`, `fonts/`).
- **PostPilot** (`postpilot/`): the self-hosted auto poster. Its own `postpilot/CLAUDE.md` has the
  stack, commands and conventions; read it before working there.

## Rules for every change
- Never commit secrets. Secrets live only in `.env` files, which are git-ignored. Never edit `.env`.
- Plan before touching more than 2 files.
- Generated output (`output/`, `wealth/output/`) is not committed.
