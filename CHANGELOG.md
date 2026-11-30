# Changelog

All notable changes to this project are listed here, newest first. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [0.1.3]

### Added
- You can change the web page password on the page itself: **Change password** on the home page.
  It asks for the current password, then the new one twice, and logs everyone out.

### Changed
- `SENDER_PASSWORD` is now used only when its value is new. A password changed on the page is no
  longer put back at the next start while the setting is still there. Setting a different value
  still resets the password, which is the way back in if it is forgotten.

## [0.1.2]

### Added
- Every image and every running container now says which version it is. The Sender and the
  Keeper print it as the first line of their log, `rbs-sender --version` and `rbs-keeper
  --version` print it, and the Sender's web page shows it small at the bottom of every page,
  including the login page.
- Images carry their version and the commit they were built from as labels.
- Releases are made by one script, `scripts/release.sh`, so each release has its own version tag
  (for example `0.1.2` and `0.1`) as well as `latest`, and a GitHub release with these notes.

## [0.1.1]

### Added
- `MAX_TRANSFER_SPEED_MBPS` on the Keeper: the most backup speed, in megabits per second. Empty
  means no limit. It applies on every start.
- README sections on network security, what gets backed up and what does not, and files that
  change during a backup.

### Changed
- The README is now a user guide: install, first steps, settings, updating, security and
  troubleshooting. Developer notes moved to `docs/development.md`.

## [0.1.0]

First test release.

- The Sender, with its web page, encrypts your files on the fly and shares the encrypted view
  over a private WireGuard tunnel.
- The Keeper, with Backup Controller v0.5.0, keeps dated, locked backups.
- Pairing with a one-time code, and the restore command with the recovery kit.
- Images for x86 (amd64) and ARM (arm64).
