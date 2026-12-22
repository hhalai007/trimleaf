# Privacy

Trimleaf has no accounts, no telemetry and no servers. What it reads from your phone stays on your computer.

**It goes online only when you click a button for it:**

| Button | Contacts |
|---|---|
| Download from Google (only if adb is missing) | `dl.google.com` |
| Get removal ratings, Update ratings | `raw.githubusercontent.com` |

**What it keeps, and where:** `%LOCALAPPDATA%\Trimleaf` on Windows (**About** shows the exact place), or the project
folder when run from source.

| Files | Contents |
|---|---|
| `data/phones` | Past scans: app names, sizes, access, battery use, and the changes you made |
| `data/media` | Small previews of your photos, and measurements such as sharpness |
| `history.jsonl` | A log of actions, including file and app names |
| `backups` | APKs you chose to save |

Delete that folder to forget everything. **Forget saved previews** removes only the photo previews. These files are not
encrypted, so protect your computer account as you would for the photos themselves.

**On the phone:** a 10 KB helper file in `/data/local/tmp`, used while photos are shown or analyzed. Notification counts
use only the app and the time, never the content.
