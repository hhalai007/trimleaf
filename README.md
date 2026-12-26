<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="branding/banner-dark.png">
    <img src="branding/banner-light.png" alt="Trimleaf: tidy up your Android phone from your PC" width="620">
  </picture>
</p>

<p align="center">
  <a href="https://github.com/hhalai007/trimleaf/releases/latest"><img alt="Latest release" src="https://img.shields.io/github/v/release/hhalai007/trimleaf?color=0b7a5e"></a>
  <a href="https://github.com/hhalai007/trimleaf/actions/workflows/tests.yml"><img alt="Tests" src="https://github.com/hhalai007/trimleaf/actions/workflows/tests.yml/badge.svg"></a>
  <a href="LICENSE"><img alt="Licence: GPL-3.0" src="https://img.shields.io/badge/licence-GPL--3.0-0b7a5e"></a>
</p>

Trimleaf connects to your Android phone over USB or Wi-Fi and helps you do in minutes what takes hours by hand: find
apps you no longer use, see **why** something drains the battery, take back permissions, and clear out photos and
documents. No root, nothing to install on the phone, no account, no tracking.

> [!WARNING]
> **Trimleaf can permanently delete apps and files from your phone.** Back up first, and check what you tick. Its
> suggestions are estimates and it comes with **no warranty**: you use it at your own risk. Read the
> [disclaimer](DISCLAIMER.md).

![Overview](docs/images/overview-light.png)

## Download

**[Download Trimleaf.exe for Windows](https://github.com/hhalai007/trimleaf/releases/latest/download/Trimleaf.exe)**
(Windows 10 or 11, 64-bit). It is one file; there is nothing to install. Just open it.

Windows may say *"Windows protected your PC"*, because the file is not signed with a paid certificate. If you
downloaded it from this page, choose **More info > Run anyway**. Every release is built from this source by GitHub
Actions, and you can [check that yourself](docs/USER_GUIDE.md#check-your-download).

On macOS or Linux, or to use the source, see [Run from source](#run-from-source). Those systems are less tested.

## Connect your phone

1. On the phone, open **Settings > About phone** and tap **Build number** seven times.
2. In **Developer options**, turn on **USB debugging**.
3. Plug the phone in, unlock it and tap **Allow**.

Wi-Fi works too. The [user guide](docs/USER_GUIDE.md) has the details, and help for phones that will not connect.

## What it does

| | |
|---|---|
| **Overview** | Live processor, memory, temperature, power and network; the last 24 hours of use; storage, sensors and hardware. |
| **Apps** | Find unused, noisy, sideloaded or oversized apps and those with critical access. Uninstall, disable, limit or silence many at once. |
| **Battery** | Ranks what drains the phone, explains the cause in plain words, and offers fixes that match it. |
| **Permissions** | Shows when each app last really used its access, and takes back what it does not use. |
| **What changed** | Compares scans: new apps, newly gained access, sudden growth. |
| **Photos and videos** | Browse and play without copying. Finds similar, blurry and dark photos, documents, receipts and memes. |
| **People** | Finds faces and sorts photos by person. Click a face to see all their photos. Runs on your computer. |
| **More searches** | Inside videos, in Urdu, Hindi, Arabic and about 50 more languages, by the text in photos and screenshots, by "more like this", and in your own categories. Optional, on your computer. |
| **Video analyzer** | A timeline of who is in a video and when, and a search for moments such as "sunglasses", "red jacket" or "riding a bike". For videos on the phone or on your computer. |
| **Photo search** | Type what you want to find, such as "car" or "phone on a table", or browse common things. Runs on your computer. |
| **Documents** | Preview PDFs and text; find identical copies, several versions, large and old files. |
| **Undo and results** | Reverses most changes and shows whether each one really saved battery. |
| **Phone tools** | Change settings with undo, flip switches, press keys, type, send files, record the screen, save reports, restart. |
| **Recipes** | Save your clean-up and repeat it on another phone. |

| Why it drains | Pick, then act |
|---|---|
| ![Battery page](docs/images/battery-dark.png) | ![Apps page](docs/images/apps-light.png) |

<sub>Pictures show invented apps and numbers.</sub>

## Safety and privacy

- Removing, resetting, disabling or limiting anything lists every item and asks first. Core Android parts, your
  keyboard and your home screen are protected.
- Scans, photo previews, faces and history stay on your computer. Nothing is uploaded and there is no telemetry.
- Trimleaf goes online only when you click: to fetch `adb` from Google, or removal ratings and
  models from GitHub (models from their makers if GitHub fails).

More in [Privacy](docs/PRIVACY.md) and [How it works](docs/HOW_IT_WORKS.md).

## Run from source

Needs Python 3.12 or newer, and [adb](https://developer.android.com/tools/releases/platform-tools) (Trimleaf offers to
download it).

```
git clone https://github.com/hhalai007/trimleaf
cd trimleaf
pip install -e .
python -m trimleaf
```

## Help out

Bug reports are very welcome, above all from phone models it has not met. See [Contributing](CONTRIBUTING.md). For
security problems, see [Security](SECURITY.md).

## Support this project

Trimleaf is free, and every feature stays free. If it saved you time, you can support the work on
[Patreon](https://www.patreon.com/halai007). It pays for fixing bugs, testing on more phones and building new features.
A star or a good bug report helps too.

## Licence and thanks

[GPL-3.0-or-later](LICENSE). System app ratings come from
[Universal Android Debloater Next Generation](https://github.com/Universal-Debloater-Alliance/universal-android-debloater-next-generation);
they are downloaded on request, not included. Other parts are listed in [Third-party software](THIRD_PARTY.md).
