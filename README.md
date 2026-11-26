# CUORE · web app

CUORE measures **heart rate, breathing and blinks from an ordinary webcam**, learns your personal baseline, and shows how you compare with it. It runs entirely on your own computer: the camera, the analysis and every reading stay there.

**Website:** [heartware.health](https://heartware.health/) · **Setup guide:** [heartware.health/run.html](https://heartware.health/run.html)

> [!WARNING]
> CUORE is a hackathon prototype, not a medical device. Don't use its readings to diagnose, treat or make health decisions.

This is the **`web-ui` branch**: a browser app served by a small local Python server, plus the product website. The original desktop app (an OpenCV window, `app.py`) still runs here too; see [Desktop window and tools](#desktop-window-and-tools). This branch and `main` have separate histories.

## Quick start (macOS, Linux, Windows)

You need Python 3.12, a webcam and about 2 GB of disk space. On a Mac without Python 3.12: `brew install python@3.12`.

```bash
git clone -b web-ui https://github.com/LeoSLayer1-Arif/cuore.git
cd cuore
python3.12 -m venv venv
venv/bin/pip install -r requirements.txt
venv/bin/python server.py
```

On Windows (PowerShell):

```powershell
git clone -b web-ui https://github.com/LeoSLayer1-Arif/cuore.git
cd cuore
py -3.12 -m venv venv
venv\Scripts\pip install -r requirements.txt
venv\Scripts\python server.py
```

The other commands in this README use the macOS/Linux form `venv/bin/python`; on Windows write `venv\Scripts\python`.

Open **http://127.0.0.1:5001/app**, create an account, allow the camera, pick a session length and sit facing a light. The first start takes about 30 seconds while the heart-rate model loads. Everything it needs is included, so nothing is downloaded while it runs.

MediaPipe needs `opencv-contrib-python` and open-rppg needs `opencv-python`. Both install into the same `cv2` folder, so `requirements.txt` pins them to the same version. If you install OpenCV yourself, keep the two versions equal.

Port 5000 is used by AirPlay on macOS, so CUORE uses 5001. Another port: `--port 5002`.

### From a phone or another computer (opt-in)

```bash
venv/bin/python server.py --lan
```

This prints an `https://…` address and an 8-character pairing code. Open the address on a phone on the **same network** (a phone hotspot works when public Wi-Fi blocks devices from seeing each other), accept the certificate warning (the certificate was made on your computer for that address), and enter the code. A phone uses its front camera, another laptop its webcam; the video goes to your computer over your Wi-Fi and nowhere else. The server runs one session at a time, so measure from one device at a time.

### Desktop window and tools

```bash
venv/bin/python find_cameras.py                         # shows each camera's picture and its number
venv/bin/python server.py --source webcam --camera 1    # Python opens that camera instead of the browser
venv/bin/python app.py --camera 1                       # the original OpenCV desktop window
venv/bin/python app.py --record session.csv             # also saves per-frame signals; press m to mark a moment
venv/bin/python replay.py session.csv                   # re-runs vitals.py on a recording
```

`replay.py` re-runs this project's own skin-colour heart rate (`--hr colour`) and the breathing estimator on a recording, so you can change filters or thresholds and re-check them without recording again. It doesn't re-run the open-rppg model. Pressing `m` while recording saves a mark in the CSV without any sign on screen.

## What it measures

| Measurement | How | When it's ready | When it's trusted |
|---|---|---|---|
| **Heart rate** | rPPG: a neural model ([open-rppg](https://github.com/KegangWangCCNU/open-rppg), `FacePhys.rlap`) recovers the pulse wave from skin-colour changes | ≈ 10 s | Heart signal quality (SQI) **above 0.22**, and within 15 bpm of the recent readings (a sudden jump is provisional) |
| **Breathing** | Dense optical flow (Farnebäck) on the chest and shoulders, 5.1–36 breaths/min; head motion only as a fallback | 20 s | From chest motion, breathing peak ≥ +2 dB above noise. Head-motion readings are provisional |
| **Blinks** | Eye aspect ratio from 478 MediaPipe face landmarks | 5 s (provisional) | 30 s counted, face in view for 90 % of it, 15+ frames/s |
| **Composure** | Comparison with your own baselines, never a stress diagnosis | ≈ 2 min | *Calm* needs two or more measurements compared with a ready baseline; a large blink drop alone is enough for *elevated* |

Every value is shown as **reliable**, **provisional** (dimmed, marked ≈, never averaged) or **unavailable** (blank, with the reason).

- **Session average BPM** uses only reliable heart-rate readings captured **after the first 10 seconds** of the session. Those first 10 s are calibration; live BPM is shown throughout.
- **Breathing** comes from chest motion whenever the chest signal passes its check. Head motion is used only when it doesn't, usually because the shoulders are out of view; those readings are provisional. Each reading covers the last 30 s, and the reading clears 1–2 s after your face leaves the frame.
- **Personal baselines:** each measurement learns its own from its reliable readings, once 60 s have passed since its first valid reading and at least 30 s of valid readings were collected.
- **Composure** compares only reliable readings with the ready baselines. It is *elevated* when blinks fall below 60 % of baseline (and at least 3/min lower), which is enough on its own, or when two of these happen together: heart rate +15 %, breathing +25 %, fewer blinks. It is *calm* only when at least two measurements could be compared; otherwise it shows *insufficient data*.
- **Blink rate** is blinks per minute over up to the last 60 s. A rate from a short count is a rougher estimate: a couple of blinks more or less moves it noticeably. The blink baseline still uses full 60 s counts only.
- **45-second quick read** (experimental): heart rate, breathing and blinks; it is too short for baselines or composure, and says so.

## The app

- **Live:** session average and live heart rate, signal quality, composure with its basis, the breathing wave, and a 1-minute guided breathing exercise.
- **Summary:** a session report with six headline metrics, trend charts (provisional seconds dotted, gaps left as gaps), heart-signal quality, data availability, plain-language findings and moments.
- **Download Report:** PDF, CSV (one row per second) or PNG, generated in the browser.
- **My reports:** each account's finished sessions, saved automatically and reopened with the same summary, charts and downloads.
- **Phones:** front camera, portrait layout, bottom tab bar, pause and resume when the app goes to the background. Can be added to the home screen.
- **Diagnostics:** add `?diag` to the address for a measurement panel with CSV export (numbers only, never images).

## Accounts and saved reports

Sign up with a username and password, and every session you end is saved to your account. Storage is one SQLite file on the computer running CUORE, `~/.cuore/cuore.db` (change it with `--db FILE`). There is nothing extra to install.

| Table | Holds |
|---|---|
| `users` | Username and a salted password hash (never the password) |
| `logins` | A hash of each signed-in browser's cookie token; expires after 30 days |
| `reports` | One finished session: owner, times, headline averages, summary findings, per-second readings, moments and baselines |

- A session is saved when it ends. Closing or reloading the page before then loses it.
- **Delete** in My reports erases a report's readings and summary for good. The list keeps a line with the session's date and when it was deleted, so a history can't be thinned out without a trace.
- There is no password reset and no button to delete an account yet.
- Each account sees only its own reports in the app. The database file isn't encrypted, so anyone who can read your files on that computer can read it.
- Back up your reports by copying the file while the server is stopped.

## Troubleshooting

- **Low frames per second:** open `/app?diag` to see the measured rate. Better, even light helps most. `?inflight=1` switches back to the older one-frame-at-a-time upload for comparison.
- **Breathing stays provisional:** your shoulders are probably out of view, so breathing comes from head motion. Sit back until your chest and shoulders are in the picture.
- **Slow breathing in a quick read:** 45 seconds holds too few slow breaths (below about 8/min) for a steady reading; use a full session.
- **Heart rate marked "sudden jump":** a reading more than 15 bpm away from your recent ones is held as provisional until it repeats. Keep still and keep the light steady.
- **First start is slow:** the heart-rate model takes about 30 seconds to load.
- **Port already in use:** start with `--port 5002` (or any free port).

## Privacy and security

- The server listens on **127.0.0.1** only. With `--lan` it listens on your home-network address over https, and every device must enter the pairing code (rate-limited; the session cookie is HttpOnly, Secure, SameSite=Strict).
- Video frames are processed in memory and never written to disk.
- Accounts and reports stay in the local database. No cloud, no analytics. A strict Content-Security-Policy blocks loading anything from elsewhere.
- Every request is checked for the right host (DNS-rebinding protection), and state-changing requests need the same origin plus a custom header (CSRF protection).

## Tests

```bash
venv/bin/python -m pytest
```

`test_accounts.py` covers sign-up, sign-in, that accounts can't read each other's reports, and deleting a report (owner only, the dated line is kept, older databases are upgraded). `test_server.py` covers baselines, composure, the 0.22 signal-quality boundary, the 10 s calibration rule, the heart-rate jump check and phone-mode security. `test_vitals.py` checks the signal processing with synthetic signals.

## Project structure

| Path | Purpose |
|---|---|
| `server.py` | Flask server: runs the measurement loop, baselines, composure, phone mode |
| `database.py` | The SQLite database: tables and every query |
| `accounts.py` | Web routes for sign-up, sign-in and saved reports |
| `web/account.js` | Sign-in screen, automatic saving and "My reports" |
| `app.py`, `vitals.py` | The desktop window (`app.py`) and the measurement code the server shares with it (rPPG wrapper, breathing, blinks) |
| `find_cameras.py` | Shows a picture from each connected camera so you can pick the `--camera` number |
| `replay.py` | Re-runs `vitals.py` on a recording made with `app.py --record` |
| `face_landmarker.task` | MediaPipe Face Landmarker model (float16 v1, Apache-2.0) |
| `web/index.html`, `app.js`, `app.css` | The measurement app (`/app`) |
| `web/report.js` | PDF, PNG and CSV report export |
| `web/home.html`, `home.css`, `home.js` | Product homepage (`/`) |
| `web/run.html` | Setup guide page |
| `docs/` | The published website (GitHub Pages, heartware.health). Generated: don't edit by hand |
| `tools/build_site.py` | Builds `docs/` from `web/` |
| `test_server.py`, `test_vitals.py`, `test_accounts.py` | Tests |
| `requirements.txt` | Pinned direct dependencies; `requirements.lock` pins everything |
| `LICENSE` | MIT License for this project's code |

### Updating the website

Edit `web/home.html` or `web/run.html` (or their CSS/JS), then:

```bash
python3 tools/build_site.py
```

Commit and push `docs/`; GitHub Pages republishes heartware.health within a minute or two.

## Limitations

- Not clinically validated. Check against a fingertip pulse oximeter if accuracy matters.
- Dim or flickering light, a bright window behind you, movement and talking all reduce accuracy.
- rPPG can be less accurate on darker skin tones, where the colour signal is weaker; CUORE hasn't been tested across skin tones.
- Breathing below about 5 breaths/min isn't measured. With the shoulders out of view, breathing comes from head motion, which is much less accurate; it's shown as provisional.
- One face at a time, one session at a time per server.

## Credits and licences

The code in this repository is released under the MIT License (see `LICENSE`). The pretrained models and the MediaPipe model keep their own licences, listed below.

- [open-rppg](https://github.com/KegangWangCCNU/open-rppg) (MIT). Its pretrained models are the property of their authors and follow the terms of their original publications.
- [MediaPipe Face Landmarker](https://ai.google.dev/edge/mediapipe/solutions/vision/face_landmarker) (Apache-2.0).
- W. Verkruysse, L. O. Svaasand, J. S. Nelson, "Remote plethysmographic imaging using ambient light," *Optics Express*, 2008.
- G. Farnebäck, "Two-frame motion estimation based on polynomial expansion," SCIA, 2003.
- T. Soukupová, J. Čech, "Real-Time Eye Blink Detection using Facial Landmarks," CVWW, 2016.
