# Limits

For everyone. This page lists what Remote Backup Share does not do, or does not do yet, so you know before you rely on it.

## Early testing

This is an early version (0.1.x). Expect changes. ARM (arm64) images are built and start, and restoring works on them, but a full backup between real ARM machines has not been tested yet.

## What is kept and what is not

**Kept:** file contents, file and folder names, the folder structure, empty folders, and each file's last-changed date.

**Not kept, or changed:**

- **Folder dates.** Restored folders get their dates from the backup copy, which does not keep your original ones.
- **Owner and group.** The backup does not store them. Restored files do not belong to your original users. Set the owner again after restoring if you need it.
- **Permissions.** Your original permissions are not kept. The Keeper reads the files through a network share that sets its own permissions, so don't rely on them coming back. Set them again if you need them. (Exactly what comes back is not tested yet.)
- **ACLs and extended attributes** (access lists, labels, tags): not kept.
- **Hard links:** every name comes back as its own ordinary file. The link between them is lost.
- **Special files** (devices, sockets, named pipes): not kept.

## Links

**Symbolic links** are not backed up at the moment. The Sender counts them and says so ("N links are not backed up", on its page and in its log). The files they point to are backed up if they are in `/data`. The Sender never follows a link, so a link can't lead a Keeper outside your files.

## Files that change during a backup

The Sender shows your files exactly as they are at the moment they are read. It does not take a snapshot of them first. A file that is written to while it is being copied can be saved half-old and half-new. For most files this does not matter, and the next backup fixes it. It does matter for **databases** (app databases, virtual machine disks, mail stores): their backed-up copy can end up unusable.

For those, do one of these:

- Back up the app's own export or dump file instead (most apps can write one on a schedule).
- Stop the app during the backup window. The Keeper starts its backup at 02:00 by default.
- Point `/data` at a snapshot that your NAS makes, so the Sender reads a frozen copy.

## Folders

- **Your friend can see the names of your top folders** (for example `photos`), but not the names of anything inside them.
- **Loose files** directly inside `/data` are not backed up. Put them in a folder.
- Folders whose name starts with `.`, `@` or `#`, `lost+found`, and folders with a name longer than 80 characters, are not backed up.
- A Keeper can have at most 200 folders.
- If you rename a folder, it is a new backup: its first backup is a full copy, and the old backups stay on each Keeper under the old name until the old job is removed.
- **Files to skip is one list for all folders.** A list for each folder may come later.

## Addresses

**Changing the Sender's address or its WireGuard port later** (`SENDER_ENDPOINT`) means every Keeper has to be paired again with a new code. Choose them carefully the first time. A home internet address that changes is fine, as long as the name in `SENDER_ENDPOINT` still finds your Sender: the Keeper looks the name up again by itself.

## Copies and space

- **First backups are full copies.** The first backup of each folder takes as long as copying everything once. This is also true after updating from before 0.1.11 (the Keeper then makes one job per folder instead of one for everything), and for a folder after a new history is started with new keys. See [Updating](updating.md).
- Old backups are not deleted when a folder is renamed or removed, or when a Keeper is removed or an old job is replaced. Backups of a job that was taken out of the Keeper's settings can be deleted from the Keeper's remote screen (More > Backups of removed jobs). This needs a code sent to your confirmed email address, and the deletion only happens 7 days later, so it can still be cancelled. Your friend can also delete them on their own machine.
- With one skip list, files you start skipping look deleted to the Keepers, so a safety stop may ask you to approve.

## Keys and Keepers

- If the Sender gets different encryption keys, it stops sharing with each Keeper whose backups were made with the old ones. Put the old settings folder back, or rebuild from the recovery kit.
- A Keeper's email address must be set up and confirmed before it makes its first backup.
- The recovery kit never changes, but if you start fresh on a new Sender, you must save a new kit.

## Network

- The web page uses plain HTTP, and is meant for your home network only. There is no HTTPS.
- The Sender and the Keeper need the host to allow a few extra rights (see [Settings](settings.md)). On hosts that use AppArmor, Docker's default profile must be switched off for these two containers.
- A hostile Keeper could give back old or partial files when you restore. Try a restore now and then.

## Not done yet

- Nothing is emailed when a Keeper goes quiet. The Sender's page tells you if one has not answered for more than 2 days.
- The Sender's address and port can't be updated over the tunnel yet, so a change needs a new pairing.
