# Settings

For anyone setting up the containers. This page explains the settings, folder mappings, ports and permissions for the Sender and Keeper. The Unraid templates include the fields needed for a typical setup.

Settings are environment variables. A setting marked "first start only" is read once; remove it afterwards.

## The Sender

Image: `ghcr.io/fructus-sum/rbs-sender`

### Environment

| Name | Meaning | Default | When it is read |
| --- | --- | --- | --- |
| `SENDER_ENDPOINT` | The public name (or address) and WireGuard port your Keepers connect to, such as `backup.example.org:51820`. Needed to add a Keeper. If you use another host port than 51820, use that number here. | none | Every start, and when you add a Keeper |
| `SENDER_PASSWORD` | The web page password, at least 10 characters. A password that was already used is not applied again; a different one replaces the current password and logs everyone out. The page asks you to remove it after the first start. | none | First start only (every start while it is set) |
| `SENDER_SUBNET` | The private network used inside the tunnel. Change it only if it clashes with yours. It must be a private network of /29 or larger, written with its own first address, such as `10.254.0.0/24`. The Sender is the first address and each Keeper gets one after it. | `10.254.0.0/24` | Every start |
| `MAX_TRANSFER_SPEED_MBPS` | The most upload speed all backups to all Keepers may use together, in megabits per second. A whole number up to 10000. Empty or 0 means no limit. | no limit | Every start |
| `TZ` | Your time zone, for example `Europe/Berlin`. It sets the times shown on the web page. | `Europe/London` | Every start |

A wrong value is refused with a message in the log (for example "SENDER_SUBNET must be a private network of /29 or larger.").

### Folders (volumes)

| Folder in the container | What it is for |
| --- | --- |
| `/data/<name>` | One for each folder you want backed up. Map it read-only (`:ro`). Each folder directly inside `/data` is its own backup, named after it. |
| `/appdata` | The Sender's keys, settings, Keeper list, skip list and web password. **Keep it, and back it up, but not into a folder that is backed up.** |

### Ports

| Port | What it is for |
| --- | --- |
| `51820/udp` | WireGuard. Forward it on your router to the Sender. The left number in the mapping is the port on your machine: change it if 51820 is taken, and use the same number in `SENDER_ENDPOINT`. |
| `8080/tcp` | The web page, for your home network only. **Never forward it on your router.** |

### Rights

| Right | Why |
| --- | --- |
| `NET_ADMIN` | WireGuard and the firewall inside the container |
| `SYS_ADMIN` | Mounting the encrypted view |
| `/dev/fuse` | The encrypted view |
| `/dev/net/tun` | The tunnel, when the host has no WireGuard of its own |

The Sender never runs with `--privileged` or on the host network, and the encrypted share to the Keepers is never a `hard` mount.

Use `restart: unless-stopped`: if the Sender's encrypted view or file share stops, it exits so Docker starts it again.

## The Keeper

Image: `ghcr.io/fructus-sum/rbs-keeper`

### Environment

| Name | Meaning | Default | When it is read |
| --- | --- | --- | --- |
| `RBS_PAIRING_CODE` | The pairing code from the Sender (starts with `RBS1-`). | none | First start only. The Keeper pairs, says "Paired" and stops. |
| `RBS_START_NEW_HISTORY` | Set to `1` to pair with a Sender that has different encryption keys from the ones the backups here were made with. The older backups are kept and new ones go to new folders next to them. | none | Only while pairing. Remove it afterwards. |
| `SENDER_ADDRESS` | The Sender's new public name and port in `name:port` form. Use it if the Keeper missed an address change. The Keeper saves it and applies the same value once, so you can remove the setting after it connects. | none | Every start |
| `KEEPER_LIMIT_GB` | The most the backups may use, in whole gigabytes. Empty means no limit. | no limit | Every start |
| `MAX_TRANSFER_SPEED_MBPS` | The most backup speed, in megabits per second. A whole number up to 10000. Empty or 0 means no limit. | no limit | Every start |
| `ALLOW_LOG_DOWNLOAD` | Lets your friend download this Keeper's logs from their Sender. `yes` or `no`. See [Logs your friend can download](keeper.md#logs-your-friend-can-download). | `yes` | Every start |
| `TZ` | Your time zone. It sets the time of the daily backup (02:00). | `Europe/London` | Written into the backup settings the first time the Keeper starts after pairing. After that, change the time zone in the backup program's settings. |

### Folders (volumes)

| Folder in the container | What it is for |
| --- | --- |
| `/backups` | The dated, locked copies. It needs enough free space. |
| `/var/lib/rbs` | The Keeper's keys from pairing. **Keep it:** if it is lost, the Keeper must be paired again. |
| `/etc/backup-controller` | The backup program's settings |
| `/var/lib/backup-controller` | The backup program's own records (what was backed up and when). Its own volume. If a record of past backups is damaged, the Keeper sets it aside and rebuilds it from the backups. It also sets aside any booked deletions it cannot read. |
| `/var/log/backup-controller` | The backup program's logs |

### Ports

None. The Keeper publishes no ports. It connects out to the Sender.

### Rights

| Right | Why |
| --- | --- |
| `NET_ADMIN` | WireGuard and the firewall inside the container |
| `SYS_ADMIN` | Mounting the Sender's share |
| `DAC_READ_SEARCH` | Reading the mounted share |
| `/dev/net/tun` | The tunnel, when the host has no WireGuard of its own |

The Keeper never runs with `--privileged`, on the host network, or with a `hard` mount.

## Running a Sender and Keeper on the same host

For reciprocal off-site backups, use standard Docker bridge networking. Each container has its own network interfaces and routing table, so the same default WireGuard subnet is expected to work in both directions, provided it does not overlap another network used by the containers. This reciprocal setup has not yet been validated on real machines for this guide. Do not share network namespaces or use host networking.

Keep settings and storage folders separate. Never include your Keeper's backup storage or either container's settings in the folders shared by your Sender.

Both containers may transfer data at once. If this affects your internet connection or disks, use the speed limits above or stagger per-folder schedules using [Changing the backup rules](keeper.md#changing-the-backup-rules). Staggering does not guarantee that long backups will not overlap.

## AppArmor (Debian, Ubuntu and similar)

Hosts that use AppArmor apply a default profile to Docker containers that blocks mounting the encrypted view (Sender) and the share (Keeper). On those hosts, remove the `#` marks in front of these lines in the Compose examples:

```yaml
security_opt:
  - apparmor=unconfined
```

This switches off Docker's default profile for that container only. If the Sender or the Keeper does not start on such a host, this is the first thing to try. Unraid does not use AppArmor, so its templates leave the line out.

## Checking the version

See [Which version is running](updating.md#which-version-is-running).
