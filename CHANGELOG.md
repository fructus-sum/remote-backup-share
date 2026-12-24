# Changelog

All notable changes to this project are listed here, newest first. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [0.1.26] - Unreleased

### Added

- You can download a Keeper's logs from your Sender to find out why a copy failed.
- The Keeper keeps its own log through restarts and updates.

### Changed

- Log downloads are on after the update. The Keeper's owner can switch them off by setting
  `ALLOW_LOG_DOWNLOAD` to `no` and restarting the Keeper.
- The Keeper uses Backup Controller 0.7.7.

## [0.1.25] - 2026-12-23

### Added

- The Sender can send you a message by email, ntfy or Telegram: when a Keeper's backups don't
  match your keys, a Keeper is out of reach or a backup could not be confirmed, and as a reminder
  to save and test your recovery kit. Set it up on the new **Notifications** page.
- The Sender says why the last copy to a Keeper failed.

### Changed

- Keeper uses Backup Controller 0.7.6.

### Fixed

- A backup that failed because the shared folder dropped out for a while during the night is now
  tried again every 15 minutes, as it should be. (Backup Controller 0.7.5)
- After a busy night the Sender could show "No copy yet." for a Keeper that has copies. It now
  shows the last copy. (Backup Controller 0.7.6)
- A slow notification that got through late is no longer sent a second time.
- The arrow buttons on the remote screen's key bar work in screens that use them to move around.

## [0.1.24] - 2026-12-15

### Added

- Each Keeper's page on the Sender has **Free space warnings**: when the Keeper warns that space
  is running short, and how much it keeps free. Change them with a code the Keeper emails.
- The Sender and Keeper have their own icons on Unraid's Docker page.
- The Sender's web page shows the project logo.

### Changed

- A Keeper now warns when less than 10% of its space is left (it was 20%), and keeps 5% free
  (it was 10%). A Keeper set up before this release moves to these levels once, at its first
  start after the update, unless its levels were changed.
- The Keeper uses Backup Controller 0.7.4.

## [0.1.23] - 2026-12-14

### Added

- Each Keeper's page has a **Run missed backups** button to retry missed or failed backups.

### Changed

- The Keeper's log now has a time on every line, names each folder instead of a code, shows
  sizes in the same units as the settings (GB) and hides routine messages from the backup
  program. The size limit is only mentioned when it changed.
- The Sender's log says once, not twice, when a Keeper can no longer be reached, and the first
  line of both logs has a time.

### Fixed

- Home shows when a folder missed its latest copy or a Keeper needs its owner's attention.
- A backup that loses the Sender's share in the middle of a copy (for example when the Sender's
  internet address changes at night) is tried again every 15 minutes, and the Keeper's owner is
  only emailed if it is still failing after 3 hours. The Keeper uses Backup Controller 0.7.3.

## [0.1.22] - 2026-12-13

### Added

- Choose **Hide** on notices on Home and **Your files**. A hidden notice comes back when the
  situation changes. **Show them again** brings back all hidden notices. Setup steps stay
  visible. The notice that every Keeper has the new address goes away after a day.

### Changed

- The Keeper now uses Backup Controller 0.7.2. It keeps the mail server's reason when email
  fails, a confirmed email code no longer counts towards the limit of three requests an hour,
  and it emails at once when a backup stopped by a power cut starts again.
- The remote screen keeps running on the Keeper when you leave the page or after 30 minutes
  without typing. A backup or setup step started there carries on, and reopening the screen
  takes you back to it. Quitting from the remote screen ends it.
- **Your files** shows the paths of links that could not be copied, grouped by folder. Links
  left out by a skip rule no longer count.
- Sender and Keeper logs start each line with the date and time. They show pairing and setup
  steps, their results and reasons for failures, when Keepers connect, go quiet or come back,
  and the owner's actions on the web page. Passwords, codes, keys and file names are never logged.
- Routine messages from the programs that handle encryption and sharing are hidden. Their
  warnings and errors are still shown. The logs show the link count only when it changes and
  hide the backup program's own hold message, the sudo check and a file sharing start-up warning.
- The troubleshooting guide covers pairing with older Senders, finding the mail server's
  reason for a failed test email, reading logs and what to do if a speed limit still fails.

### Fixed

- The Sender's pairing reply reaches the Keeper before the private connection switches over.
  Older Senders could lose the reply and leave the code unavailable for up to 25 minutes.
- The Keeper explains when a pasted pairing code is missing its `RBS1-` start.
- The email page says “Too many test emails in the last hour” when the Keeper's limit of
  three test emails an hour is reached.
- The removed-folder notice clears when no Keeper still has the old backup job. It names
  Keepers that still have the job and those that could not be checked.
- Speed limits now work on Unraid and other systems that need a second way to set the limit.
  If neither way works, the log says so in one line.
- New Sender folders reach every Keeper automatically. If a folder still does not appear
  on a Keeper, its log names the folder and the Keeper tries again.

### Security

- Both container images use an up-to-date base with security updates.

## [0.1.21]

### Changed

- The Keeper now uses Backup Controller 0.7.0. It is safer when it deletes old copies: a delete that stops half way no longer leaves a half-empty copy behind. It also recovers by itself from a damaged record of past runs, and a copy waiting to be deleted is only removed when the backup disk is there.
- Backup Controller screens and messages now say “pause” and “paused” when backups are paused.

## [0.1.20]

### Changed

- The Keeper now uses Backup Controller 0.6.0.
- The safety-stop page groups files into deleted, changed and new when the Keeper provides those groups.
- You can approve a safety stop on the Sender's web page with a code sent to your alert address.
  Approval on the remote screen now asks for an emailed code too.
- You can set up a Keeper's alert email on the Sender's web page. Use STARTTLS or SSL and
  enter your Sender web password again when saving.
- A new Keeper starts backing up automatically once you confirm the alert address.
- Keepers already waiting on email with a confirmed alert address start backing up after
  the update.

## [0.1.19]

### Added

- You can skip files in a single folder as well as across all folders. The lists can hold up to
  1,000 lines together. You can move or delete a list when its folder is gone.
- Keepers can learn and switch to a new Sender name or port without pairing again. A Keeper
  that missed the change can use the `SENDER_ADDRESS` setting.

## [0.1.18]

### Fixed
- The Done button on the remote screen no longer covers part of the screen; it now sits just above it.
- The remote screen leaves keyboard focus where it is when it opens. Press F6 while typing
  on the remote screen to return to Done.
- Screen readers can tell the Copy buttons apart and read the recovery kit check error with
  the field. The pause link now comes first after the heading on pages that update automatically.

## [0.1.17]

### Changed
- Home shows backup status, what needs your attention, and the last known copy for each folder.
  You can pause automatic updates. The first-start password reminder appears only on Home.
- Keepers lists your Keepers and waiting codes. Open a Keeper to see its backups, take the
  next step or remove it. Copy one message with the pairing code and steps for your friend.
- First run asks whether this is a new setup or a replacement for a lost Sender. A new
  setup asks you to confirm before creating keys, then opens the recovery kit. The rebuild
  form keeps what you pasted if the kit is refused.
- The remote screen guides you through email setup, safety stops and backup settings. The
  safety-stop page puts the counts first and shows the first 20 names with a way to see the rest.
- Your files shows folder backups, Recovery shows your kit and whether it is saved, and
  Account lets you change your password or log out.
- Files to skip asks before restoring the defaults. After saving, the Working page shows
  what the Sender is waiting for and returns to Files to skip when the change is ready.
- Getting files back uses three steps, commands you can copy and a print view.

## [0.1.16]

### Changed
- A new, calmer look for the Sender's web page, and a menu at the top on every page: Home,
  Keepers, Your files, Recovery and Account. After logging out the page says so.

## [0.1.15]

### Fixed
- **The Keeper buttons no longer push the page sideways on a phone.** On a narrow screen they
  now stack inside the Keeper's box.
- The empty yellow bar under the remote screen is hidden until it has something to say.
- The text box for files to skip now shows the whole default list without scrolling.

### Changed
- Easier to use with a screen reader or the keyboard: every page has one main heading and a
  "Skip to the content" link, Log out comes after the page content, error and success messages
  are announced, a field with a problem is marked, and buttons that repeat for each Keeper say
  which Keeper they are for.
- Borders of buttons and fields are darker, and buttons are at least 44 pixels tall.

## [0.1.14]

### Fixed
- **Applying a new list of files to skip no longer restarts the whole Sender.** Before, the
  Sender stopped and Docker started it again, so every Keeper lost its connection for a moment
  (and a Sender without a restart rule stayed stopped). Now only the encrypted view and the
  file share are opened again, as intended.

## [0.1.13]

### Added
- A licence: Remote Backup Share is now free software under the GNU General Public License
  v3.0 or later, the same as Backup Controller.

### Changed
- The Keeper now comes with Backup Controller 0.5.13. Backups of removed jobs, files set aside
  for safety and mirror leftovers can now be booked for deletion from the Keeper's remote screen:
  it needs an emailed code, you get an email at once, and the deletion waits 7 days so it can be
  cancelled. A change on the remote screen that needs an emailed code now works only once the
  email address is confirmed; the steps in the guide already confirm it first. The Keeper also sets its remote screen to look after
  backups only at every start, so it never depends on a default.

### Fixed
- **A Keeper that already has backups is now always noticed** when it is paired with new
  encryption keys, also when one of its folders has no backup yet or is kept as a mirror copy.
  You are asked about starting a new history first, as intended. If a backup folder or the
  settings cannot be read, the Keeper now refuses new keys rather than risk mixing histories,
  and the "new history" change of its settings is saved the same careful way as the menu does.
- **Pairing can finish even if the last reply is lost.** The Keeper asks again (up to three
  times) and the Sender answers again, so you no longer have to remove the Keeper and make a new
  code.
- **A setting changed in the Keeper's menu while its folders are being checked is no longer
  lost.** The check now uses the same careful way of saving as the menu, and tries again 10
  minutes later if the settings changed at the same moment.
- **A new list of files to skip waits for a running backup** (up to 24 hours), instead of
  possibly starting in the middle of it, and the Files to skip page says which Keeper it is
  waiting for. Files left open with no backup running still hold it back for at most about
  three hours.

## [0.1.12]

### Added
- **A list of files to skip.** Common junk (`.DS_Store`, `Thumbs.db`, `*.tmp`, recycle bins and
  similar; the full list is in [The Sender](docs/sender.md#files-to-skip)) is no longer backed up, in any folder and on any
  Keeper. The list is edited on the Sender's web page under **Files to skip**, with a **Restore
  the defaults** button. It applies to existing installs too. A change starts when no Keeper has
  files open and no backup running (files left open with no backup running hold it back for at
  most about three hours) and shows "Waiting to apply" until then. Files you
  start skipping look deleted to the Keepers, so a safety stop may ask you to approve.
- When the list changes, the Sender opens its encrypted view and file share again. The Keepers'
  shares are mounted again by their next folder check (every 10 minutes).

## [0.1.11]

### Changed
- **One backup for each folder.** Every folder directly inside `/data` is now its own backup job
  on every Keeper, named after the folder (for example `photos`), with the usual copies (7 daily,
  4 weekly, 12 monthly). Map each folder as `/data/<name>`. The Sender's web page lists the
  folders, what is not backed up (loose files in `/data`, hidden and recycle-bin folders) and
  folders that were renamed or removed. How many copies are kept, or snapshot or mirror, is
  changed per folder on a Keeper's remote screen (More, Settings, the folder's name).
- **Your friend can see the names of these top folders** (not what is inside them).
- **Updating an existing install is automatic.** The Keeper adds the new jobs and takes the old
  single `sender` job out of its settings. The old backups are kept (not deleted) in the Keeper's
  backup folder. The first backup of each folder after the update is a full copy.
- If the Sender's container is created again (for example after an update), its files get new
  internal numbers and a Keeper's share would show "stale file handle". The Keeper now notices
  this at its next folder check (every 10 minutes) and opens the share again by itself.
- Restore: `rbs-sender restore --name photos` puts the files in `/restored/photos`.

### Added
- The Sender tells its Keepers which folders exist through the tunnel (port 7481, only for paired
  Keepers whose share is offered). A Keeper checks the list strictly and refuses all of it if
  anything looks wrong.

## [0.1.10]

### Changed
- **The Keeper now runs Backup Controller 0.5.9.** What is new for you:
  - A backup that missed because the Sender's share could not be reached is tried again every 15
    minutes until the next planned backup, and you are only emailed if it is still failing after 3
    hours.
  - Before the first backup the Keeper tries out its backup disk, and explains in plain words if
    the disk cannot keep backups.
  - Each job's safety stop limits can be changed on the remote screen: **More > Settings > (the
    job) > Safety stop limits**.
  - The backup screen shows progress and an estimated finish time during a long first backup.
  - The Keeper can only back up the Sender's share folder. Adding a job for any other folder
    (for example the Keeper's own settings or backups) is refused.

## [0.1.9]

### Added
- **An upload speed limit on the Sender.** `MAX_TRANSFER_SPEED_MBPS` now works on the Sender too:
  the most upload speed all backups to all Keepers may use together, in megabits per second, so a
  big first backup does not swamp your own internet. Empty or 0 means no limit. The log says
  "Uploads to Keepers are limited to N Mbit/s in total." or "Uploads to Keepers are not
  speed-limited." The limit is put back whenever the tunnel is set up again. If a Keeper has a
  limit too, the lower one applies. The Keeper's own limit works as before.

## [0.1.8]

### Added
- **Buttons for the remote screen on a phone.** Under the remote screen (and the email step's
  screen) there is a row of buttons: arrows, Enter, Esc, Tab, Backspace, Page Up, Page Down,
  Help, Redraw and **Keyboard** (opens the phone's own keyboard for typing). The text gets
  smaller on a narrow screen so the backup program fits, and a hint asks you to turn the phone
  sideways if it still does not. A normal keyboard and paste work as before.

## [0.1.7]

### Changed
- **The Keeper finds its way back to the Sender on its own.** It checks the tunnel every 30
  seconds. If the Sender has been silent for 3 minutes it logs "Lost contact with the Sender",
  looks the Sender's name up again, and if that is not enough sets the tunnel up again (and
  starts the built-in WireGuard again if it had stopped), waiting longer between tries but never
  giving up. It logs "Back in contact" when it works. A name that cannot be looked up no longer
  holds anything up: the Keeper keeps the last address and says so once.
- The watcher that does this is restarted if it ever stops.
- The Sender starts the built-in WireGuard again if it has stopped, without restarting.
- The Keeper's remote-screen login is stricter: it allows no forwarding of any kind and ignores
  environment settings from the login.

## [0.1.6]

### Added
- **Check my recovery kit.** On the web page, give it your `recovery-kit.txt` (or paste its text,
  or just the master key line from your paper copy) and it tells you whether the kit really
  opens this Sender's backups. It shows no secrets and changes nothing, and only the result is
  logged. A kit can be checked up to 10 times in 10 minutes per login; a failed check does not
  count towards the password lock-out.

### Changed
- While a new Sender waits for you to choose **Start fresh** or **Rebuild**, the commands
  `rbs-sender keeper invite` and `keeper add` now refuse and say to open the web page first.

## [0.1.5]

### Added
- **Rebuild a lost Sender from its recovery kit.** On the web page, choose **Rebuild from your
  recovery kit**, give it `recovery-kit.txt` (or paste its text), and the Sender checks the kit
  and carries on with the same encryption keys. Add each Keeper again with a new code: it accepts
  the Sender and continues its backup history, copying only what changed.

### Changed
- A new Sender no longer makes encryption keys by itself. Everything else starts, and the web
  page asks you to choose **Start fresh** or **Rebuild from your recovery kit**. It then opens the
  encrypted view without a restart. Until you choose, Add a Keeper is not offered. Existing
  Senders are not affected.

## [0.1.4]

### Added
- A Keeper's backups only make sense with the encryption keys they were made with. The Sender
  now remembers a short fingerprint of its keys for each Keeper (it reveals nothing about the
  keys). If the Sender's keys are different at a later start, it stops sharing with that Keeper
  and its row on the web page says so, with what to do. Existing Keepers need no step: they are
  recorded at the next start.
- Pairing a Keeper that already holds backups with a Sender that has different keys is refused,
  and nothing is kept. `RBS_START_NEW_HISTORY=1` on the Keeper lets it go ahead: new backups go
  to a new folder (`sender-2`) and the old ones are left untouched.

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
