# The Sender's web page

For the owner of the files. This page covers everything you can do on the Sender's web page.

Open `http://<your machine>:8080` on your home network. It uses plain HTTP, and a Keeper cannot reach it. **Never forward this port on your router.** The menu has **Home**, **Keepers**, **Your files**, **Recovery**, **Notifications** and **Account**.

## Password

- **First set:** put `SENDER_PASSWORD` (at least 10 characters) in the Sender's settings and start it. After the first start, remove `SENDER_PASSWORD` and start the container again. The reminder appears under **Needs you** on Home until you restart without the setting.
- If the password is missing or too short, the login page says so and tells you to use at least 10 characters.
- **Change it:** open **Account** and enter the current password and the new one twice (at least 10 characters, and not the same as the old one). Choose **Change password**. Then everyone is logged out. To end only your current session, choose **Log out** in **Account**.
- **Lock-out:** five wrong passwords in a row lock the login for 15 minutes ("Too many wrong passwords. You can try again at ..."). Even the right password is refused during that time. It is kept over restarts.
- **Sessions:** you are logged out after 2 hours without use, or 12 hours in all.
- **Forgot it:** set a different `SENDER_PASSWORD` and restart the container. A value that was already used is not applied again, so it must be a new one.

## Setting up a new Sender

A Sender without keys asks **Is this your first time setting up Remote Backup Share?**

- Choose **Yes, this is a new setup** if you are setting up for the first time. Read the warning, then choose **Create new keys**. The recovery kit page opens next and asks for your web password.
- Choose **No, I am replacing a lost Sender** to use an existing kit. See [Rebuilding a lost Sender](#rebuilding-a-lost-sender).

If Keepers are already paired with this Sender, the page warns that starting fresh means their backups can't be continued.

## Home

Home shows how your backups are doing and when the Sender last checked. Choose **Pause updates** to stop the page from reloading every minute.

**Needs you** lists the recovery kit first, then any safety stops, email steps and the first-start password reminder. You can add a Keeper before saving the kit.

On Home and **Your files**, choose **Hide** to hide a notice. A hidden notice comes back if the situation changes. Choose **Show them again** to bring back all hidden notices. Setup steps stay visible. The notice that every Keeper has your new address goes away a day after it first appears.

## Keepers

A Keeper is a friend's computer that keeps a locked copy of your files. They can't read them. Home shows a badge for each Keeper. When there's a task for that Keeper, look under **Needs you**. Here are the status messages you may see:

| What it says | What it means |
| --- | --- |
| Checking this Keeper... | The page has not asked yet |
| Backing up normally. Last copy 3 hours ago. | All is well |
| Copying now. | A backup is running |
| Copy is overdue. | A backup is later than planned |
| Last copy failed. | The last backup did not work. The Keeper tries again by itself |
| Last night's copy didn't happen. Trying again every 15 minutes. | The Keeper could not make last night's copy and keeps trying |
| Last night's copy didn't happen. Next try 15 Dec, 02:00. | Last night's copy was missed. The next one is planned for that time |
| The last copy was held back to protect your files. | A safety stop is waiting |
| Paused: a safety stop needs you. | Some changes wait for you to approve them (see [Safety stops](#safety-stops)) |
| Paused. | Backups are paused |
| This backup is switched off. | A job is turned off on the Keeper |
| No copy yet. | A backup has not run yet |
| No backup is set up yet. | The Keeper has no backup jobs yet |
| Nothing to back up yet. | There is no folder in `/data` yet |
| This Keeper needs your attention. | Open the remote screen |
| This Keeper needs its owner's attention. | Something on the Keeper needs its owner. Ask them to check it |
| Waiting for you to set up email. | See [Email step](#email-step) |
| Waiting for you to finish the email step. | The address is confirmed. An updated Keeper clears its email hold automatically. An older Keeper may still ask you to clear the pause |
| Can't reach this Keeper since 28 Nov, 14:05. | The Sender can't reach it. Small print: either "The private connection is up, but the Keeper did not answer." or "The private connection is down. Is the Keeper switched on and running?" |
| Your encryption keys are not the ones (name)'s backups were made with. Restore your settings folder or rebuild from your recovery kit. | See [Troubleshooting](troubleshooting.md) |

Home only says "Everything is backed up." when every folder has its latest planned copy.

Open **Keepers** and choose a Keeper by name to see its folders, last and next copy times when known, how much space it uses and what to do next. If the Sender cannot reach the Keeper, its page lists things to check. You can also open its remote screen there.

After you fix a problem, choose **Run missed backups** on the Keeper's page to get a safe copy straight away. It only backs up folders whose last copy was missed or failed.

### Download a Keeper's logs

On the Keeper's page, choose **Open logs**, choose how far back to go, then choose **Download logs**. This can take up to 3 minutes. You get a zip file with `keeper.txt` and `backup-program.txt`.

The Sender shows the names of your files wherever it can read them. Think before passing the zip file on.

The Keeper needs version 0.1.26 or newer. Its owner can switch off log downloads.

### Free space warnings

A Keeper warns when it is running short of space. On the Keeper's page, **Free space warnings** shows two levels. The first is when it warns. The second is how much it keeps free: backups that would use that space are skipped. If the Keeper has a size limit, both levels count against the limit.

To change them, choose **Change**, type the two numbers and choose **Email me a code**. The Keeper emails a code to the address it sends alerts to, and the email lists the old and new levels. Type the code on the Sender to save them. The code works once, for 30 minutes. The Keeper's email must be set up and confirmed first. The new levels apply from the Keeper's next backup. An older Keeper may say it can't do this yet. Ask its owner to update it.

The numbers are whole percentages. Keep at least 1% free, warn below 100%, and keep no more free than the warning level.

If a Keeper has not answered for more than 2 days, the home page says so, and the log says it once a day. Time while the Sender itself was stopped is not counted. Nothing is emailed.

Home and **Your files** show how many links in the folders you back up could not be copied. Links left out by a skip rule do not count. See [Limits](limitations.md#links).

## Adding a Keeper

1. On **Keepers**, choose **Add a Keeper**, type a name you will recognise (up to 64 characters) and choose **Create a code**. The Sender needs `SENDER_ENDPOINT` set to do this.
2. On **Code for** your Keeper, choose **Copy** under **Copy the message for your friend** and send it privately. It includes the code and the steps your friend needs to follow. Use **Show the code only** to see the code on its own. This is your only chance to copy it. Treat it like a password.
3. Your friend follows the steps in the message (also in [The Keeper](keeper.md#installing-and-pairing)).
4. The code works once and runs out after 24 hours. Until it is used, it appears on Home and **Keepers** with **Cancel the code**. The row also says when your friend’s Keeper is checking the connection.
5. If your friend sees a pairing error, see [Pairing troubleshooting](troubleshooting.md#pairing-on-the-keeper).

## Removing a Keeper

Open **Keepers** and choose the Keeper by name. **Remove this Keeper** is on that Keeper’s page. On the confirmation page, choose **Keep this Keeper** to go back or **Remove this Keeper** to confirm. Backups to that Keeper stop. The copies already on it stay there but can't be updated, and it can't connect again without a new code. Your friend can delete the old copies themselves. You can also remove a Keeper with `rbs-sender keeper remove <Keeper ID>`.

## Recovery kit

Open **Recovery** (`/recovery`) to see whether you have saved the kit and when. A bookmark to `/kit` still opens the kit’s password prompt. The kit opens your backups if this machine is lost. You only need to save it once.

- **Download the kit** gives you `recovery-kit.txt`, which includes the restore instructions.
- **Print** opens a printable copy with the master key in large print and the restore instructions.
- **Show the kit** opens a page where you can expand **Show the text** to read the kit on screen.

Type your web password again to download, print or show the kit. Once you have put a copy somewhere safe, choose **I've saved it somewhere safe** to record the date. This also makes the email step available. Keep the kit away from the Sender, for example in a password manager or on paper. Anyone with the kit and a copy of your backups can open them.

<a id="check-my-recovery-kit"></a>

## Test my kit

In **Recovery**, choose **Test my kit** and give it your `recovery-kit.txt`. Choose the file or paste its text. If you only have the paper copy, paste the master key line. The result tells you whether the kit opens this Sender's backups. You can check up to 10 times in 10 minutes per login. A failed check does not count towards the password lock-out. The page shows no kit details and the Sender logs only whether the kit matched. After a match, **Recovery** shows **Last tested on** with the date.

The results:

- "Your recovery kit matches this Sender. Keep it safe, away from this NAS."
- "This kit does not match this Sender. It may be from a different Sender or from before its keys were changed. Save a new kit from 'Recovery kit'." The part that does not match is named.
- When the kit has only some of the parts (for example only the master key), it says which part matched and which could not be checked.

## Notifications

Your NAS can send you a message when something needs you. This is optional, and it is off until you set up at least one way to reach you. The Keeper's own alert emails are not changed.

Open **Notifications** and set up any of these. Each has a **Send a test** button, and you can remove it again.

- **Email:** your mail server, port, the kind of secure connection, a user name and password, and the address to send to. Use an app password (a separate password your email provider makes for one app) or a send-only account, never your main mailbox password. **Not encrypted** works only for a mail server on your home network, with no user name or password.
- **ntfy:** a free app for your phone. Install it, subscribe to the same topic name as on the page, then save. Keep the topic name hard to guess: anyone who knows it can read your messages. An address starting with `http://` works only for your own server on your home network.
- **Telegram:** make a bot with BotFather, open it and press **Start**. Paste the bot key, then use **Find my chat number** or type the number.

Then tick how you want to hear about each thing:

| What happened | When you get a message |
| --- | --- |
| Keys don't match | A Keeper's backups were made with different keys |
| Keeper out of reach | It has not been reached for the number of hours you set. This is off (0) until you set it |
| Backup not confirmed | A Keeper was out of reach when a backup was due, and still is after the waiting time (3 hours). One message lists the folders |
| Save your recovery kit | Every 24 hours until you say it is saved |
| Test your recovery kit | 3 months after it was saved or last tested, then again every 3 months until a test works |

You can change the numbers under **Timing**. Each problem is told once, with no message when it is over. A problem that started before you set anything up is sent once you do, if it is still there. Folders that are paused or switched off are left out.

Messages hold the names of your Keepers and folders and some times, never file names. They pass through the mail, ntfy or Telegram service you chose. Passwords and keys are saved in the Sender's `/appdata` folder and are never shown again. If you change a server's address or settings, type its password again. A certificate that can't be checked is always refused.

If a message can't be sent, the Sender tries again three times, and **Notifications** shows **Last message failed** until one gets through.

## Email step

A new Keeper holds its backups until you confirm the alert address. After saving your recovery kit, choose **Set up email for** your Keeper under **Needs you** on Home, or **Set up email** on the Keeper’s page.

**Your friend's Keeper machine keeps the mail password.** Use an app password or a send-only account. Never use your main mailbox password. The Sender leaves the mail password field blank when you return to the form.

1. Enter the mail server, port, user name, mail password and alert address. Choose **STARTTLS** or **SSL**, then choose **Save** and enter your Sender web password again. If you already confirmed an alert address, enter the code sent to the old address to confirm the change.
2. Send a test email and check that it arrives.
3. Under **Confirm the address**, ask for a code and enter the code sent to your alert address.

The Keeper allows three test emails an hour, including failed tests. It also allows three confirmation code requests an hour, and a code you confirm no longer counts towards that limit.

An updated Keeper lifts its email setup hold and starts a backup cycle by itself once you confirm the address. Any other pauses still apply. It can take a minute for the Sender to show the change.

If the setup page opens the remote screen, or you choose **Use the remote screen instead**, press `m` (More), then choose **Settings**, **Email** and **Set up email**. Enter the mail details, then choose **Confirm this address** under **Email** and enter the emailed code. If an older Keeper asks you to clear the email pause, follow the instructions above its remote screen.

## The remote screen

On a Keeper's page, choose **Open the remote screen** to use that Keeper's backup controls in your browser. Home also offers **Remote screen** for Keepers with no email or safety-stop task. For those tasks, use **Needs you**. The **What to do** section above the screen gives you the keys and steps for the task you opened.

- Leaving the page or going 30 minutes without typing disconnects your browser. The screen keeps running on the Keeper, so a backup or setup step started there carries on. Open the remote screen again to return to the same screen. Quitting from the remote screen ends it. Logging out or losing contact with the Keeper also disconnects your browser. One screen per Keeper can be open at a time.
- Nothing you type or see is logged.
- Choose **Done, back to** your Keeper above the screen to leave. Using only the keyboard? While you are in the remote screen, press **F6** to leave it and move to the **Done** button (Tab and Esc go to the Keeper's screen, not your browser). After a disconnect, choose **Open it again** to return to the same screen.
- **On a phone:** the keys are below the remote screen. Choose **Keyboard** to type an address, a code or a word such as `yes`. Turn your phone sideways if you need more room.
- **With a physical keyboard:** open **Keys** to see how to move around, pick an option or redraw the screen.

To approve a stop on the remote screen, press `s` and choose the stop. Choose **Show the files** to review them, then go back and choose **Approve this change**. An updated Keeper asks for the code it emails to your alert address.

To change a folder’s backup rules, press `m` to open **More**, choose **Settings**, then choose the folder name. See [Changing the backup rules](keeper.md#changing-the-backup-rules).

## Safety stops

When a backup stops for safety, choose **Review the stop** under **Needs you** on Home or on the Keeper’s page. The page shows the folder, the time it stopped, and the counts of changed, deleted and new files. Open **Deleted**, **Changed** or **New** to see the file names in each group. The page says if the list is cut short. Older stops may show a single list without saying which files were deleted. A spot check lists files that differ from their backup copies. A name the Sender could not read appears as “(a file name that could not be read)”.

If you made the changes, choose **Email me a code** under **Approve these changes**. Enter the code sent to your confirmed alert address and choose **Approve**. Each stop needs its own code. If you did not make the changes, leave the stop in place and look into it first.

The code stops someone who can use your Sender's web page but has no access to your mailbox from approving a stop. If the web page does not offer approval for your Keeper, use [the remote screen](#the-remote-screen).

**Safety stop limits:** each folder can use its own limits, or the usual ones. Open the remote screen and choose **More > Settings > (the folder's name) > Safety stop limits**.

## Your files

Home and **Your files** show the backup state of each folder and its last copy time when known. Your Keepers can see the folder names, but nothing inside them. Check **Your files** for these details.

- files that sit directly in `/data` ("N files sit directly in /data and are not backed up. Put them in a folder.");
- folders not backed up because they are hidden (a name starting with `.`, `@` or `#`, or `lost+found`) or because the name is too long (over 80 characters);
- links that could not be copied, listed by folder with their paths.
- folders that were renamed or removed. The notice names the Keepers that still have the old job and any that could not be checked. On each Keeper that still has the job, open the remote screen and choose **More > Settings > (old folder name) > Remove this job**. Existing backups stay. The notice clears by itself once the Sender can check that no Keeper still has the job.

To change how many copies are kept, or snapshot or mirror, for a folder on one Keeper, open its remote screen and go to **More > Settings > (the folder's name)**.

## Files to skip

A short list of common junk files is left out of every backup, in all folders and on all Keepers:

`.DS_Store`, `._*`, `Thumbs.db`, `desktop.ini`, `.Trash-*`, `.Trashes`, `$RECYCLE.BIN`, `#recycle` (written `\#recycle` in the list), `@eaDir`, `*.tmp`, `~$*`, `*.part` and `*.crdownload`.

In **Your files**, choose **Files to skip for all folders** to edit the shared list. Choose **Files to skip** next to a folder to add rules just for that folder. Open **About the format** for examples and rules. Clear the folder's list and save to remove it.
After a restart, the Sender applies saved skip-list changes at once.

Each list can have up to 200 lines. Together the lists can have up to 1,000 lines, including lists for folders that are gone. A folder rule such as `cache/` matches at any depth inside that folder. A rule such as `/cache` or `projects/cache` starts at the top of the folder. Folder lists can only add to the shared list. They can't use a line starting with `!` or a rule that skips the whole folder, such as `*`, `**`, `/` or `**/*`. To stop backing up a whole folder, move it out of the shared folders.

- Write one name on each line, at most 200 lines of at most 200 characters each. A `*` stands for any letters, and a `?` for any one letter. A name without a slash matches in every folder.
- A line that starts with `#` is a note. To skip a name that really starts with `#`, write `\#` first.
- These characters can't be used: `( ) [ ] { } + | ^` and `\` (except in `\#` at the start). The page says which line has one.
- **Restore the defaults** asks you to confirm before replacing the shared list and keeps all folder lists. If the defaults would take you over 1,000 lines, remove some lines first. **Keep my list** takes you back to your edits.
- Choose **Save** to submit your changes. **Working** checks every five seconds and returns to the page you saved from when the change is ready. It names the Keepers whose backups are still running. A running backup can delay the change for up to 24 hours. The three-hour limit applies only when files are left open and no backup is running. If either limit is reached, a copy using those files may have to run again.
- When the list changes, the Sender stays running and opens its encrypted view and file share again. Keepers reopen the share by themselves at their next folder check.
- Files you start skipping look deleted to the Keepers, so a safety stop may ask you to approve.
- A skipped file is simply not in the backup. The recovery kit and restoring are not affected.

When you rename or remove a folder, its list appears under **Lists for folders that are gone**. Its rules apply again if a folder comes back under the old name. After renaming a folder, move the list to the new name to keep using its rules. Choose **Move to another folder** and pick the destination. The destination's lines come first and repeated lines are kept once. If the result would have more than 200 lines, shorten one of the lists first. Choose **Delete** and confirm if you no longer need the old list.

If the Sender can't read the saved folder lists or they exceed the combined limit, Home shows a problem and the Sender keeps using the last rules it applied. If it has never applied any rules, it keeps the encrypted share closed.

## Changing your address or port

1. Set `SENDER_ENDPOINT` to the new public name and port and restart the Sender. Keep the old address and port working.
2. Wait until Home says **Every Keeper has your new address. You can now change your router or port.** This message stays for seven days after the last Keeper confirms. Open **Keepers** to see who is still waiting. A connected Keeper keeps using the old address while it works.
3. Change the router rule or port. Each Keeper tries the new address when it loses contact with the old one.

If a Keeper was off and missed the change, open its page and copy the message under **Keeper was off?**. Your friend can use it to [set the new address](keeper.md#when-the-senders-address-changes).

## Getting files back

Open **Getting files back** from **Recovery** or from **Lost your NAS? How to get your files back** on the login page (`/restore-help`). The guide lists what you need, then walks you through getting a copy from your friend, restoring it with Docker, and keeping the restored files and kit safe. Use **Copy** beside each command. Open the Linux or paper-key instructions if you need them. **Print this page** opens a view you can print from your browser.

## Rebuilding a lost Sender

If the Sender (or its settings folder) is gone but your files and your Keepers' copies are fine, you can carry on with the same backup history:

1. Set up a new Sender with the same files in `/data` and a new, empty settings folder. Log in. Choose **No, I am replacing a lost Sender**.
2. Choose your `recovery-kit.txt` file, or paste its text, and choose **Rebuild this Sender**. The Sender checks the kit before it saves anything. It needs the whole file, not only the master key.
3. Choose **Add a Keeper** for each Keeper again and send each friend a new code. They pair as before. Their backups continue where they left off, and only the changes are copied.

If the kit is damaged or does not fit, the form keeps your text and explains the problem so you can try again.

**For a lost Sender, use your existing recovery kit.** Creating new keys would prevent this Sender from continuing the old backups. If you have a copy of the Sender's settings folder (`/appdata`), you can put it back and your Keepers will stay paired.

If a Keeper holds backups made with other keys than the Sender now has, the Keeper refuses to pair, and your friend decides what to do. See [The Keeper](keeper.md#pairing-with-different-encryption-keys).

## Upload speed limit

Set `MAX_TRANSFER_SPEED_MBPS` on the Sender to the most upload speed (in megabits per second) that all backups to all Keepers may use together. It keeps a big first backup from swamping your own internet. Empty or 0 means no limit. Change it and restart the container. The log says "Uploads to Keepers are limited to N Mbit/s in total." or "Uploads to Keepers are not speed-limited." If a Keeper has a limit too, the lower one applies. Speed limits work on Unraid too. If the limit can't be set, the log says so in one line and backups run at full speed. You can use your router's own limit.

The version is shown at the bottom of the Sender’s pages. See [Which version is running](updating.md#which-version-is-running).
