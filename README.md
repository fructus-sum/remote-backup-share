# Remote Backup Share

Encrypted off-site backups between friends, using two Docker containers:

- **Sender**: runs where your files are. It encrypts them on the fly and shares the encrypted view over a private WireGuard tunnel.
- **Keeper**: runs on a friend's computer or NAS. It keeps dated, encrypted backups of the Sender's files using Backup Controller. The friend can never read the files.

This project is in development and not ready for use.
