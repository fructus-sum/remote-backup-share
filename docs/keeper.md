# The Keeper

For the friend who keeps a copy of someone else's files. You do not need to understand backups to do this.

## What you are doing

You keep a locked (encrypted) copy of a friend's files on your NAS or computer, in dated versions. **You can't read the files, and nobody who has your NAS can.** If your friend's NAS is lost, they ask you for a copy.

The Keeper in release 0.1.26 uses Backup Controller 0.7.7.

You need Docker and enough free space for your friend’s files and the copies you keep. Ask your friend how much space their files take. The Keeper connects out to your friend's Sender. You do not forward any port, and the Keeper publishes no ports.

## Installing and pairing

1. Your friend makes a pairing code for you on their Sender and sends it to you. It starts with `RBS1-`. It works once and runs out after 24 hours. Treat it like a password.
2. Use the Compose example in the [README](../README.md#the-keeper-at-your-friends), or the Unraid template. Put the whole code, starting with `RBS1-`, in `RBS_PAIRING_CODE`, set your time zone, and map the five folders. Every setting is explained in [Settings](settings.md#the-keeper).
3. Start the container. It checks the connection and says **Paired. Remove the pairing settings and start the container again.** Then it stops. That is normal.
4. Remove `RBS_PAIRING_CODE` and start the container again. It now runs normally.
5. Your friend sets up an email address for alerts on their Sender's page (the "email step"). Until that is done, the Keeper holds its backups. The log says "Backups are on hold: Waiting for the owner to confirm the email address." When your friend confirms the address, the Keeper lifts the email hold and starts a backup cycle. The log says “Email confirmed. The backup hold was lifted and a backup cycle started.” You do not need to do anything.

If you start the container again with a used code, it says "This pairing code has already been used. Remove it from the container settings and start again."

If you start it with no code and it was never paired, it says "This Keeper is not paired yet. Add the pairing code from your friend's Sender to the container settings and start it again."

If the last reply is lost during pairing, the Keeper asks the Sender again on its own. If pairing still does not finish, it says "Pairing did not finish. Nothing was kept on this Keeper. You can start the container again with the same code until it runs out." The log shows which test failed. See [Troubleshooting](troubleshooting.md).

**Keep the folder mapped to `/var/lib/rbs`.** It holds the Keeper's keys from pairing. If it is lost, your friend must make a new code and you must pair again.

## Pairing with different encryption keys

If you already hold backups of this friend and their Sender now has other encryption keys (for example they started fresh instead of rebuilding), the Keeper refuses to pair and says: "This Sender's encryption keys are different from the ones the backups here were made with."

The check also protects mirror copies and backups in other folders when one folder has no copy yet. Unreadable backup folders or settings are treated as holding backups.

You have two choices.

- Your friend rebuilds their Sender from their recovery kit (see [The Sender](sender.md#rebuilding-a-lost-sender)) and sends you a new code. Your backups then carry on.
- Or start a new history: add `RBS_START_NEW_HISTORY=1` and pair again. The older backups stay untouched in `/backups` until you remove them, and new backups go to new folders next to them. It says "New backups start fresh in their own folders." Remove `RBS_START_NEW_HISTORY` after pairing, together with the code.

## What you can see

- How much is backed up and when, how big files are, and how the folders are shaped.
- The names of the folders directly inside your friend's `/data` (for example `photos`), because each one is its own backup.
- Not what any file contains, and not what anything inside those folders is called. Names there look like random letters.

## Where the backups are

In the folder mapped to `/backups`. There is one folder for each of your friend's top folders. Their names look like random letters. For the default snapshot backups, each has a `snapshots` folder with one dated folder for each backup, for example `2026-11-27_020000`, and `latest` pointing at the newest. Do not delete or move anything in there by hand: the backups share unchanged files, and the program keeps track of them.

To hand a copy to your friend, see [Getting your files back](restore.md#part-1-for-the-friend-who-keeps-the-copy).

## Storage limit

Agree on how much space your friend needs and what storage you provide (single disk, RAID array or ZFS mirror, for example). Allow room for the first copy and its history, and ensure the disk has enough free space. If you swap backups, the allowances need not match; each person controls their own Keeper's limit.

`KEEPER_LIMIT_GB` is the most the backups may use, in whole gigabytes (for example `500`). Empty means no limit. It is applied at every start, so change it and restart the container. The log says "Backups may use up to 500 GB." when it changed, and says nothing when it is the same. It is not shown or changeable from the remote screen. If the limit would be passed, copies are skipped and your friend's Sender says "The Keeper is short of space, so copies are being skipped."

## Speed limit

`MAX_TRANSFER_SPEED_MBPS` is the most backup speed, in megabits per second (like your broadband speed), for example `20`. Empty or 0 means no limit. It caps how fast backups arrive, so a first backup does not swamp your internet or NAS. Change it and restart the container. The log says "Incoming backups are limited to N Mbit/s." or "Incoming backups are not speed-limited." Speed limits work on Unraid too. If the limit can't be set, the log says so in one line and backups run at full speed. You can use your router's own limit. If your friend limits the Sender's upload too, the lower limit applies. The value must be a whole number up to 10000.

## Logs your friend can download

Your friend can download the Keeper's own log and the backup program's log from their Sender. They can choose the last 24 hours, the last 7 days or everything still kept. The logs go only through the private tunnel. The Keeper writes a line in its log each time.

The Keeper takes out passwords and keys and hides email addresses and local network addresses. Your friend can still see your public internet address, your mail server's name and any computer and folder names in the logs.

Downloads are on by default, even after an update from an older version. To switch them off, set `ALLOW_LOG_DOWNLOAD` to `no` and restart the Keeper.

- **Unraid** — Edit the container and set **Let your friend download the logs** to **no**. If you installed before 0.1.26, the setting may be missing. Choose **Add another Path, Port, Variable, Label or Device**. Choose **Variable** as the type. Enter `ALLOW_LOG_DOWNLOAD` for both the name and the key, and `no` for the value.
- **Docker Compose** — Add the line `ALLOW_LOG_DOWNLOAD: "no"` under `environment:`.

The Keeper now also saves its own log in the `logs` folder inside the folder that holds its pairing keys. It keeps up to about 30 MB and removes the oldest logs first.

## Email alerts

The Keeper sends its alerts (failed backups, safety stops, a monthly report) to the email address your friend sets up for it, not to you. Your friend sets it up from their Sender's page. You do not have to enter any mailbox details. The Keeper stores the mail password your friend supplies.

## Changing the backup rules

The rules for each folder (when, how many copies, snapshot or mirror, what is left out, safety stop limits) are changed on the backup program's screen. Your friend can choose **Open the remote screen** on your Keeper’s page. Leaving the page or going 30 minutes without typing disconnects your browser. The screen keeps running on the Keeper, so a backup or setup step started there carries on. Open the remote screen again to return to the same screen. Quitting from the remote screen ends it.

You can open it on the Keeper's own terminal:

```
docker exec -it rbs-keeper backupctl tui
```

Press `m` (More), choose **Settings**, then the folder's name (the plain name, for example `photos`). The choices there:

- Change the name
- Change the schedule
- Change how many copies are kept
- Change the folder to back up
- Change the backup folder
- Change between snapshot and mirror
- Change what is left out
- **Safety stop limits**
- **Remove this job**

Move with the arrow keys, open with Enter, go back with Esc, press `?` for help and `q` to quit.

On the remote screen, changes that could lose backups (keeping fewer copies, changing the folder, mode or what is left out, looser safety limits, a new schedule, removing a job, email changes) first email a code to the alert address. Approving a safety stop on the remote screen also needs an emailed code. On the Keeper's own terminal these actions need no code.

The Keeper can only back up the Sender's share folder. Adding a job for any other folder (for example the Keeper's own settings or backups) is refused.

A folder your friend adds later gets its own job automatically with the [usual backup rules](how-it-works.md#schedule-copies-kept-and-safety-stops). The Keeper checks for folders every 10 minutes and keeps your changes to existing jobs. If you save a change during the check, it can try again at the next check. If you remove a job yourself, it is not added again. A folder your friend renamed or removed keeps its job and its backups until you remove the job: **More > Settings > (the old name) > Remove this job**. The backups already made stay on disk.

## Deleting old backup data

From **More** on the remote screen, your friend can open **Backups of removed jobs**, **Files set aside for safety** or **Mirror cleanup**. Choose **Book deletion in 7 days (needs an emailed code)** and enter the code sent to the confirmed alert address. The Keeper sends a notice right away. To cancel before the deletion happens, choose the booked deletion on either screen.

After seven days the deletion can go ahead once the backup disk is available, nothing is paused and no backup is running. If the mirror files marked for cleanup have changed, or a job uses the removed job's backup folder again, the Keeper cancels the booking and sends an email.

## Removing a Keeper

- **Your friend removes you:** they follow the [removal steps on your Keeper’s page](sender.md#removing-a-keeper). Backups stop. The copies already on your disk stay and are never updated. You can stop the container and delete the backups folder yourself.
- **You stop:** stop the container and tell your friend, who then removes the Keeper on their page.
- To pair again later, your friend makes a new code.

If you swap backups, removing one Keeper does not stop the arrangement in the other direction. Agree whether old encrypted copies should be returned, retained or deleted. If arranging deletion remotely, complete it before removing the Keeper so you can still check its progress.

## What the Keeper does when it starts

In order: it brings up the private tunnel, sets its firewall, applies the speed limit, mounts your friend's share read-only, writes the first settings, limits the program to the share folder, sets up each folder's job, and starts the backup program. The log says what it is doing, in plain words, and its first line is the version.


## When the Sender's address changes

While your Keeper is connected, it can learn the Sender's new name and port. It keeps using the working address until it loses contact. It then tries the addresses it holds and switches when the Sender answers on the new one.

If your Keeper was off and missed the change, ask the owner for the new name and port. Add `SENDER_ADDRESS=name:port` to the Keeper's settings, using the address they gave you, and restart the Keeper. After it connects, you can remove the setting. Pairing again clears saved address changes.
