# How it works

Trimleaf is a Python and Qt (PyQt6) desktop app that runs `adb` commands and reads their output.

| Part | Job |
|---|---|
| `adb.py` | Runs adb with time limits; finds, pairs and connects devices |
| `parsers.py` | Turns `dumpsys` text into data. Pure functions, no device access |
| `scanner.py` | Runs the commands of a scan side by side and combines the results |
| `battery.py` | Matches energy use with behaviour, and picks fixes |
| `vitals.py` | Live readings, hardware, sensors, storage and daily use |
| `controls.py` | Settings, switches and commands behind Phone tools |
| `memory.py` | Saved scans, comparisons, the change journal, before-and-after battery results |
| `actions.py`, `changes.py` | Everything that changes the phone, with undo and recipes |
| `media.py`, `onphone.py`, `looks.py` | Photo library, the on-phone helper, photo analysis |
| `vision.py` | Runs the neural networks with ONNX Runtime |
| `scenes.py` | Finds photos by what they show, by examples, and in more languages |
| `clips.py` | Finds videos and the moment in them |
| `film.py` | Takes pictures out of a video, with the FFmpeg libraries that come with Qt |
| `videos.py` | The video analyzer: people, their moments, and the search inside a video |
| `reader.py` | Reads text in pictures at any angle, and leaves out what is secret |
| `words.py` | Finds texts by words, forgiving wrong letters |
| `faces.py` | Finds faces and groups them into people |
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

`helper/Senses.java` is in the same file. While the sensor window is open, it listens to the standard sensors and sends
their newest values five times a second. Both helpers stop by themselves if the connection is lost without notice.

## Faces

1. YuNet looks for faces in the 256-pixel previews that already exist, doubled in size. This takes milliseconds.
2. Only for photos with faces, the helper cuts them out of the original at up to 2048 pixels and sends 192-pixel squares.
3. A second, stricter check drops false finds. SFace turns the rest into 128 numbers each.
4. The most alike faces are joined first, and two groups only when they are alike on average, so one chance
   resemblance cannot chain two people together. Two faces in one photo are never the same person.

People you named or corrected keep their faces; later scans only add to them.

## Photo search

CLIP turns pictures and words into 512 numbers each, which are close together when they fit. Trimleaf measures the
middle of every preview, then its four corners enlarged. A search compares the words with both, and subtracts what fits
every photo a little. On 1,000 labelled photos this raised the average precision from 0.56 to 0.65. A larger, newer
model (SigLIP 2) scored 0.52 in the same test, was five times slower and almost three times the size.

**Videos** use the same model. The helper sends up to 240 small frames per video, skips dark and repeated ones, and the best
frame counts. Long videos have to do a little better, because more frames mean more lucky hits.

**Other languages:** a second text model gives the same 512 numbers for the same meaning, so photos stay as they are.

**More like this** and **own categories** compare photos with photos, after taking away what all pictures share.

## Video analyzer

Qt's player skips pictures when it is late, so `film.py` calls the FFmpeg libraries that Qt brings along directly. It checks
their versions first, because the places inside FFmpeg's structures are only fixed within one major version. Fast mode jumps from
one place where decoding can begin to the next; the other modes read everything.

In each picture that is looked at, YuNet finds the faces and SFace describes them. CLIP looks at the whole picture, at each head
(at most once a second) and at each upper body. Looking at heads by themselves matters: on 203 heads from ordinary photos, 10 with sunglasses,
the average precision for "sunglasses" was 0.35 for whole pictures, 0.79 for heads, and 0.84 when a head must also fit
"sunglasses" better than "clear glasses" or "no glasses". That was a small test with photos, not with video.

Faces at the same place in neighbouring pictures become one appearance. Appearances are then grouped like faces in photos, with
one more rule: two that are visible at the same moment are never one person.

## The compiled helper

The compiled `trimleaf/looker.dex` is included. To rebuild it, run `python helper/build.py` with a JDK and the Android
SDK.
