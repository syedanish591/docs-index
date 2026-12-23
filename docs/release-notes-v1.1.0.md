# docs-index v1.1.0: release notes (draft, filled in as milestone 11 lands)

Local GUI: `docs-index ui`. See [the plan](plans/m11-local-gui.md) and [ADR 0013](adr/0013-local-gui.md).
Features and the README section are written in PR E.

## Bug fixes

- **A folder that goes missing no longer empties its index.** `Syncer` (used by `docs-index watch`,
  `docs-index serve --watch` and the app) now checks that its folder exists before every scan. Before, an
  unplugged drive, an unmounted share or a renamed folder looked empty, and the next scan deleted every
  document from the index; the folder had to be indexed again from scratch. Now the scan is skipped, the index
  is kept, and syncing resumes when the folder returns. (PR #25)
- **Restarting right after stopping the app works.** `docs-index ui` could fail with "Address already in
  use" for up to a minute after Ctrl+C; the listener now reuses a port left in `TIME_WAIT` (and still refuses
  one another program is listening on). (PR #25)

## Known limitations carried into this release

- `docs-index index` can use about 1.6 GB of memory on long passages ([limitations.md](limitations.md), item 24).
