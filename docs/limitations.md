# Limits

For everyone. This page covers what the backups preserve and the limits of the Sender and Keeper.

## What is kept and what is not

**Kept:** file contents, file and folder names, the folder structure, empty folders, and each file's last-changed date.

**Not kept, or changed:**

- **Folder dates.** Restored folders get their dates from the backup copy, which does not keep your original ones.
- **Owner and group.** The backup does not store them. Restored files do not belong to your original users. Set the owner again after restoring if you need it.
- **Permissions.** Your original permissions are not kept. The Keeper reads the files through a network share that sets its own permissions, so don't rely on them coming back. Set them again if you need them.
- **ACLs and extended attributes** (access lists, labels, tags): not kept.
- **Hard links:** every name comes back as its own ordinary file. The link between them is lost.
- **Special files** (devices, sockets, named pipes): not kept.

## Links

If a Keeper cannot copy **symbolic links**, the Sender counts the links that could not be copied in the folders you back up. Links left out by a skip rule do not count. **Your files** shows their paths grouped by folder. The log reports the count when it changes. The files they point to are backed up if they are in `/data`. The Sender never follows a link, so a link can't lead a Keeper outside your files.

## Files that change during a backup

The Sender shows your files exactly as they are at the moment they are read. It does not take a snapshot of them first. A file that is written to while it is being copied can be saved half-old and half-new. For most files this does not matter, and the next backup fixes it. It does matter for **databases** (app databases, virtual machine disks, mail stores): their backed-up copy can end up unusable.

For those, do one of these:

- Back up the app's own export or dump file instead (most apps can write one on a schedule).
- Stop the app during the backup window. The Keeper starts its backup at 02:00 by default.
- Point `/data` at a snapshot that your NAS makes, so the copy the Sender reads stays the same throughout the backup.

## Folders

- **Your friend can see the names of your top folders** (for example `photos`), but not the names of anything inside them.
- **Loose files** directly inside `/data` are not backed up. Put them in a folder.
- Folders whose name starts with `.`, `@` or `#`, `lost+found`, and folders with a name longer than 80 characters, are not backed up.
- A Keeper can have at most 200 folders.
- If you rename a folder, it is a new backup: its first backup is a full copy, and the old backups stay on each Keeper under the old name even after the old job is removed.
- **Files to skip** allows up to 200 lines per list and 1,000 lines across the shared list and all folder lists.

## Addresses

Keepers can learn a new Sender name or WireGuard port while they are connected. Keep the old address working until every Keeper confirms the new one. A Keeper that missed the change can use `SENDER_ADDRESS`. A changing home internet address works as long as the name in `SENDER_ENDPOINT` still finds the Sender. See [Changing your address or port](sender.md#changing-your-address-or-port).

## Copies and space

- **First backups are full copies.** The first backup of each folder takes as long as copying everything once. This also applies when your friend [starts a new history with new keys](keeper.md#pairing-with-different-encryption-keys).
- Old backups are not deleted when a folder is renamed or removed, or when a Keeper is removed or an old job is replaced. See [Deleting old backup data](keeper.md#deleting-old-backup-data).
- Files you start skipping can trigger a safety stop. See [Files to skip](sender.md#files-to-skip).

## Keys and Keepers

- If the Sender gets different encryption keys, it stops sharing with each Keeper whose backups were made with the old ones. Put the old settings folder back, or rebuild from the recovery kit.
- An updated Keeper starts backing up automatically after you confirm the email address. See [Email step](sender.md#email-step).
- The recovery kit never changes, but if you start fresh on a new Sender, you must save a new kit.

## Network

- The web page uses plain HTTP, and is meant for your home network only. There is no HTTPS.
- The Sender and the Keeper need the host to allow a few extra rights (see [Settings](settings.md)). On hosts that use AppArmor, Docker's default profile must be switched off for these two containers.
- A hostile Keeper could give back old or partial files when you restore. Try a restore now and then.
- Home shows when a Keeper has gone quiet. See [Keepers](sender.md#keepers) for when the notice appears.
