# How it works

Trimleaf is a Python and Qt (PyQt6) desktop app that runs `adb` commands and reads their output.

| Part | Job |
|---|---|
| `adb.py` | Runs adb with time limits; finds, pairs and connects devices |
| `parsers.py` | Turns `dumpsys` text into data. Pure functions, no device access |
| `scanner.py` | Runs the commands of a scan side by side and combines the results |
| `battery.py` | Matches energy use with behaviour, and picks fixes |
| `memory.py` | Saved scans, comparisons, the change journal, before-and-after battery results |
| `actions.py`, `changes.py` | Everything that changes the phone, with undo and recipes |
| `media.py`, `onphone.py`, `looks.py` | Photo library, the on-phone helper, photo analysis |
| `stream.py` | Plays videos over a local web server that only this computer can reach |
| `docs.py` | Finds documents and their versions |
| `ui/` | The interface |

## Rules it follows

- **Unknown is not zero.** Missing data never matches a filter, so it cannot get an app selected for removal.
- **Phones differ.** Parsers accept missing parts. Data that is unavailable is shown as unknown.
- **Names are checked before they reach a shell,** and paths are quoted. Deleting outside shared storage is refused.
- **One failure never stops the rest,** and every result is reported.

## The photo helper

Copying every photo over Wi-Fi to look at it would take far too long. `helper/Looker.java` runs on the phone through
`app_process` as the adb user. It shrinks and measures photos there and returns about 10 KB for each. It is not an
installed app, only reads media, and ends when the connection closes. If a phone does not allow it, Trimleaf fetches
pictures instead.

The compiled `trimleaf/looker.dex` is included. To rebuild it, run `python helper/build.py` with a JDK and the Android
SDK.
