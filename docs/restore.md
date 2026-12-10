# Getting your files back from a Keeper

Your friend's Keeper holds a locked (encrypted) copy of your files. Use your **recovery kit** to unlock it. Keep the kit private.

This works even if your own NAS is gone. You need two things:
- **A copy of the locked backup folder** from your friend (part 1).
- **Your recovery kit:** the saved `recovery-kit.txt`, or the paper master key. If you saved `gocryptfs.conf` and its password separately, you can use those too.

To carry on backing up with a replacement Sender, choose **No, I am replacing a lost Sender** on the setup page. Use the full `recovery-kit.txt` to rebuild, then pair your Keepers again.

## Test your backups

After the first successful backup, restore a small folder into a separate location using your recovery kit and check the files. Repeat periodically. If you swap backups with a friend, both of you should test your own recovery independently.

## Part 1: for the friend who keeps the copy

1. Open the folder you gave the Keeper for backups. Inside is one folder for each folder you back up (each of the owner’s top folders in `/data` is its own backup). The folder names look like random letters (the real name, such as `photos`, is the job's name on the Keeper's screen), so copy the one for the folder the owner asked for.
2. Open that job's `snapshots` folder. Each finished backup has a folder named by date and time, for example `2026-11-27_020000`. The newest is also linked as `latest`. Skip folders starting with `.incomplete-` or `.deleting-`. These are left by an interrupted backup or deletion, and the Keeper tidies them up on its next run.
3. Copy **only the dated folder you were asked for** to a USB disk, or share it with your friend another way.
   - Don't copy the whole `snapshots` folder. Backups share unchanged files to save space, and a plain copy of all of them can be many times bigger than one.
   - The file names inside look like random letters. That is normal: they are locked.
4. Give the disk to your friend. You don't need to stop the Keeper.

## Part 2: for you, the owner of the files

You will unlock the copy, then copy your files out into a new folder. Never unlock it on top of your original files.

### Option A: any computer with Docker (easiest)

1. Make three folders, for example:
   - `locked`: put the dated folder from your friend in here;
   - `kit`: put your recovery kit in here. The easiest is the file `recovery-kit.txt` you saved from the Sender's web page: put it in as it is. Instead of that file you can use `gocryptfs.conf` plus a text file `password.txt` holding your password, or, if you only have the paper master key, a text file `masterkey.txt` holding just the key;
   - `restored`: leave it empty; your files appear here.
2. Run this command after replacing the example paths with your own:

   ```
   docker run --rm -it --device /dev/fuse --cap-add SYS_ADMIN \
     -v /path/to/locked/2026-11-27_020000:/locked:ro \
     -v /path/to/kit:/kit:ro \
     -v /path/to/restored:/restored \
     ghcr.io/fructus-sum/rbs-sender:latest restore
   ```

   `locked` can hold the dated folder itself, or one folder that holds exactly that one dated folder.
   Each backed-up folder has its own dated folders, and the kit unlocks any of them on its own. Restore one folder at a time. To put the files in a folder with a name you choose (for example the folder's real name), add `--name photos` after `restore`; they then appear in `restored/photos`.
3. When it says "Restore finished", your files are in `restored`, with their real names and dates, and the copy has been checked against the backup. The command ends with code 0 only when everything came back and was checked. If some names could not be unlocked it says how many, restores the rest and ends with code 1.
4. Delete your kit files from `kit` when you are done.
5. **To get back more than one folder,** run it again for each one. Every run needs an empty `restored` folder, so use a new empty folder each time, or move the finished files elsewhere first. Use `--name` to give each one its real name.

*(The `restore` command is a small helper in the Sender image. It unlocks read-only, copies everything out and checks the copy. If the password does not work but the kit also holds the master key, it tries the master key and tells you. It stops, and writes nothing, if `restored` is not empty.)*

### Option B: a Linux computer

1. Install gocryptfs (version 2.7.0 or later from the gocryptfs website, or your system's package).
2. Run:

   ```
   mkdir -p ~/unlocked ~/restored
   gocryptfs -ro -config /path/to/kit/gocryptfs.conf /path/to/locked/2026-11-27_020000 ~/unlocked
   ```

   Type your password when it asks.
3. Copy your files out: `cp -a ~/unlocked/. ~/restored/`
4. Lock it again: `fusermount -u ~/unlocked`

### Option C: you only have the paper master key

If `gocryptfs.conf` or the password is lost, the master key on paper is enough on its own. In Option B, step 2, use this instead:

```
gocryptfs -ro -aessiv -masterkey=XXXXXXXX-XXXXXXXX-... /path/to/locked/2026-11-27_020000 ~/unlocked
```

Type the key exactly as printed, with the dashes.

## If something goes wrong
- **"Password incorrect" or "message authentication failed":** the password or kit doesn't match this copy. Check that you used the kit for this Sender.
- **Some files or folders are missing after unlocking:** stop and keep the locked copy. Ask your friend for an older dated folder too.
- **"fuse: device not found":** in Option A, check that `--device /dev/fuse` is in the command. On a Mac or Windows, use Docker Desktop.
