# Troubleshooting

For anyone with a problem. Each entry starts with what you see, then what to do. The container's log (`docker logs rbs-sender` or `docker logs rbs-keeper`) says what is wrong, in plain words. When you ask for help, include the log with any names or addresses you don't want to share removed.

## Starting the containers

| What you see | What to do |
| --- | --- |
| The Sender or the Keeper does not start on Debian or Ubuntu, or the mount fails | Remove the `#` marks on the AppArmor lines in the Compose file. See [Settings](settings.md#apparmor-debian-ubuntu-and-similar) |
| "SENDER_ENDPOINT is needed: the public name and port your Keepers connect to, such as home.example.org:51820." | Set `SENDER_ENDPOINT` on the Sender |
| "SENDER_ENDPOINT must end in a port number." | Use the form `name:port` |
| "SENDER_SUBNET must be a network such as 10.254.0.0/24 ..." or "... a private network of /29 or larger." | Fix or remove `SENDER_SUBNET` |
| "MAX_TRANSFER_SPEED_MBPS must be a whole number of megabits per second, such as 20, or empty for no limit." | Use a whole number up to 10000, or leave it empty |
| "KEEPER_LIMIT_GB must be a whole number of gigabytes, such as 500, or empty for no limit." | Use a whole number of at least 1, or leave it empty |
| "The speed limit could not be set on this system, so backups run at full speed." (or "The upload limit ...") | Your host can't limit speed for the container (Unraid 7.3 is one such host: its kernel has no traffic-control modules). Backups still run. Use your router's own limit instead |
| "Could not set up the encrypted view. Is /data mounted?" or "Could not open the encrypted view of /data." | Check that the folders are mapped into `/data`, and that `/dev/fuse` and `SYS_ADMIN` are given |
| "The encrypted view's password file is missing from the Sender's saved settings. Restore it from your recovery kit; it will not be remade." | Put your old `/appdata` back, or rebuild from your recovery kit |

## The Sender's web page

| What you see | What to do |
| --- | --- |
| "No password has been set yet. Add SENDER_PASSWORD ..." | Add `SENDER_PASSWORD` (at least 10 characters) and restart the container |
| "The password in SENDER_PASSWORD is too short, so it was not saved." | Use at least 10 characters |
| "That password is not right." | Try again. Five wrong tries in a row lock the login for 15 minutes ("Too many wrong passwords. You can try again at ...") |
| You forgot the password | Set a different `SENDER_PASSWORD` and restart. A value that was used already is not applied again |
| "Is this your first time setting up Remote Backup Share?" | Follow [setup or rebuild a lost Sender](sender.md#setting-up-a-new-sender) |
| "Save your recovery kit. Without it your backups can't be opened if this NAS is lost." | Open **Recovery**, save the kit, and choose "I've saved it somewhere safe" |
| "That is too many checks. Please try again in a few minutes." | **Test my kit** in **Recovery** allows 10 checks in 10 minutes |
| "This kit does not match this Sender ..." | You have a kit from another Sender or from before its keys changed. Use the right kit, or save a new one from **Recovery** |
| "The remote screen could not be opened. Go back and open it again." | Choose **Open it again** if offered, or open the screen from the Keeper’s page |
| "The remote screen is not available in this copy of the Sender." | Update the Sender image. See [Updating](updating.md#how-to-update) |
| "The Sender could not read the list of files from this Keeper. Try again in a moment." | The Keeper did not answer. Check that it is running |
| "N files sit directly in /data and are not backed up." | Put them in a folder |
| "The mail server said no. Check the server, port, security and password." (email step) | The page does not show the mail server's own words. Ask your friend to run `docker exec rbs-keeper backupctl notifications test-email` on the Keeper: it sends a test with your details and prints the reason. "Server not connected" there means the mail server closed the connection, which hides the real reason; check that the port and security go together (587 with STARTTLS, 465 with SSL) and, for Gmail, that you use an app password |
| "Too many test emails in the last hour (the Keeper allows three, sent or not)." | Wait up to an hour after the first test. The command above is not limited. Asking for a confirmation code has its own limit of three an hour |

## Keeper status on the Sender

| What you see | What to do |
| --- | --- |
| "Can't reach this Keeper since ...", small print "The private connection is down." | Check that your friend's Keeper is running and online, and that the Sender's UDP port is forwarded and `SENDER_ENDPOINT` is a name or address and port the Keeper can reach |
| "Can't reach this Keeper ...", small print "The private connection is up, but the Keeper did not answer." | The Keeper container is stuck or starting. Ask your friend to restart it |
| "Waiting for you to set up email." | Save the recovery kit, then follow the [email step](sender.md#email-step) from the Keeper’s page |
| "Waiting for you to finish the email step." | The address is confirmed. Give an updated Keeper a minute to lift the email hold and start a backup cycle. If you use an older Keeper, follow the instructions above its remote screen |
| "Paused: a safety stop needs you." | Choose **Review the stop**. If you made the changes, approve with the code sent to your alert address. On the remote screen, press `s`, choose the stop and review the files before choosing **Approve this change**. An updated Keeper asks for the emailed code there too. See [Safety stops](sender.md#safety-stops) |
| "Copy is overdue." / "Last copy failed." | If the Keeper cannot reach the share, it tries again every 15 minutes. For repeated failures, check the Keeper’s log and free space |
| "The Keeper is short of space, so copies are being skipped." | Free space on the Keeper, or raise `KEEPER_LIMIT_GB` |
| "Your encryption keys are not the ones (name)'s backups were made with. Restore your settings folder or rebuild from your recovery kit." | The Sender has other keys than when this Keeper's backups were made, so it no longer shares with it. Put your old settings folder back, or rebuild the Sender from your recovery kit, and restart it |
| A home-page notice "(name) has not been in touch for 3 days. Ask its owner to check that the NAS and the Keeper container are on." | The Keeper has been silent for over 2 days. Ask your friend to check it |
| "N links in your files are not being backed up" | See [Limits](limitations.md#links) |
| "'photos' was renamed to 'pictures' (or is gone)." | The old backups stay on each Keeper. To stop the warnings, remove the old job on each Keeper's remote screen: More, Settings, (old name), Remove this job |
| **Working** says "Waiting to apply your lists." | Wait for the Sender to apply the list. See [Files to skip](sender.md#files-to-skip) for how long it waits |
| "Line N has a character that cannot be used here" in **Files to skip** | Remove that character. `( ) [ ] { } + | ^` and `\` can't be used |

## Pairing (on the Keeper)

| What you see | What to do |
| --- | --- |
| "Paired. Remove the pairing settings and start the container again." | That is normal. Remove `RBS_PAIRING_CODE` and start the container again |
| "This pairing code has already been used. Remove it from the container settings and start again." | Remove the code. If you need to pair again, ask for a new code |
| "This Keeper is not paired yet. Add the pairing code from your friend's Sender to the container settings and start it again." | Add the code |
| "The Sender did not answer. The code may have been used already or run out, or the Sender's address and port cannot be reached from here." | Check that the code is under 24 hours old and has not been used, and that the Sender's UDP port is forwarded and its name works. Ask for a new code if needed. If an earlier try got further (see the next row), the Sender is still holding the code for it: stop the Keeper, wait 25 minutes, then start it once |
| "Pairing failed: The Sender's pairing service did not answer." | The Keeper reached the Sender, but the Sender's reply was lost. The Sender holds the code for that try for up to 25 minutes (15 minutes, then its next check every 10 minutes), and answers nothing on the code until then, so retries fail with "The Sender did not answer". Stop the Keeper, wait, then start it once. If it keeps happening, ask the owner to update the Sender: older Senders could lose this reply |
| "This pairing code is missing its start: it must begin with RBS1-." | Part of the code was left behind when it was copied. Copy the whole line from the message again, starting at `RBS1-` |
| "Pairing did not finish. Nothing was kept on this Keeper. You can start the container again with the same code until it runs out." | See the lines "test ...: FAILED" in the log for the step that failed, fix it, and start again |
| "This Sender's encryption keys are different from the ones the backups here were made with ..." | Your friend rebuilds their Sender from their recovery kit, or you add `RBS_START_NEW_HISTORY=1` and pair again. See [The Keeper](keeper.md#pairing-with-different-encryption-keys) |
| The pairing code does not work | It works once and runs out after 24 hours. Make a new one |

## While running (Keeper log)

| What you see | What to do |
| --- | --- |
| "Lost contact with the Sender at 14:05. Trying again." | Nothing, if it is brief. It checks the tunnel every 30 seconds, looks the Sender's name up again, and sets the tunnel up again. "Back in contact with the Sender after N minutes." means it worked. If it never does, check that the Sender is running and its UDP port is open |
| "The Sender's name could not be looked up; using its last address." | The Keeper keeps the last address and tries again. Check the Sender's dynamic DNS name |
| "The Sender has not answered yet. Check that its address and port can be reached." | Same as above |
| "Backups are on hold: Waiting for the owner to confirm the email address." | Normal until your friend finishes the email step |
| "The Sender's folder list is ..." (a folder list problem) | The Keeper ignores a list that looks wrong and tries again in 10 minutes. Check that both sides are on a recent version |
| "The Sender's files were set up again, so the share is being opened again." | Normal after the Sender's container was created again |

## Slow or fast backups

- **Backups are too fast or too slow for the connection:** set `MAX_TRANSFER_SPEED_MBPS` on the Keeper (limits what arrives) or on the Sender (limits what all backups upload together, so your own internet stays usable). If both are set, the lower one applies.
- The first backup of each folder is a full copy and takes a long time. This is normal.

## Getting files back

See [If something goes wrong](restore.md#if-something-goes-wrong) in the restore guide.


## I changed my address or port

If the old address still works, follow [the Sender's address change steps](sender.md#changing-your-address-or-port). If you already changed the address and a Keeper can't connect, send your friend the new public name and port. Ask them to add `SENDER_ADDRESS=name:port` to the Keeper's settings and restart it. Then check that the Keeper can open the Sender's share. Your friend can remove the setting after the Keeper connects.
