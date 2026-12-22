# User guide

- [First start](#first-start)
- [Connecting](#connecting)
- [Overview](#overview)
- [Apps](#apps)
- [Battery](#battery)
- [Photos and videos](#photos-and-videos)
- [People](#people)
- [Search photos](#search-photos)
- [Documents and clean up](#documents-and-clean-up)
- [Undo, results and recipes](#undo-results-and-recipes)
- [Phone tools](#phone-tools)
- [Limits worth knowing](#limits-worth-knowing)
- [Problems](#problems)
- [Check your download](#check-your-download)

## First start

Trimleaf shows a short disclaimer once. If `adb`, Google's tool for talking to phones, is not on your computer, it
offers to download it from Google.

## Connecting

**USB.** Turn on USB debugging as described in the [README](../README.md#connect-your-phone), plug in, and tap
**Allow** on the phone.

**Wi-Fi.** Click **Connect over Wi-Fi…**. With the phone on USB, one click switches it over until it restarts. Without
a cable, turn on **Wireless debugging** (Android 11 or newer) and pair with the 6-digit code. The pairing address and
the connection address use different ports.

Use Wi-Fi debugging only on networks you trust, and turn off USB debugging when you are done.

## Overview

- **Live** reads the phone every 3 seconds while the page is open. The readings include the small load of measuring, and
  over Wi-Fi also Trimleaf's own traffic. **Pause** stops it.
- **Battery power** is what the battery gives, or takes while charging. The hours left assume you carry on like that.
- **Last 24 hours** shows screen time, unlocks, alerts and your most used apps. Hover a bar for that hour.
- **Sensors** lists what the phone has and which apps were using it at the last scan. **Show all** opens
  live readings, five times a second, for the standard sensors. They stop when you close that window.
- **Battery capacity** is the figure the phone reports. Many phones simply report the original value, so it does not
  prove how worn the battery is.

Anything a phone does not report is left out or shown as "–".

## Apps

Click a filter such as *Unused 90+ days*, tick apps, and choose an action. **Filters** adds days unused, battery, size
and a specific access. **More** holds the rest: uninstall but keep data, clear data, disable, silence, save APKs.

**System apps:** click **Get removal ratings** once to download community ratings (safe, some risk, high risk, keep). Removed
system apps can be put back under **Undo and results > Removed system apps**.

## Battery

Pick an app to see why it drains: it keeps the phone awake, sets off alarms, uses data or GPS in the background, or you
simply use it a lot. Strong limits are never recommended for apps that send you alerts, because messages could arrive
late. **Phone settings** at the top suggests changes to the phone itself.

## Photos and videos

Hover a photo and click the circle to tick it; click the photo to view it. Videos play straight from the phone.

**Analyze photos** looks at the folder and dates you have chosen. About 50,000 photos took 10 to 20 minutes on the phone
it was measured with. You can stop and continue any time.

Deleted photos do **not** go to the phone's trash. When unsure, tick *Copy each one to this computer first*. If an app
syncs your photos, its online copy may be deleted too.

## People

Under **Photos and videos**, choose **People** and click **Find faces**. The first time, it downloads two free models
(39 MB). Then it works in two steps: look at photos not analyzed yet, and search them for faces. The second step handled
about 70 photos a second on the phone it was measured with. It covers the folder and dates you have chosen, skips
screenshots and videos, and can be stopped and continued.

- **Click a face** to see all photos of that person. Folder, date, copy and delete work as usual.
- **In the viewer,** faces are marked. Click one to jump to that person.
- **Name…** labels a person. Giving two groups the same name joins them, and so does **Same person as…**.
- **Ticked are not this person** takes wrong photos out. They stay out.
- People in only one or two photos are behind the **Show more** link.
- **Delete face data…** removes every face, name and group from this computer.

**How good is it?** On 600 faces of public figures, in made-up photos where most faces were small, it found 97%, mixed
no two people, and kept 98% of each person's photos together. Expect less with children, relatives who look alike,
people photographed years apart, and turned or covered faces. Recognition can also be less accurate for some groups of
people than others. It prefers splitting one person into two groups over mixing two people. Check before deleting.

## Search photos

Type into the search box on **Photos and videos**, such as *car*, *phone on a table*, *birthday cake* or *people at the
beach*, and press Enter. **Things** shows common subjects as tiles.

The first time, click **Learn my photos**. It downloads a free model (156 MB) and looks at each photo once, in the
folder and dates you have chosen. A quick pass handled about 180 photos a second on the computer it was measured on, and
searching works from then on. A closer look at about 50 a second follows, which finds small things. You can stop and
continue.

- Short, plain English works best. Folder and date filters apply to searches too.
- **Best matches** usually fit. **Could also fit** is a mixed bag.
- **How good is it?** With 1,000 labelled public photos and 80 kinds of things, 7 of the first 10 results were right on
  average. Large and clear subjects do much better than small things in the background. Check before deleting.
- Videos are not searched.

## Documents and clean up

**Documents** previews PDFs and text. *Identical copies* compares contents. *Several versions* only compares names, so
open the files before deleting.

**Clean up** finds large files, duplicate media, and folders left behind by removed apps, and clears all app caches.

## Undo, results and recipes

**Undo and results** reverses most changes. It cannot bring back deleted data, and your own apps return only if you
ticked the APK backup. After about 6 hours on battery before and after a change, it also shows whether the change helped.

**Phone tools > Recipe** saves what you removed and limited, to repeat on other phones. You see each step first.

## Phone tools

- **Settings** show the current value and can be reversed under **Undo and results**.
- **Switches** turn radios and modes on and off. Wi-Fi and airplane mode need a cable, because they would cut the
  connection.
- **Private DNS:** if websites stop loading after a change, set it back to *Automatic* or *Off*.
- **Use the phone from here** presses keys, types plain English text and opens links.
- **Phone report** contains no serial number or app list. **System log** and **Bug report** can contain private details:
  look before you share them.
- **Turn off USB debugging** is a good last step when you are done.

## Limits worth knowing

- **Unused days:** Android keeps limited history. "No record in 80+ days" means at least that long. Widgets and
  background helpers can be in use without ever being opened.
- **Battery figures** are Android's own estimates, and can span several charges.
- **"No recorded use"** of a permission is strong evidence, not proof.
- **App names** are worked out from the package id, because adb cannot read the real ones.
- **Device admin** access can only be turned off in the phone's own settings.
- **Phone makers** such as Vivo, Oppo, Xiaomi and Samsung have their own battery managers, which can override changes.

## Problems

| Problem | Try |
|---|---|
| The phone does not appear | Another cable (many only charge), USB mode *File transfer*, then unplug and plug in again |
| "Accept the prompt on the phone" | Unlock the phone. If no prompt comes, tap *Revoke USB debugging authorisations* in Developer options and reconnect |
| Actions are blocked on Xiaomi, Oppo or Vivo | Also turn on *USB debugging (Security settings)* in Developer options |
| Wi-Fi stops working | The phone restarted or changed network. Connect again |
| An app will not uninstall | It may be a device admin. Turn that off under Settings > Security first |

Still stuck? [Open an issue](https://github.com/hhalai007/trimleaf/issues/new/choose).

## Check your download

Each release has a `SHA256SUMS.txt`. In PowerShell:

```powershell
Get-FileHash Trimleaf.exe
```

With the [GitHub CLI](https://cli.github.com) you can also prove that GitHub built the file from this source:

```powershell
gh attestation verify Trimleaf.exe --repo hhalai007/trimleaf
```
