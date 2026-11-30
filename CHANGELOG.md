# Changelog

All notable changes to this project are listed here, newest first. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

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
