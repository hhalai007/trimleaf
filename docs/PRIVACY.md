# Privacy

Trimleaf has no accounts, no telemetry and no servers. What it reads from your phone stays on your computer.

**It goes online only when you click a button for it:**

| Button | Contacts |
|---|---|
| Download from Google (only if adb is missing) | `dl.google.com` |
| Get removal ratings, Update ratings | `raw.githubusercontent.com` |
| Download and start (face search, first time only) | `github.com`; if that fails, `media.githubusercontent.com` |
| Download and start (photo search, first time only), and the downloads under **Search settings** | `github.com`; if that fails, `huggingface.co` |

**What it keeps, and where:** `%LOCALAPPDATA%\Trimleaf` on Windows (**About** shows the exact place), or the project
folder when run from source.

| Files | Contents |
|---|---|
| `data/phones` | Past scans: app names, sizes, access, battery use, and the changes you made |
| `data/media` | Small previews of your photos, and measurements such as sharpness. If you use **Find faces**: cut-out faces, the numbers that describe them, and the names you give. If you use photo search: numbers that describe what each photo shows. Searches are not saved. If you turn them on under **Search settings**: a few small pictures from each video, and the text read in your pictures, with where it stands. Your own categories and their examples |
| `data/videos` | If you use the **Video analyzer**: small pictures from the video, faces, the numbers that describe them, the names you give, and the name and place of the video. About 20 to 100 MB for one hour. **Delete results** removes it. Not encrypted. The video itself is never copied. |
| `models` | The models for faces, photo search, languages and reading, if downloaded |
| Files you save yourself | Reports, logs, recordings and screenshots, where you choose |
| `history.jsonl` | A log of actions, including file and app names |
| `backups` | APKs you chose to save |

Delete that folder to forget everything. **Forget saved previews** removes only the photo previews, and **Delete face data** everything about faces. These files are not
encrypted, so protect your computer account as you would for the photos themselves.

**Text in pictures.** One-time codes, passwords, card, account and identity numbers are taken out before the text is saved, as far as
they are recognized. That is a guess and can miss some. **Search settings > Remove** deletes all saved text.

**Faces.** Face search never starts by itself, and nothing about faces leaves your computer. In many countries, data that
can identify someone by their face is specially protected. Use it for your own photos, not to identify strangers, and
delete the face data before you give the computer to someone else.

**On the phone:** a 10 KB helper file in `/data/local/tmp`, used while photos are shown or analyzed, or live
sensor readings are open. It stops by itself when nobody uses it. Sensor readings are only shown, never saved. Notification counts
use only the app and the time, never the content.
