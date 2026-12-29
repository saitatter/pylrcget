# Release notes

Each change updates the `Unreleased` section of `CHANGELOG.md` with a short
English entry under Features, Fixes, Refactors, Docs or CI & Build. Explain the
outcome for users, grouping related changes. Keep emoji out of these files.
Fixes and Refactors apply to published behavior; update the original Features
entry for corrections to unreleased work.

Preview with `python tools/release.py` on an up-to-date `main`, then add
`--push`. It needs `pip install -e ".[release]"`, the GitHub CLI and a git login
that may push to `main`. It pushes the version commit and its tag; the tag starts
the Release workflow, which publishes only after the tests and every package have
passed. If the workflow fails for a reason outside the code, run it again on
GitHub. Conventional commits determine the version. The changelog template moves the reviewed Unreleased entries under
the new version and date, preserves historical entries, and leaves an empty
Unreleased section. Semantic-release commits the changelog and package version
before creating the tag. Do not bump versions or tag by hand.

The release description contains `Changes since last release:`, a short
summary, a separator, and `What's Changed`: every non-merge commit in the tag
range once, oldest first, with author and commit links. GitHub supplies new
contributor credits and the comparison link. The default summary comes from
the released changelog entries; an optional editorial summary can be recorded
in `docs/release-summaries.json`, keyed by release tag with a `summary` list.

Preview with `python tools/release_notes.py --tag vX.Y.Z`; apply to an existing
release with `--write`. This changes only the release description, not tags,
assets or package versions. The Release workflow applies it automatically.
The GitHub CLI must be authenticated and release tags/history available locally.

## Personalized artwork

Each release opens with the PyLrcGet music-studio banner. Customize up to six
short highlight objects (`{"emoji": "...", "text": "..."}`) in the release tag's `items` array in
`docs/release-summaries.json`; its `summary` array remains the release description.
The artwork adds the version, date, previous version, commit count, contributors,
referenced issues addressed, open issues and stars. Human contributor accounts
are deduplicated across Git author aliases; bots are excluded from that count.
Repository counters are reconstructed for the publication instant. Open issues
use creation dates plus closure/reopening events, excluding pull requests. Stars
count currently surviving stargazers whose star date precedes publication, as in
Collectarr; GitHub cannot recover stars later withdrawn. The release description
states that limitation. Snapshots store both `metrics_as_of` (the publication
instant) and `metrics_captured_at` (when the API history was retrieved). Preview
mode uses the current instant.

Install rendering dependencies with `pip install -e ".[release]"`. Preview local
work without creating a tag or publishing anything:

```powershell
python tools/release_banner.py --tag v1.16.0 --preview --out "$env:TEMP/pylrcget-preview.webp"
```

Use `--set item_1="Custom highlight"` and `--set emoji_1="..."` to override a row, or `--set stars=42`
to override a numeric field in a local preview. The output includes a JSON snapshot.
Render that snapshot again without GitHub access with `--data snapshot.json`.

The Release workflow invokes `release_notes.py --banner --write`. It stores the
WebP and JSON snapshot on the orphan `release-banners` branch, then links the image
at its immutable commit in the release description. Emoji revisions use
`vX.Y.Z-emoji.webp` and a matching JSON snapshot, preserving earlier artwork. The artwork does not appear in
the application downloads. Existing per-tag artwork is reused, never overwritten.
Keep this branch and its history: removing it can break past release images.
The GitHub Actions token creates and updates that branch, so it must stay outside
branch rules that require pull requests. No personal token is needed.

## Historical release descriptions

All 32 published releases from v0.1.0 through v1.15.0 have reviewed English
summaries and compact banner highlights in `docs/release-summaries.json`.
Descriptions use the same complete non-merge commit history and contributor
credits as new releases. Reformatting a release changes its description and adds
immutable artwork on `release-banners`; release tags, dates, titles and download
assets stay intact.

Emoji are pinned Noto Emoji PNG artwork (Apache-2.0), stored locally with source
hashes and license under `docs/assets/release-banner/emoji`. Rendering snapshots
needs no font emoji support or network access. Emoji appear on artwork only;
release-description headings and change lists remain plain text.

## Download architecture names

Future downloads use `pylrcget-windows-x64-*`, `pylrcget-linux-x64-*` and
`pylrcget-macos-arm64-*` names. The build verifies its target architecture before
packaging. No x86 or universal macOS build is implied. Existing published asset
names are unchanged.

The updater prefers the native architecture and rejects another architecture.
Future releases also retain the three previous installer names as labeled aliases
of the same installer bytes, allowing already-installed versions that match exact
filenames to update. These aliases do not represent additional CPU architectures.
