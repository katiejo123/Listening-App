# Kitchen assistant (Windows laptop + Android phone)

**Install on Windows:** download **KitchenSetup.exe** from
https://github.com/katiejo123/Listening-App/releases/tag/laptop and double-click it. It brings its own Python, so
whatever Python you already have (or don't) doesn't matter. Windows may say it "protected your PC" because the
installer isn't signed: click **More info**, then **Run anyway**. Afterwards, open **Kitchen** from the desktop
icon and check its **Health** page.

Listens in the kitchen, keeps only text on the laptop, and sends you at most 3 useful suggestions a day:
grocery items you ran out of, gift ideas, events and tickets, reminders and appointments, and fixes for
things you keep forgetting. It starts out relying on Claude and gradually does more on the laptop by itself.

## How it works

1. **Capture (always on, local).** The mic is held in memory, split into speech, transcribed by a local Whisper
   model, and thrown away. Only text is stored (SQLite on the laptop). Nothing is recorded outside
   `active_hours` (06:00-22:00 by default) or while paused.
2. **Local filter.** Conversation bursts are matched against keywords ("we're out of", "tickets", "dentist"...).
   Only matching bursts, plus a 5% random sample to catch misses, go further.
3. **Brain.** Claude (or the local Ollama model, see below) reads just those bursts plus `household.md` and
   your recent history, and returns suggestions. It also labels each burst relevant or not.
4. **Phone.** Up to 3 notifications a day (max 2 per run, 08:00-21:00) arrive via the free **ntfy** Android app
   with **Add it / Skip / Misheard** buttons. "Add it" writes to the lists in
   `%LOCALAPPDATA%\KitchenAssistant\lists\` (grocery.md, gifts.md, events.md, reminders.md, habits.md) and,
   for reminders with a time, buzzes your phone at that time. Reminders you accepted do not count toward the cap.
5. **Forgetting detector.** If the same item comes up on 3+ different days in two weeks, the next run asks for
   a habit fix (standing list, spot by the door, recurring reminder, subscription).

## Who is talking, and what about guests

**Voices.** Enroll each household member once (about a minute of them talking, ideally in the kitchen with the
usual noise): `.\.venv\Scripts\python.exe -m kitchen enroll Sam`, then the same for each other person. You can
add people any time, `enroll NAME` again improves someone's profile (`--replace` starts over), `voices` shows how
well the voices separate and suggests thresholds, and `forget NAME` deletes a voiceprint. The listener picks up
changes within a minute. Matching uses a small local model (26 MB, CPU only). Voiceprints never leave the laptop.

Every line is then tagged with a name, "guest" (clearly nobody enrolled), or left unlabeled when unsure or too short
(under about 1.5 seconds). The model sees `Sam: I really want that jacket | Alex: we're out of oat milk`.

**Guests, visitors, TV.** Three layers, because no single one is reliable:

1. *Voice.* A guest voice is never stored. If guest voices keep coming (3 clips within 5 minutes), the listener goes
   completely quiet, deletes the last 5 minutes of text, and stays quiet until 20 minutes after the last guest
   voice. Household talk during a visit is also not stored (`guests = "silent"`). Alternatives in config.toml:
   `"drop_guest_only"` (still keep household voices) or `"label"` (store everything, tagged).
2. *Words.* Phrases like "nice to meet you", "thanks for having us" or "make yourself at home" mark a visit. Anything
   within 20 minutes of one is deleted at the next analysis run, even if voices were not enrolled. This also
   covers voices that were too short to match.
3. *The model.* Claude and the local model are told who lives here, that "guest" lines and anything about a visitor,
   a kids' friend, a delivery or repair person, a phone call or the TV never produce suggestions.

Trade-offs to expect: without TV awareness (next section), a TV with talking looks like "guest voices", so the
kitchen goes quiet during TV. Adding a TV source fixes that. If it still goes quiet too often, set
`guests = "drop_guest_only"`. Voice matching is not perfect, so a household voice is sometimes labeled "guest"
(for example with a cold, or far from the mic).

**Surprises.** Each enrolled person gets their own private ntfy topic (subscribe their phone to it; the shared topic
is then unused). When someone says they want something, the gift idea is sent to everyone except them. If per-person
topics are not set up, such notifications are held instead of sent. The gift list file on the laptop is not hidden,
so keep that in mind if you share the computer.

## TV awareness

A TV talking in the background looks like "guest voices". Tell the laptop when the TV is on and it stops
mistaking it for people. You can add several sources; the TV counts as on if any of them says so
(`combine = "all"` to require every one). Add them with commands (no file editing):

| Source | Command | Notes |
|---|---|---|
| Smart plug with power metering | `kitchen tv add shelly 192.168.1.60 --threshold 25` | Works with any TV. Also `tasmota`. Standby is about 1-2 W, on is 50-150 W. |
| Roku / Roku TV | `kitchen tv add roku 192.168.1.50` | No setup on the TV. |
| Samsung (Tizen) | `kitchen tv add samsung 192.168.1.70` | Best effort; confirm with `tv test`. |
| Home Assistant (LG, Android TV, Apple TV, Kasa/Tapo plugs, almost anything) | `kitchen tv add homeassistant http://homeassistant.local:8123 --entity media_player.living_room_tv` | Asks once for a long-lived access token and stores it in Credential Manager. Also reports mute. |
| Android TV / Fire TV | `kitchen tv add command --cmd "adb -s 192.168.1.50:5555 shell dumpsys power" --on-regex "mWakefulness=Awake"` | Needs adb installed and ADB debugging enabled on the TV. |
| Any JSON endpoint | `kitchen tv add http http://host/status --path data.power --above 30` | |
| Any program | `kitchen tv add command --cmd "..." [--on-regex "..."]` | On = regex matches, or exit code 0. |
| A port that is only open while on | `kitchen tv add tcp 192.168.1.50 --port 8001` | For TVs that close ports in standby. |

(`kitchen` = `.\.venv\Scripts\python.exe -m kitchen`.) Then `kitchen tv test` shows what each source reports; check it
with the TV on and with the TV off. `tv list` and `tv remove NAME` manage them. The listener notices changes within
about a minute, no restart needed.

What it does with that, set by `[tv] mode` in config.toml:
- `drop_unknown` (default): while the TV is audible, only enrolled household voices are stored. Every other voice is
  treated as the TV, never stored, and does not count toward starting a guest session. Stored lines are marked
  "[TV was on]" for the model. If nobody is enrolled yet, nothing is stored while the TV is on.
- `flag_only`: store everything, mark it "[TV was on]".
- `ignore`: off. A muted TV counts as off when a source reports mute. If no source can be read for 2 minutes the
  TV is assumed off.

Limits: "TV on" does not prove who is talking. A visitor who speaks while the TV is on looks like TV audio. They are
not stored (good), but the voice layer will not notice them; the visit-phrase layer and the model still apply.
Very short household replies during TV (under about 1.5 s) are dropped too.

## Becoming autonomous (so you do not have to rely on Claude)

Every Claude label and every button you tap becomes a training example (stored as numbers, not words).
Every Sunday night the laptop retrains a small relevance filter and only switches it on if it is good enough
(cross-validated AUC >= 0.85 while keeping 95% of relevant chunks).

In the default `backend = "auto"` mode:

- Claude does all the thinking until the local filter exists, there are 300+ labeled examples and you accept
  at least half of suggestions (judged over the last 40).
- Then a local model through **Ollama** takes over the daily work. Claude still handles about 20% of runs
  as a spot-check and keeps producing labeled data.
- If the local model's acceptance rate drops below 40% (last 20), or Ollama is not running, it falls back to
  Claude on its own.

To use the local brain: install Ollama for Windows, run `ollama pull qwen2.5:7b` (pick any model that fits your
RAM and set `ollama_model` in `config.toml`). To go fully Claude-free later, set `backend = "ollama"`; you lose
the spot-checks and the fallback, so watch the accept rate for a few weeks first.

## Setup (about 15 minutes)

1. Create an API key at console.anthropic.com, add a few dollars of credit, and set a monthly spend limit
   (expect cents per day). This replaces Claude Code login, so nothing ever expires.
2. Run **KitchenSetup.exe** (link at the top). A setup window opens and, on its own:
   gets a private copy of Python 3.12 (kept inside Kitchen's folder; your own Python is never used or changed),
   installs Kitchen's parts from a pinned list (`requirements-windows.lock`), asks for your API key once
   (press Enter to skip and add it later on the Health page), downloads the speech models, creates the
   background tasks, stops the laptop sleeping while plugged in, and runs a health check.
   No admin rights are needed. If you unzipped the project instead, double-click `Kitchen.bat`, which does the same.
3. Windows Settings > Privacy > Microphone: let desktop apps use the microphone. Fill in `household.md`.
4. Open **Kitchen** from the desktop icon. The **Health** page shows anything left, such as pairing your phone.
5. Enroll each person (see "Who is talking" above).
6. Test without talking: `.\.venv\Scripts\python.exe -m kitchen say "we're out of oat milk"` then
   `... -m kitchen analyze`. (`analyze --dry-run` shows exactly what would be sent, and sends nothing.)

Scheduled tasks created: Kitchen Capture (at sign-in), Kitchen Dashboard (at sign-in), Kitchen Analyze (9:00, 13:00,
18:00), Kitchen Remind (every 15 min), Kitchen Watchdog (every 5 min), Kitchen Fridge (every 6 h), Kitchen Train
(Sundays 03:00). Logs: `%LOCALAPPDATA%\KitchenAssistant\kitchen.log`.

To update, run the newest KitchenSetup.exe over the top. Your lists, recipes, voices and what it learned live in
`%LOCALAPPDATA%\KitchenAssistant` and are kept, as are `household.md` and `config.local.toml`. Uninstalling (Windows
Settings > Apps) removes the program and its tasks but leaves that data folder.

## Health check and watchdog

- **Health page** (dashboard) and `kitchen doctor` check every part: Kitchen's Python and installed parts, the data
  folder and disk space, the speech models, the API key (the full check asks Anthropic whether it works), the
  listener, the microphone (the full check listens for 2 seconds and keeps nothing), the last suggestion check,
  phone pairing, the dashboard, the background tasks, Ollama and TV sources. Each problem says what to do, and some
  have a button right there (Restart listening, Save key). `kitchen doctor --quick` skips the mic and key tests.
- **Watchdog** (every 5 minutes): if listening should be on but has stopped, it restarts it (at most 4 times an
  hour, so a missing mic isn't hammered). If it's still off after 10 minutes, every phone gets one "Kitchen stopped
  listening" message with the reason, a reminder at most every 6 hours, and "Kitchen is listening again" once it
  recovers. It also starts the dashboard again if it isn't answering. These messages don't count toward the 3 a day.
  Paused, away, and outside listening hours are left alone.
- If the listener crashes, the reason (for example a microphone problem) is saved and shown on the Health page.

## Daily use

- `scripts\pause_1h.bat` when guests are over; `scripts\resume.bat` to resume; `scripts\status.bat` to check.
- Edit `household.md` whenever your routines change.

## The dashboard

Double-click the **Kitchen** shortcut on the desktop (setup creates it), or run `python -m kitchen ui --open`.
It opens a private page on this laptop only: `http://localhost:8765`. The first visit uses a private link
(printed by `kitchen ui`, stored in `ui_token` in the data folder) that sets a browser cookie; after that the
bookmark works.

- **Today**: a live "Listening / Paused / Resting / Offline" state, a 24-hour strip of when it listened, when the
  TV was on, when guests were around, and every suggestion and voice command, plus what's waiting for you.
- **Suggestions, Lists**: answer suggestions (Add it, Skip, Misheard) and edit the grocery, gift, event, reminder and
  habit lists.
- **People**: record a voice for a minute from the browser, see how well voices separate, forget a voice.
- **Devices**: change the wake phrase, try a phrase without speaking, check the TV, add or remove TVs and devices.
- **Learning**: accept rate, 14-day chart, who is doing the thinking, progress toward the local filter.
- **Settings**: the knobs that matter, delete buttons for heard text, voices, learning and history.
- **Activity**: what the kitchen did, newest first.

The dashboard never shows what was said. It is bound to this computer (add `--lan` to allow your phone on the home
Wi-Fi; the private link is still required). Light and dark follow Windows; the Theme button overrides it.
`python -m kitchen ui --demo` previews it with sample data.

## Google Tasks and Calendar

Open the dashboard's **Google** page and follow the four setup steps once (a free Google Cloud project of your own;
choose **Publish app** so sign-ins don't expire every 7 days). Then each person clicks **Sign in with Google** on
this laptop. Refresh tokens are kept in Windows Credential Manager.

- **Lists**: on the Lists page, choose who gets a list. Google Tasks can't share one list between accounts, so each
  chosen person gets their own copy ("Kitchen: Grocery") in their own Google Tasks. The laptop keeps the copies in
  step every 15 minutes and whenever you change a list: ticking an item off anywhere ticks it everywhere.
- **Calendar**: an accepted suggestion that has a date goes on the calendar you pick (use a shared family calendar to
  share it), optionally inviting family members. Suggestions without a date get an **Add to calendar** button.
- If Google is unreachable, events wait and retry; accepting a suggestion is never blocked.
- Only list items and suggestion titles, notes and dates are sent to Google. Never anything that was said.

## Stores, aisles and recipes

- **Store and aisle**: every grocery (and gift) item can carry a store and an aisle or section, both optional and
  editable. Group the list by store, aisle or ticked-off, filter to one store, and hide what you've already got. The
  files stay plain text: `- [ ] Chips {Costco | 3}`. Names are matched loosely, so "costco wholesale" becomes
  "Costco", and the aisle for an item at a store is remembered for next time.
- **From listening**: if you say "we need more chips from Costco", the suggestion names the store. Chips at Costco
  and chips at Trader Joe's are separate items, so the right one is added, or ticked back on if you'd already got
  it. The store is only set when it was actually said. Claude is shown your current grocery list (item names,
  stores, ticked or not) so it can match what's already there.
- **Recipes**: save dishes on the Recipes page (or let Claude's suggestions save themselves when you accept them).
  Say "let's make baked potato soup" and the suggestion lists only what's missing; accepting adds those to the
  grocery list, with each ingredient's store. Pantry basics like salt are skipped unless you ask for them.

## Privacy and consent (please read)

- Tell everyone who lives in or visits the house. Some US states require every party's consent to record
  conversations; guests, babysitters, cleaners and kids' friends count. Put up a notice and use the pause button.
- Audio is never written to disk. Transcript text is deleted after 7 days, and immediately for visits (`retention_days`). Training data is
  numeric embeddings only. Turn on BitLocker for the laptop.
- What leaves the laptop: only the filtered snippets sent to Claude (when Claude is the brain), and the text of
  notifications via ntfy.sh. The ntfy topic names are random secrets; treat them like passwords. For tighter
  control, self-host ntfy and change `server` in config.local.toml.
- The 3-a-day cap and quiet hours are enforced in code, not by the model.
- Kitchen speech recognition makes mistakes, and TV or podcasts can leak in. That is why nothing is added
  without you tapping "Add it", and why "Misheard" exists.

## Known limits

- Reminders and appointments go to your phone and the lists; they are not yet written to Google Calendar.
- Whisper small.en on CPU can lag on older laptops; set `whisper_model = "base.en"` if the log warns about dropped segments.
- Voice matching drops in accuracy with noise, overlapping speech, and very short replies. Siblings, or a parent
  and child, can sound alike; kids' voices change, so re-enroll them now and then.
- Voiceprints are biometric data. Some states (for example Illinois, Texas, Washington) regulate collecting them;
  get each person's consent, and use `forget NAME` to delete one.

## Voice commands ("hey kitchen, turn on the TV")

**You choose the wake phrase: any word or phrase.** (`kitchen` = `.\\.venv\\Scripts\\python.exe -m kitchen`)

```
kitchen wake set "okay house"          # 1-4 words, at least 5 letters, nothing too common ("hi", "ok" are refused)
kitchen wake listen                    # say your phrase + a command; shows exactly how it was heard
kitchen wake alias "ok house"          # accept a common mishearing as well
kitchen wake test "okay house turn on the tv" --run     # try it without talking
kitchen wake show | kitchen wake off
```

Speech-to-text hears everyday phrases better than invented words, so use `wake listen` a few times to see what
your phrase turns into, then add the usual mishearings with `wake alias`. Matching is fuzzy (`match_threshold`),
and `bias_whisper = true` in `[commands]` nudges the speech model toward your phrase if it keeps missing it.
Changes apply within a minute, no restart.

**What you can say.** "<wake phrase>, turn on / turn off / switch on / put on ... the <device>", or "... <device> off".
Say the phrase and command together in one breath. The phrase can also come first and the command in the next
few seconds (8 s window). A confirmation arrives on your own phone ("Done: tv turned on.").

**Devices.** Your TV is controllable automatically if you added a controllable TV source (Roku, Home Assistant,
Tasmota or Shelly plug, or a `command`/`http` source with on and off actions); the best one is tried first, then
the next as a fallback. Add anything else:

```
kitchen device add "kitchen lights" homeassistant http://homeassistant.local:8123 --entity light.kitchen --aliases lights
kitchen device add lamp tasmota 192.168.1.80
kitchen device add fan shelly 192.168.1.81
kitchen device add projector command --cmd-on "my-script.bat on" --cmd-off "my-script.bat off"
kitchen device list | kitchen device remove lamp
```

Samsung and LG TVs cannot be switched directly from here; add them through Home Assistant. A smart plug can
switch a TV off, but "on" only works if the TV powers up by itself when power returns.

**Safety, built in rather than optional:**
- Only **enrolled voices** can command (`who = "enrolled"`). TV audio, guests and unrecognised voices are ignored,
  and never reach the command code. If speaker ID cannot verify a very short clip, the command is ignored.
- Anything that looks like a command is **never stored** and never analysed.
- **Allowlist only**: Home Assistant `media_player`, `light`, `switch`, `fan`, and turning on a `scene`.
  Anything with lock, garage, door, gate, alarm, siren, camera, security, oven, stove or furnace in its name or
  entity is refused when you add it and again when it runs. This cannot be switched off in config.
- Rate limit of 6 commands a minute, and the listener ignores commands entirely while paused or outside
  `active_hours`.
- During a guest session the listener stays quiet, but an enrolled voice can still give a command: that clip is
  transcribed in memory only and nothing is stored.

**Limits.** A recording of an enrolled person's voice could trigger a command; that is why the allowlist is
low-risk devices only. Speech recognition will sometimes mishear, and a misheard wake phrase just does nothing.



## Fridge camera

A camera that can give a still picture (a Wi-Fi camera snapshot address, a Home Assistant camera, or a command that prints a frame) lets the kitchen notice what is running low and what needs eating. Set it up on the **Fridge** page: add the camera, press Preview to check the view, press Scan now, then turn it on.

- **Photos are never stored.** Each is read in memory and thrown away; only the item list is kept.
- **When photos are taken:** when a door sensor calls the address shown on the Fridge page, every 6 hours as a safety net, and about 45 minutes after you tick groceries off the list (they were probably just bought). Limits on photos per day and spacing apply.
- **Running low:** items read as out or low become grocery suggestions, within the same 3-a-day cap as everything else. "Wrong" or "Skip" pauses that item.
- **Expiry:** printed dates are read when clearly legible. With no printed date, a use-by date is estimated from the day the item was added (or ticked off the grocery list), for example yogurt about 14 days. Estimates are a nudge to "eat it or toss it?", never a fact. The very first scan can't know how old existing items are, so they get no estimate until restocked. Turn estimating off in Settings.
- **Claude first, then local:** Claude reads every photo while a local vision model (Ollama) reads the same ones in the background. Once it agrees with Claude over the last 15 checked photos at 85% or better, it takes over, with Claude spot-checking about 1 in 4 and taking back over if agreement slips. The local model can't be retrained; it improves from your corrections, which are passed along as hints. Dates from the local model are ignored until you choose to trust them.
- **Privacy:** while Claude reads, photos go to Anthropic's API. Set "Who reads the fridge photos" to "Local model only" in Settings to keep them on this computer.
- Command line: `python -m kitchen fridge scan` and `python -m kitchen fridge status`.

## Blinds, thermostat, and locks (PIN approval)

**Blinds and thermostat** work like lights: add them on the Devices page as Home Assistant devices (`cover.…` and `climate.…`). Say "open the living room blinds", "set the blinds to 50 percent", "set the thermostat to 70", "raise the thermostat by 3 degrees" or "make it warmer". The thermostat only accepts temperatures between `commands.temp_min` and `temp_max` (default 60 to 80, in your Home Assistant's unit), so a misheard number can't freeze or bake the house.

**Locks, garage doors, gates, alarms, cameras, and the oven, stove or furnace** are never controlled by a voice alone. They have to be added as *protected* devices, and anything that makes the house less safe needs your PIN on your phone:

| Needs your PIN | Works by voice alone |
|---|---|
| unlock, open (garage, gate), disarm, camera off, oven or stove on | lock, close, arm, camera on, oven or stove off |

How it works: an enrolled voice says "hey kitchen, unlock the front door". Nothing moves yet. Your phone gets a high-priority message with a one-time link. On that page you enter your PIN, and only then does the door move. The link works once and expires after 2 minutes. Three wrong PINs cancel the request and lock all approvals for 15 minutes. Every request is listed on the Devices page.

Setup (Devices page, "Locks, doors and alarms"): choose a PIN (6 to 12 digits, stored only as a salted hash in Windows Credential Manager; or `python -m kitchen pin set`), enter the address your phone uses to reach this computer (for example `http://192.168.1.20:8766`), then add the lock as a protected device. Windows will ask once to allow the dashboard through the firewall; allow it on private networks only.

Things to know:
- The approval page is served over plain http on your home network. Anyone on your Wi-Fi who can watch the traffic could see a PIN typed there. Use a network you trust, or put it behind a private VPN such as Tailscale or an https proxy.
- A copied or recorded voice can start a request but can't finish it. The PIN is what protects the door, so don't say it aloud near the microphone.
- Nothing re-locks a door for you. If you want that, use a timer in Home Assistant.
- Home Assistant alarm panels that require a code may refuse "disarm"; that's left to Home Assistant.

## More things it does

- **Practice mode** (Settings): works out suggestions exactly as usual but sends nothing to any phone. They show up on the dashboard as "Would have been sent", and still count toward the daily limit, so you can check the quality before turning it on. A good first week.
- **Backup and restore**: `python -m kitchen backup` (or Settings, "Back up now") saves the database, lists, recipes, the learned filter and your settings to one zip. A copy is made weekly and the last six are kept. `python -m kitchen restore FILE.zip` puts it on a new computer (add `--force` to replace existing data; a safety copy is made first). Your API key, Google sign-ins, Home Assistant token and approval PIN are deliberately not included: re-enter them after a restore. The backup does contain your private ntfy topics, so keep it private.
- **Shop** page: a big-button list for the store, grouped by aisle, with an optional price per item. Tick items in the cart; ticking also starts the "bought it" clock for the fridge. To use it from your phone, start the dashboard with `python -m kitchen ui --lan` and open the same link with this computer's address.
- **Spending**: from ticked-off items that have a price, by store, for 7 and 30 days (Lists page, Grocery). Items without a price are counted but never guessed.
- **Restock prediction**: after you've bought something 3 or more times at a fairly steady rhythm, it suggests it when you're due ("You buy it about every 9 days"). It skips things already on the list or plentiful in the fridge, and never asks about the same item twice in 2 weeks.
- **Meal ideas** (Recipes page): saved recipes ranked by what's in the fridge and what needs using up. "Add missing" adds only what's neither in the fridge nor already on the list. When something is about to expire, a "Use up the chicken: Sheet Pan Fajitas?" suggestion can go out too.
- **Morning message** (off by default, Settings): today's plans, what needs using up, your grocery list, one dinner idea. **Weekly summary**: Sunday evening, what was suggested and accepted. Both are written on this computer, count toward the daily limit, and are not sent in practice or away mode. Try them with `python -m kitchen digest morning` or `digest week`.
- **Away mode** (Settings, or `python -m kitchen away on --until 2026-12-20`): pauses listening and suggestions, and moves the lights and blinds you choose (evening on/off at random, blinds open by day and closed at night). Only plain lights, plugs and blinds can be chosen; locks, doors, garage and alarms never are. "I'm back" ends it.
- **Voice**: "hey kitchen, that's wrong" (or "never suggest that again") marks the latest suggestion as wrong so it learns; "dismiss that" and "add that" answer it. "we have company" (optionally "for 2 hours") or "stop listening for 30 minutes" pauses listening; the default is 3 hours and the most is 12. Only enrolled voices can do any of these.

## Spoken replies (optional)

Off by default. Turn it on from the Devices page ("Spoken replies"), and press "Test the voice" to hear it. The kitchen then answers voice commands out loud through the laptop speakers ("Done: TV turned on"). It uses the voices already installed in Windows, and nothing leaves the computer. Replies still go to your phone either way.

- It only speaks between `speech.hours` (default 7:00 to 21:30). Volume and speed are in Settings; pick another installed voice with `speech.voice` in `config.local.toml`.
- While it talks, and for a moment after, the microphone is ignored, so it never hears itself.
- "Also read new suggestions aloud" is a separate switch and off by default. They're never read aloud when guests are around, while listening is paused, or if they're gifts or hidden from someone.
- PIN approvals are never spoken, only "check your phone".


## The Kitchen phone app (replaces ntfy)

Your own Android app gets suggestions and PIN approvals straight from this computer, with Add it / Skip / Misheard
buttons on the notification and a PIN screen in the app. Nothing goes through any outside service.

1. Build the APK (see `android/README.md`: GitHub builds it for you, or use Android Studio). **It has not been compiled or run by me**, so treat the first build as a test.
2. Dashboard > **Phone**: save, then restart the dashboard so the phone connection starts (port 8767).
3. Make a pairing code for a person and type it into the app with the address shown. Codes work once and expire in 10 minutes; five wrong tries lock pairing for 15 minutes.
4. Away from home: install Tailscale on the computer and phone and put the computer's Tailscale address in the Phone page. Traffic then stays inside your private network.
5. Delivery: "Kitchen app where installed, otherwise ntfy" is the default. Surprises (gifts) are still hidden from the person they're for.

Approvals: with a paired phone you don't need the separate approval web address; the PIN is entered in the app.
Remove a lost phone on the Phone page and it stops receiving anything immediately.
