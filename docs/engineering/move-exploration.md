# Ableton Move exploration

Notes from a first look at controlling an Ableton Move from this project, written on
2026-11-16. This is not a design. A Move adapter would need an RFC first (see
`docs/rfcs/README.md`). Everything below was checked against one Move running firmware 2.1.5
unless it says otherwise.

## Summary

The Move has no Remote Script and no Live Object Model, so the live bridge does not apply.
What works is file level control through Move Manager, the web tool that Ableton ships on the
device. A script can download a Set, change it and put it back as a new Set. A Set built this
way loaded and played on the Move.

## How the Move connects

- Over USB the Move does not mount as a drive. The Mac sees an "Ableton Move USB Ethernet"
  network adapter. The Move answers at `172.16.254.1` and the Mac gets `172.16.254.83`.
- On the same Wi-Fi network the Move answers at `move.local`. Everything below worked over
  Wi-Fi. USB is faster for large transfers, so the plan is Wi-Fi first and USB as the fallback.
- On USB, port 80 (Move Manager) was open. SSH (22) was closed.

## Move Manager

- The web app lives at `http://move.local/`. Every API call returns `401 Unset credentials`
  until the session is paired with the 6 digit code shown on the Move's screen.
- A tab in the user's signed in Chrome worked for read requests through the Claude in Chrome
  tools. No cookie or token was copied out of the browser.
- The app has a Development section that is not in the menu: `/development/logs`,
  `/development/ssh`, `/development/feature-flags` and others.

### File API

The web app uses `/api/v1/files/<path>`. The top level folders are `Sets`, `Recordings`,
`Samples`, `Track Presets`, `Audio Effects` and `MIDI Capture Logs`.

| Folder | Allowed methods (from an OPTIONS request) |
| --- | --- |
| `Sets`, `Recordings` | GET, PATCH (rename), DELETE |
| `Samples`, `Track Presets` | GET, POST (upload), PATCH, DELETE |

So nothing can be written into `Sets` through the file API. A new Set goes in through the file
input on the Sets page, which accepts `.ablbundle`. Uploading a bundle with Chrome's
`file_upload` tool created a new Set that the Move loaded. A single upload call must stay under
10 MB with that tool.

Downloading `Sets/<uuid>/<name>/Song.abl` returns a zip of the whole Set, not just the JSON.

### Logs

`GET /api/v1/syslog/current` returns the system log as text. The application lines start with
`Move:`. Useful lines: `About to load <path>`, `Saving <path>`, and a `component-usage-report`
that lists which pads and controls were used. A clean load shows no error after the load line.
The Move re-saves Sets it opens, so a Set's date can change without anyone writing to it.

## Set bundle format

A bundle is a zip holding `Song.abl`, `BundleInfo.json` and a `Samples/` folder.

- `Song.abl` is JSON with the schema `http://tech.ableton.com/schema/song/1.8.6/song.json`.
  Top level keys include `tempo`, `timeSignature`, `rootNote`, `scale`, `tracks`,
  `returnTracks`, `masterTrack`, `scenes` and `grooves`.
- A Set has 4 tracks and 8 scenes. Each track has 8 `clipSlots`. A slot holds `clip: null` or a
  clip with `region` (start, end, loop) and `notes`.
- A note looks like `{"noteNumber": 36, "startTime": 0.0, "duration": 0.25, "velocity": 100.0,
  "offVelocity": 0.0}`. Times are in beats.
- Each track holds one instrument rack that points at a preset such as
  `ableton:/packs/abl-core-library/Track%20Presets/Bass/Dark%20Bass.json`.
- `BundleInfo.json` maps each sample in `Samples/` to its core library URI.
- On the device the Set lives at `/data/UserData/UserLibrary/Sets/<uuid>/<Set name>/Song.abl`
  (seen in the log).
- The Heavy Mellow Kit maps pad notes 36 to 51 to kick, rim, snare, snap, triangle, snare
  roll, closed hats (42, 44), tom (45), open hat (46), sweep, stone, splash (49), cowbell and
  scratch.
- Presets seen in the user's own Sets that play chords properly: `Ac Piano Upright`,
  `E-Piano Moody`, `Spheric Keys`, `Synth Piano`. `E-Piano Blue Cmin9` is a chord sample and
  does not suit a chord progression.

## SSH

Move Manager has an official page at `/development/ssh` that adds a public key for the root
user. It carries this warning: do this at your own risk, you are responsible for the data on the
device and its security. It posts to `/api/v1/ssh`. The log line `require-ssh-key: No
authorized SSH key found; sshd disabled` shows SSH stays off until a key is added.

SSH was not enabled. Nothing here needed it. It would only matter for editing a Set in place,
which the file API does not allow, or for restarting the Move app. No warranty or terms text
about SSH was found, so that question is still open. Ableton Support is the place to ask.

## Other projects

- extending-move (github.com/charlesvestal/extending-move, MIT): a Python and JS web app that
  needs SSH. It does Set restore, a Set inspector and sample tools. The best code to read.
- Schwung (github.com/charlesvestal/schwung), built on move-anything
  (github.com/bobbydigitales/move-anything): runs custom instruments and effects on the device.
  Invasive, so not a good first step.
- RNBO Move Takeover from Cycling '74 has its own web interface on port 3000.

## The Love Story generator

`scripts/move_love_story.py` builds an eight section arrangement from a copy of Set 60: drums,
bass and keys in D major at 119 BPM, with the last chorus a whole step up. It is an
approximation written from the common I V vi IV chord loop, not a transcription, and it has no
melody. The keys track uses the `Ac Piano Upright` device copied from Set 33.

To run it, download Sets 60 and 33 from Move Manager, unzip them into `set60/` and `set33/`
under one folder, then run it with that folder and an output path. Upload the result with the
Upload button on the Sets page.

The output bundle is not committed. It contains Ableton core library samples, and
`testing/move/*.ablbundle` is ignored for that reason, the same way the Ableton manual is.

## Validation log

| Date | What | Result |
| --- | --- | --- |
| 2026-11-16 | Uploaded the generated Love Story bundle to a Move on firmware 2.1.5 over Wi-Fi | Loaded with no error in the log. Played from the pads. The user reported it working. Sound quality not reviewed in detail. |

## Not done

- No adapter, policy entry or MCP tool for the Move.
- Upload was done by hand through the Chrome tools. The upload request that the Sets page
  sends itself was not captured.
- Behavior of Move on bad or oversized bundles was not tested.
