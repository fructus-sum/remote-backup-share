# Security

For anyone who wants to know what is safe, what each side can see and do, and how to set up the network. Both the owner and the friend should read it.

## What is secret

- **The recovery kit** opens your backups. Anyone with the kit and a copy of the backups can read your files. Keep it away from the Sender.
- **The pairing code** works once and runs out after 24 hours. Until it is used, anyone who has it can pair as that Keeper once. That shows on the Sender's page as a new Keeper, and nothing is backed up until you finish the email step. Send it in a private message.
- **`/appdata`** on the Sender holds the encryption keys. **`/var/lib/rbs`** on the Keeper holds its keys from pairing.
- **Notification passwords and keys** (email password, ntfy access key, Telegram bot key) are kept in the Sender's `/appdata`, readable only by its administrator, and are never shown again on the page.
- **The web page password** protects the page, which can show the recovery kit and open the remote screens.

## What each side can see and do

| Who | Can | Can't |
| --- | --- | --- |
| **The friend with the Keeper** (or anyone with their NAS) | See how much is backed up and when, file sizes, dates, how many files, the shape of the folders, and the names of your top folders. Stop or delete the Keeper | Read file names or contents (the keys are not on the Keeper). Reach anything on your side except its own read-only share |
| **A hacked Keeper** | All of the above. Hand back old or missing files when you restore | Write to your Sender (the share is read-only on the Sender's side). Reach other Keepers or your home network |
| **A hacked Sender** | Use the remote screen on the Keepers to add or change jobs (risky changes need a code that is emailed to the owner's address) | Approve safety stops on an updated Keeper without the emailed code. Schedule deletion of old backup data, lower the number of copies kept or change the email without the emailed code. Change the Keeper's size limit. Get a shell on the Keeper |
| **Someone on your home network** | Reach the Sender's login page | Get in without the password (five wrong tries lock it for 15 minutes) |

Not covered: a hostile Keeper that hands back old or partial files when you restore. Restore a copy now and then to check your backups (see [Getting your files back](restore.md)).

## Downloaded logs

The Keeper sends its own log and the backup program's log to the Sender through the private tunnel. It takes out passwords and keys and hides email addresses and local network addresses. Even with this care, some private details may remain. Treat the zip file as private.

## Encryption

Contents and file names are locked with gocryptfs, a well-known open-source encrypted file system (AES-SIV, with encrypted names), using version 2.7.0 or later. The Sender holds the keys and includes them in the recovery kit. The Keeper holds only locked data.

What the Keeper can still see: file sizes and dates, how many files there are, the shape of the folders, name lengths, and the plain names of the folders directly inside `/data`.

## Network advice

- **The Sender's web page is for your home network only.** It uses plain HTTP. Never forward port 8080 on your router, and don't put it behind a reverse proxy that can be reached from the internet. It can't be reached through the tunnel either.
- **Forward only the WireGuard UDP port** (51820 unless you changed it), to the Sender. Nothing needs forwarding on your friend's side.
- **The Keeper publishes no ports.** It connects out to the Sender.
- Through the tunnel, the Keeper accepts connections only from its own paired Sender, for the remote screen, the status and file names that the Sender's page shows, and the web page's stop approval and email setup. Everything else is refused. The Keeper does not pass traffic on to any other network.
- The Sender lets a paired Keeper in through the tunnel for three things only: its own read-only file share, the short list of top folders, and (while pairing) the pairing step. Everything else from the tunnel is refused, and the Sender does not forward traffic either.
- Each Keeper gets its own keys and its own login for the share. Removing a Keeper deletes them.

## Checking that the keys are the same

The Sender remembers a short fingerprint of its encryption keys for each Keeper (it reveals nothing about the keys). If the keys are different later, for example after starting fresh instead of rebuilding, the Sender stops sharing with that Keeper, and its page says "Your encryption keys are not the ones ...". This stops a second full copy from piling up. A Keeper also refuses to pair with a Sender whose keys differ from those of the backups it already holds, unless your friend decides to start a new history (see [The Keeper](keeper.md#pairing-with-different-encryption-keys)).

## The remote screen's limits

The remote screen is the Keeper's own backup program screen, reached over SSH through the tunnel.

- The login key can do nothing else: it starts that screen only, with no shell, no forwarding of any kind and no environment settings from the login. The Sender checks the Keeper's host key.
- A second SSH key lets the web page approve stops and set up alert email. It can only do those two things. The Sender checks the Keeper’s host key for these requests too.
- The remote screen needs your web login. Leaving the page or going 30 minutes without typing disconnects your browser. The screen keeps running on the Keeper, so a backup or setup step started there carries on. Open the remote screen again to return to the same screen. Quitting from the remote screen ends it. Only one screen per Keeper is open at a time.
- The Keeper sets its own storage limit. See [Deleting old backup data](keeper.md#deleting-old-backup-data) for the deletions the owner can schedule.
- Changes that could lose backups or move the alert emails need a code that is emailed to the alert address first. On an updated Keeper, approving a safety stop needs a code sent to the confirmed alert address, whether you use the web page or the remote screen. This protects against someone using your Sender's web page without access to your mailbox.
- The Keeper can only back up the Sender's share folder. Adding a job for any other folder on the Keeper is refused.
- Nothing typed or shown on the screen is logged.

## Alert email password

Saving email settings on the Sender's web page asks for your Sender web password again. The Keeper machine keeps the mail password. Use an app password or a send-only account. Never use your main mailbox password.

## Where a Keeper may connect from

The Sender's firewall only lets a paired Keeper reach its share from that Keeper's own tunnel address. The share is read-only, and the Sender never follows symbolic links, so a link can't lead a Keeper outside your files. The Keeper's firewall only accepts connections from its own Sender's tunnel address.
