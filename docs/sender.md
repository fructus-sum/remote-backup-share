# The Sender's web page

For the owner of the files. This page covers everything you can do on the Sender's web page.

Open `http://<your machine>:8080` on your home network. It uses plain HTTP, and a Keeper cannot reach it. **Never forward this port on your router.**

## Password

- **First set:** put `SENDER_PASSWORD` (at least 10 characters) in the Sender's settings and start it. After the first start, remove `SENDER_PASSWORD` and start the container again. The page reminds you: "Remove the password from the container settings and restart. It has been saved."
- If the password is missing or too short, the login page says so and tells you to use at least 10 characters.
- **Change it:** choose **Change password** on the home page. It asks for the current password and the new one twice (at least 10 characters, and not the same as the old one). Then everyone is logged out.
- **Lock-out:** five wrong passwords in a row lock the login for 15 minutes ("Too many wrong passwords. You can try again at ..."). Even the right password is refused during that time. It is kept over restarts.
- **Sessions:** you are logged out after 2 hours without use, or 12 hours in all.
- **Forgot it:** set a different `SENDER_PASSWORD` and restart the container. A value that was already used is not applied again, so it must be a new one.

## Setting up a new Sender

A Sender that has no encryption keys yet shows **Set up this Sender** instead of the list. Nothing else works until you choose, and the Sender never makes keys on its own.

- **Start fresh:** for a new Sender. It makes new encryption keys. Then save your recovery kit.
- **Rebuild from your recovery kit:** for a lost Sender. See [Rebuilding a lost Sender](#rebuilding-a-lost-sender).

If Keepers are already paired with this Sender, the page warns that starting fresh means their backups can't be continued.

## Your Keepers

The home page lists each Keeper in plain words. It checks every minute, and the page updates itself every minute. The wordings:

| What it says | What it means |
| --- | --- |
| Checking this Keeper... | The page has not asked yet |
| Backing up normally. Last copy 3 hours ago. | All is well |
| Copying now. | A backup is running |
| Copy is overdue. | A backup is later than planned |
| Last copy failed. | The last backup did not work. The Keeper tries again by itself |
| The last copy was held back to protect your files. | A safety stop is waiting |
| Paused: a safety stop needs you. | Some changes wait for you to approve them (see [Safety stops](#safety-stops)) |
| Paused. | Backups are paused |
| This backup is switched off. | A job is turned off on the Keeper |
| No copy yet. | A backup has not run yet |
| No backup is set up yet. | The Keeper has no backup jobs yet |
| Nothing to back up yet. | There is no folder in `/data` yet |
| This Keeper needs your attention. | Open the remote screen |
| Waiting for you to set up email. | See [Email step](#email-step) |
| Waiting for you to finish the email step. | The address is confirmed, but you still have to clear the pause |
| Can't reach this Keeper since 28 Nov, 14:05. | The Sender can't reach it. Small print: either "The private connection is up, but the Keeper did not answer." or "The private connection is down. Is the Keeper switched on and running?" |
| Your encryption keys are not the ones (name)'s backups were made with. Restore your settings folder or rebuild from your recovery kit. | See [Troubleshooting](troubleshooting.md) |

With more than one folder, each Keeper's line lists its folders one by one, with their own wording. Small print under a line can show the last and next copy times, and the Keeper's space ("Using 12.3 GB of 500.0 GB.").

If a Keeper has not answered for more than 2 days, the home page says so, and the log says it once a day. Time while the Sender itself was stopped is not counted. Nothing is emailed.

If symbolic links in your files are not backed up, the home page says "N links in your files are not being backed up". See [Limits](limitations.md#links).

## Adding a Keeper

1. Choose **Add a Keeper**, type a name you will recognise (up to 64 characters) and choose **Make a pairing code**. The Sender needs `SENDER_ENDPOINT` set to do this.
2. The code is shown once, with a **Copy** button. It cannot be shown again. Treat it like a password.
3. Send it to your friend in a private message. They follow the steps on the page (and in [The Keeper](keeper.md#installing-and-pairing)).
4. The code works once and runs out after 24 hours. Until it is used, it is listed on the home page ("Waiting for (name) to pair. Code runs out ...") with a **Cancel** button. While the Keeper pairs, the line says "(name) is pairing now. The Keeper is running its tests."
5. If the pairing fails, nothing is kept on either side and the same code works again until it runs out.

## Removing a Keeper

Choose **Remove** on its row. The page asks first ("Yes, remove it"). Backups to that Keeper stop. The copies already on it stay there but can't be updated, and it can't connect again without a new code. Your friend can delete the old copies themselves.

## Recovery kit

Choose **Recovery kit** on the home page and type your web password again. The kit is what opens your backups if this machine is lost. It never changes, so you only need to save it once.

- **Download as a text file:** gives `recovery-kit.txt`, which ends with the full restore instructions.
- **Print:** the page can be printed.
- **Print kit with instructions:** a printable version, with the master key in large print, then the instructions. It opens in a new tab and only works right after the password was typed again.
- **I've saved it somewhere safe:** records the date. Until you click it, the home page shows "Save your recovery kit. Without it your backups can't be opened if this NAS is lost." and the email step is not offered.

Keep the kit away from the Sender (a password manager, or paper in a drawer). Anyone with the kit and a copy of your backups can open them.

## Check my recovery kit

Choose **Check my recovery kit** and give it your `recovery-kit.txt` (choose the file or paste its text). If you only have the paper, paste the master key line. It tells you in plain words whether the kit opens this Sender's backups. It shows no secrets and changes nothing, and only the result is logged. You can check up to 10 times in 10 minutes per login. A failed check does not count towards the password lock-out.

The results:

- "Your recovery kit matches this Sender. Keep it safe, away from this NAS."
- "This kit does not match this Sender. It may be from a different Sender or from before its keys were changed. Save a new kit from 'Recovery kit'." The part that does not match is named.
- When the kit has only some of the parts (for example only the master key), it says which part matched and which could not be checked.

## Email step

A new Keeper holds its backups until its email address is set up and confirmed. This stops anyone from setting the first address without you knowing. The alerts go to your address.

On the Keeper's row, choose **Set up email** (it appears once you have saved your recovery kit). The page shows numbered steps beside the Keeper's own backup screen:

1. Press `m` (More), choose **Settings**, then **Email**. Choose **Set up email** and enter the mailbox details for the alerts.
2. Still under Email, choose **Confirm this address** and type the code that is sent to that mailbox.
3. Clear the pause: go back to the first screen, press `b` (Backups), choose **Resume all frozen jobs** and confirm. If it asks you to type `yes`, type it.

The row changes to its normal wording within a minute.

## The remote screen

**Remote screen** on a Keeper's row opens that Keeper's own backup screen in your browser. Use it to approve or keep safety stops, change rules for a folder, and set up email.

- It closes after 30 minutes without typing, when you log out, or when the Keeper stops answering. One screen per Keeper can be open at a time.
- Nothing you type or see is logged.
- It can't delete backups.
- **On a phone:** a row of buttons under the screen has arrows, Enter, Esc, Tab, Backspace, Page Up, Page Down, Help (`?`), Redraw and **Keyboard**. **Keyboard** opens the phone's own keyboard, for typing words such as `yes`, email addresses and codes. On a narrow screen the text gets smaller. If it is still too small, "Turn your phone sideways for a bigger screen." A normal keyboard works as before.
- Messages when it closes: "The remote screen has closed, because nothing was typed for 30 minutes."; "... because you were logged out."; "The Sender could not reach this Keeper, so the remote screen has closed. Is the Keeper switched on and running?"; "The remote screen for this Keeper is already open somewhere else, so this one has closed."

The remote screen changes the backup rules for a folder: **More > Settings > (the folder's name)**. There you can change the name, schedule, how many copies are kept, snapshot or mirror, and what is left out. Changes that could lose backups need a code that is emailed to your address first.

## Safety stops

When a backup stops for safety, the Keeper's row says "Paused: a safety stop needs you." and shows how many changes wait. Choose **See the files** to see which files are involved, by their real names: what changed, what was deleted and what is new, per folder, with the time it stopped. At most 500 names are shown ("and N more"). A name that could not be read shows as "(a file name that could not be read)".

If you made the changes yourself, open the remote screen and approve the stop. If you did not, keep the stop and look into it first.

**Safety stop limits:** each folder can use its own limits, or the usual ones. Open the remote screen and choose **More > Settings > (the folder's name) > Safety stop limits**.

## Your folders

The **Your folders** section shows:

- the folders in `/data` that are backed up, each on its own. Your Keepers can see these names, but nothing inside them;
- files that sit directly in `/data` ("N files sit directly in /data and are not backed up. Put them in a folder.");
- folders not backed up because they are hidden (a name starting with `.`, `@` or `#`, or `lost+found`) or because the name is too long (over 80 characters);
- folders that were renamed or removed: "'photos' was renamed to 'pictures' (or is gone). Its backups stay on each Keeper. To stop the warnings, remove the old job on each Keeper's remote screen: More, Settings, photos, Remove this job."

To change how many copies are kept, or snapshot or mirror, for a folder on one Keeper, open its remote screen and go to **More > Settings > (the folder's name)**.

## Files to skip

A short list of common junk files is left out of every backup, in all folders and on all Keepers:

`.DS_Store`, `._*`, `Thumbs.db`, `desktop.ini`, `.Trash-*`, `.Trashes`, `$RECYCLE.BIN`, `#recycle` (written `\#recycle` in the list), `@eaDir`, `*.tmp`, `~$*`, `*.part` and `*.crdownload`.

To change it, choose **Files to skip**:

- Write one name on each line, at most 200 lines of at most 200 characters each. A `*` stands for any letters, and a `?` for any one letter. A name without a slash matches in every folder.
- A line that starts with `#` is a note. To skip a name that really starts with `#`, write `\#` first.
- These characters can't be used: `( ) [ ] { } + | ^` and `\` (except in `\#` at the start). The page says which line has one.
- **Restore the defaults** brings the list above back.
- A change starts when no Keeper is copying files, usually within a few minutes. The page shows "Waiting to apply" until then. The page names the Keeper whose backup it is waiting for. It waits for a running backup for up to 24 hours. If a Keeper still has files open after 3 hours with no backup running (a stuck connection), it is applied anyway. In both cases a copy using those files may have to run again.
- When the list changes, the Sender opens its encrypted view and file share again. Keepers reconnect by themselves (their next folder check is every 10 minutes at most).
- Files you start skipping look deleted to the Keepers, so a safety stop may ask you to approve.
- A skipped file is simply not in the backup. The recovery kit and restoring are not affected.
- It is one list for all folders. Per-folder lists may come later.

## Rebuilding a lost Sender

If the Sender (or its settings folder) is gone but your files and your Keepers' copies are fine, you can carry on with the same backup history:

1. Set up a new Sender with the same files in `/data` and a new, empty settings folder. Log in. Choose **Rebuild from your recovery kit**.
2. Choose your `recovery-kit.txt` file, or paste its text, and choose **Rebuild this Sender**. The Sender checks the kit before it saves anything. It needs the whole file, not only the master key.
3. Choose **Add a Keeper** for each Keeper again and send each friend a new code. They pair as before. Their backups continue where they left off, and only the changes are copied.

If the kit is damaged or does not fit, the page says so (for example "That recovery kit is damaged or incomplete. Use the whole recovery-kit.txt file that you saved."; "That kit has only the master key. To rebuild a Sender, use the whole recovery-kit.txt ..."; "The password in that recovery kit does not open its settings file.").

**Never click Start fresh for this.** It makes new keys, and the old backups can no longer be continued with them. If you keep a copy of the Sender's settings folder (`/appdata`), putting it back is even simpler: the Keepers stay paired and nothing has to be done on the page.

If a Keeper holds backups made with other keys than the Sender now has, the Keeper refuses to pair, and your friend decides what to do. See [The Keeper](keeper.md#pairing-with-different-encryption-keys).

## Upload speed limit

Set `MAX_TRANSFER_SPEED_MBPS` on the Sender to the most upload speed (in megabits per second) that all backups to all Keepers may use together. It keeps a big first backup from swamping your own internet. Empty or 0 means no limit. Change it and restart the container. The log says "Uploads to Keepers are limited to N Mbit/s in total." or "Uploads to Keepers are not speed-limited." If a Keeper has a limit too, the lower one applies. If the system can't set the limit, the log says so and backups run at full speed.

## Other pages

- **Getting files back:** the restore guide, open without a login. See [Getting your files back](restore.md).
- The version is shown small at the bottom of every page.
