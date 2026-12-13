# How it works

For everyone: the owner of the files and the friend who keeps the copy.

## The two sides

- **The Sender** runs where your files are (your computer or NAS). It reads your files, locks (encrypts) them as they are read, and offers only the locked version to your friends' Keepers. Nothing is copied to a second place on your side, and your files are never changed: the Sender only reads them.
- **The Keeper** runs at your friend's. It connects out to the Sender, copies the locked files, and keeps dated backups of them. It uses Backup Controller for the copying, the dated copies and the safety checks.

You can have more than one Keeper (for example two friends). Each one is paired separately and keeps its own copies.

If you and a friend back up to each other, each runs a Sender and a Keeper. Exchange pairing codes privately: enter the code from your friend's Sender into your Keeper, not your own Sender's code. Each person manages their own backups through their own Sender. The two arrangements are independent; stopping one does not stop the other.

## The private tunnel

The two sides talk only through a private WireGuard tunnel. You forward one UDP port on your router to the Sender (51820 unless you change it). The Keeper connects to it. Nothing needs forwarding on your friend's side, and the Keeper publishes no ports.

Inside the tunnel the Sender offers a Keeper only these things: its own read-only file share, the list of your top folders, and a way to pair when a code is active. The Sender can reach the Keeper's remote screen and read its status. A second key lets the Sender's web page approve safety stops and set up alert email. The key can only do those two things. See [Security](security.md).

If the tunnel breaks, the Keeper finds its way back by itself. See [When things fail](#what-happens-when-things-fail).

## Encryption

Your files are locked with gocryptfs, in a mode that locks both file contents and file names. The keys live only on the Sender, in its `/appdata` folder. Your recovery kit holds the same secrets, so you can get your files back even if the Sender is lost.

The Keeper holds only locked data. It can see how much is backed up, when, how big the files are, and the shape of the folders. It cannot see what a file contains or what it is called.

**One exception:** your friend can see the names of the folders directly inside `/data` (for example `photos`), because each one is a separate backup that needs a name on the Keeper's screen. They cannot see what is inside or what anything inside is called. Choose folder names you are happy to share.

## One backup for each folder

Every folder directly inside `/data` is its own backup, named after the folder. Each has its own dated copies on every Keeper. That is why a Keeper's screen shows `photos`, `documents` and so on, each with its own settings.

- Files that sit loose in `/data` are not backed up (the Sender's page tells you how many).
- Folders whose name starts with `.`, `@` or `#`, and `lost+found`, are left out (they are system and recycle-bin folders).
- A name can be up to 80 characters.
- Every Keeper picks up a new folder on the Sender by itself. Keepers check for new folders about every 10 minutes.
- If you rename or remove a folder, its old backups stay on each Keeper. The Sender's page tells you, and how to remove the old job.

## Schedule, copies kept and safety stops

When a Keeper is paired it starts with these rules for every folder:

| Rule | Starting value |
| --- | --- |
| When | Every day at 02:00, in the time zone set by `TZ` |
| Kind | Snapshot: dated copies, where files that did not change are shared between copies, so history costs little space |
| Copies kept | 7 daily, 4 weekly and 12 monthly |
| A backup that missed because the share could not be reached | Tried again every 15 minutes until the next planned backup. An email is sent only if it is still failing after 3 hours |
| Keeper short of space | Copies are skipped, and the Sender's page says so |

Your friend (or you, on the remote screen) can change these for each folder. See [The Keeper](keeper.md#changing-the-backup-rules).

**Safety stops.** If a backup would change or delete an unusual amount of files at once, it stops before touching any backup, and waits for someone to approve it. This protects you if files are deleted by mistake, or locked by ransomware. The starting limits for a snapshot folder are:

| What | Stops when it is more than |
| --- | --- |
| Changed files | 20% of the files and at least 100 files |
| Deleted files | 10% of the files and at least 50 files |
| Changed and deleted together | 20% and at least 150 files |
| Data changed or deleted | 25% of the amount of data |

Choose **Review the stop** on the Sender's page to see the file names. If you made the changes, approve the stop with an emailed code. On the remote screen, press `s`, choose the stop, review the files and choose **Approve this change**. An updated Keeper asks for the emailed code there too. If you did not make the changes, keep the stop and look into it first. See [The Sender](sender.md#safety-stops).

Set up alert email on the Sender’s web page after saving your recovery kit. Send a test email, then confirm the alert address with the emailed code. An updated Keeper lifts its setup hold and starts a backup cycle by itself. See [Email step](sender.md#email-step).

The first backup of each folder is a full copy, so it takes as long as copying everything once. After that only changes are sent.

## What happens when things fail

| What happens | What the system does |
| --- | --- |
| The tunnel is quiet for 3 minutes | The Keeper logs "Lost contact with the Sender", looks the Sender's name up again, and sets the tunnel up again if that is not enough. It waits longer between tries but never gives up. It logs "Back in contact" when it works. This also finds a Sender whose home address changed |
| The Sender's container restarts | The Sender remembers each Keeper's last address and reaches out to them at once. The tunnel is back in about a second |
| The Sender's encrypted view or file share stops | The Sender stops its other part and exits, so Docker's restart policy starts it again. Use `restart: unless-stopped` |
| The Sender's container is created again (for example after an update) | The Keeper notices at its next folder check (every 10 minutes) and opens the share again |
| A backup misses because the share cannot be read | It is tried again every 15 minutes. A failed read is never treated as deleted files |
| A Keeper has not answered for more than 2 days | The Sender's home page says so. Nothing is emailed |
| The Sender's encryption keys are not the ones a Keeper's backups were made with | The Sender stops sharing with that Keeper, and its page says so, so no second full copy piles up |
| The Keeper's disk is short of space | Copies are skipped and the Sender's page says "The Keeper is short of space, so copies are being skipped." |

See [Troubleshooting](troubleshooting.md) for what to do in each case.

## The remote screen

Each Keeper has a backup screen (Backup Controller's keyboard screen). The owner can open it from the Sender's web page, in the browser, to approve safety stops, change rules and set up email. Leaving the page or going 30 minutes without typing disconnects your browser. The screen keeps running on the Keeper, so a backup or setup step started there carries on. Open the remote screen again to return to the same screen. Quitting from the remote screen ends it. See [The Sender](sender.md#the-remote-screen).
