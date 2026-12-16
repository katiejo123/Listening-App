from __future__ import annotations

import argparse
import json
import logging
import logging.handlers
import secrets
import sys
import time

from . import config as C
from .db import connect


def _setup_logging(cfg: dict) -> None:
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    fh = logging.handlers.RotatingFileHandler(
        C.data_path(cfg, "kitchen.log"), maxBytes=1_000_000, backupCount=3, encoding="utf-8"
    )
    fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root.addHandler(fh)
    if sys.stderr is not None:  # pythonw.exe has no console
        sh = logging.StreamHandler()
        sh.setFormatter(logging.Formatter("%(levelname)s %(message)s"))
        root.addHandler(sh)

    def hook(kind, value, tb):  # pythonw.exe has nowhere to print a crash, so make sure it reaches the log
        logging.getLogger("kitchen").critical("crashed", exc_info=(kind, value, tb))
        sys.__excepthook__(kind, value, tb)

    sys.excepthook = hook


def cmd_init(cfg, args):
    p = C.ROOT / "config.local.toml"
    if p.exists() and "topic" in p.read_text():
        print(f"{p.name} already has ntfy topics; leaving it alone.")
    else:
        topic, fb = "kitchen-" + secrets.token_urlsafe(18), "kitchen-fb-" + secrets.token_urlsafe(18)
        p.write_text(f'[ntfy]\ntopic = "{topic}"\nfeedback_topic = "{fb}"\n', encoding="utf-8")
        print(f"Created {p} with two random private topics.")
    cfg = C.load()
    print(
        "\nOn your Android phone: install the free 'ntfy' app, tap +, and subscribe to this topic:\n"
        f"    {cfg['ntfy']['topic']}\n"
        "(Treat the topic name like a password. Do not subscribe to the feedback topic; the buttons use it.)"
    )


def cmd_setkey(cfg, args):
    import getpass

    if args.optional and C.get_api_key():
        print("Anthropic API key: already saved.")
        return
    prompt = ("Paste your Anthropic API key and press Enter (input is hidden).\n"
              "No key yet? Just press Enter; you can add it later on the dashboard's Health page: ") if args.optional \
        else "Paste your Anthropic API key (input hidden): "
    key = getpass.getpass(prompt).strip()
    if not key and args.optional:
        print("Skipped. Add it later on the Health page.")
        return
    if not key.startswith("sk-"):
        print("That does not look like an API key; nothing saved.")
        return 1
    C.set_api_key(key)
    print("Saved to Windows Credential Manager. No re-login will ever be needed.")


def cmd_capture(cfg, args):
    from . import capture
    from .state import write_state

    try:
        capture.run(cfg)
    except KeyboardInterrupt:
        raise
    except BaseException as e:  # tell the Health page and the watchdog why, then exit so the task restarts it
        msg = str(e).strip().splitlines()[0][:200] if str(e).strip() else ""
        if "PortAudio" in type(e).__name__ or "sounddevice" in repr(type(e)) or "device" in msg.lower():
            msg = "microphone problem: " + (msg or type(e).__name__)
        write_state(cfg, running=False, error=msg or type(e).__name__)
        logging.getLogger("kitchen.capture").exception("listener stopped")
        raise


def cmd_analyze(cfg, args):
    from . import analyze, feedback

    from .db import kv_set

    con = connect(cfg)
    try:
        feedback.sync(con, cfg)
        out = analyze.run(con, cfg, dry_run=args.dry_run)
    except Exception as e:
        kv_set(con, "last_analyze_error", f"{type(e).__name__}: {str(e)[:200]}")
        raise
    kv_set(con, "last_analyze", str(time.time()))
    kv_set(con, "last_analyze_error", "")
    print(json.dumps(out))


def cmd_remind(cfg, args):
    from . import feedback
    from .notify import Notifier

    con = connect(cfg)
    feedback.sync(con, cfg)
    feedback.send_due_reminders(con, cfg, Notifier(cfg))
    from . import google

    google.sync_all(cfg, con)  # shared lists and any calendar events that were waiting for a connection
    from . import fridge

    fridge.after_shopping(cfg, con, Notifier(cfg))  # groceries ticked off earlier: look in the fridge once they're put away
    from . import away, backup, briefing, shopping

    n = Notifier(cfg)
    shopping.suggest_restock(cfg, con, n)  # "you usually buy eggs about now"
    briefing.send_morning(cfg, con, n)
    briefing.send_digest(cfg, con, n)
    away.tick(cfg, con)  # lights and blinds while you're away
    from . import phone

    phone.prune(cfg, con)
    backup.auto(cfg)  # about once a week


def cmd_feedback(cfg, args):
    from . import feedback

    print(feedback.sync(connect(cfg), cfg), "reactions applied")


def cmd_train(cfg, args):
    from . import train

    print(json.dumps(train.train(connect(cfg), cfg), indent=2))


def cmd_pause(cfg, args):
    from .capture import pause_file

    until = time.time() + args.minutes * 60 if args.minutes else None
    pause_file(cfg).write_text(json.dumps({"until": until}))
    print("Paused" + (f" for {args.minutes} minutes." if args.minutes else " until you run resume."))


def cmd_resume(cfg, args):
    from .capture import pause_file

    pause_file(cfg).unlink(missing_ok=True)
    print("Listening resumed.")


def cmd_enroll(cfg, args):
    """Record about a minute of someone talking and save their voiceprint (stored locally only)."""
    import numpy as np
    import sounddevice as sd

    from . import speakers as S

    name = S.valid_name(args.name)
    con = connect(cfg)
    if args.replace:
        S.delete_voice(con, name)
    sid = S.SpeakerID(cfg, con)
    print(f"Enrolling {name}. Only {name} should talk. Speak normally for {args.seconds} seconds, ideally in the "
          "kitchen with the usual background noise (describe your day, read something aloud, chat).")
    input("Press Enter to start... ")
    audio = sd.rec(int(args.seconds * S.SR), samplerate=S.SR, channels=1, dtype="float32",
                   device=cfg["capture"]["device"] or None)
    sd.wait()
    clips = S.speech_clips(audio[:, 0], cfg["capture"]["min_rms"])
    total = sum(len(c) for c in clips) / S.SR
    if len(clips) < 5 or total < 20:
        print(f"Only {len(clips)} usable clips ({total:.0f}s of speech). Please try again and talk more continuously.")
        return 1
    S.add_voice(con, name, [sid.embed(c) for c in clips])
    topic, created = C.ensure_person_topic(name)
    print(f"Saved {len(clips)} clips ({total:.0f}s of speech) for {name}. The listener picks this up within a minute.")
    if created:
        print(f"\nOn {name}'s phone, subscribe in the ntfy app to this private topic:\n    {topic}\n"
              "(Gift ideas for someone are then sent only to everyone else's phone.)")
    cmd_voices(cfg, args)


def cmd_voices(cfg, args):
    import numpy as np

    from . import speakers as S

    samples = S.load_samples(connect(cfg))
    if not samples:
        print("No voices enrolled yet. Run: python -m kitchen enroll NAME")
        return
    for n, E in samples.items():
        print(f"{n}: {len(E)} voice samples")
    rep = S.calibrate(samples)
    print("calibration:", json.dumps(rep))
    if rep["separable"] is False:
        print("These voices overlap too much to tell apart reliably. Re-enroll both in the kitchen with normal "
              "background noise and more speech each; until then expect more '?' labels.")
    elif rep["suggested_match"]:
        print(f"Suggested in config.toml:  [speakers] match_threshold = {rep['suggested_match']}, "
              f"reject_threshold = {rep['suggested_reject']}  (defaults are 0.45 / 0.25)")
    print("Tip: enrolling in the real kitchen, with real noise, gives better thresholds than a quiet room.")


def cmd_forget(cfg, args):
    from . import speakers as S

    print(S.delete_voice(connect(cfg), args.name), "voice samples deleted for", args.name)


def _add_source_opts(p):
    p.add_argument("--name")
    p.add_argument("--host")
    p.add_argument("--port")
    p.add_argument("--url")
    p.add_argument("--entity", help="homeassistant entity id, e.g. media_player.living_room_tv")
    p.add_argument("--path", help="http: dotted path into the JSON, e.g. data.power")
    p.add_argument("--gen", help="shelly: 1, 2 or auto")
    p.add_argument("--channel", type=int)
    p.add_argument("--threshold", type=float, help="plugs: watts above which the TV counts as on (default 20)")
    p.add_argument("--above", type=float)
    p.add_argument("--on-values", dest="on_values")
    p.add_argument("--on-regex", dest="on_regex")
    p.add_argument("--cmd", help='command source, quoted, e.g. --cmd "adb -s 192.168.1.50:5555 shell dumpsys power"')


def _add_source_opts_no_name(p):
    _add_source_opts(p)
    # `device add NAME ...` uses a positional name; --name from the shared options is simply ignored there
    return p


def _source_from_args(args, typ, target):
    import shlex

    src = {"type": typ}
    for key in ("host", "port", "url", "entity", "path", "gen", "channel"):
        v = getattr(args, key, None)
        if v is not None:
            src[key] = v
    if target:
        src["url" if typ in ("homeassistant", "http") else "host"] = target
    if args.threshold is not None:
        src["threshold_w"] = args.threshold
    if args.above is not None:
        src["above"] = args.above
    if args.on_values:
        src["on_values"] = args.on_values.split(",")
    if args.on_regex:
        src["on_regex"] = args.on_regex
    if args.cmd:
        src["cmd"] = shlex.split(args.cmd)
    for flag, key in (("cmd_on", "cmd_on"), ("cmd_off", "cmd_off")):
        if getattr(args, flag, None):
            src[key] = shlex.split(getattr(args, flag))
    for key in ("url_on", "url_off"):
        if getattr(args, key, None):
            src[key] = getattr(args, key)
    if typ == "tcp" and "port" in src:
        src["port"] = int(src["port"])
    return src


def cmd_setsecret(cfg, args):
    import getpass

    v = getpass.getpass(f"Value for '{args.name}' (input hidden): ").strip()
    if not v:
        print("Nothing entered; nothing saved.")
        return 1
    C.set_secret(args.name, v)
    print(f"Saved '{args.name}' to Windows Credential Manager.")


def _print_tv(results, mon):
    for src, r in results:
        state = {True: "ON", False: "off", None: "unknown"}[r.on]
        extra = " (muted)" if r.muted else ""
        print(f"  {src.get('name', src.get('type')):28} {state}{extra}  {r.detail}")
    print("combined:", "TV audible" if mon.audible() else "TV not audible", f"[combine={mon.t['combine']}]")


def cmd_tv(cfg, args):
    import sys

    from . import tv

    if args.action == "list":
        srcs = cfg["tv"]["sources"]
        print(f"mode={cfg['tv']['mode']}  sources={len(srcs)}")
        for sc in srcs:
            print("  ", {k: v for k, v in sc.items()})
        return
    if args.action == "test":
        mon = tv.TvMonitor(cfg)
        if not mon.sources:
            print("No TV sources yet. Add one, e.g.: python -m kitchen tv add roku 192.168.1.50")
            return
        _print_tv(mon.poll_once(), mon)
        return
    if args.action == "remove":
        print("removed" if tv.remove_source(args.type) else "no source with that name (see: kitchen tv list)")
        return
    # add
    src = _source_from_args(args, args.type, args.target)
    if args.name:
        src["name"] = args.name
    try:
        name = tv.add_source(src)
    except ValueError as e:
        print("Could not add that source:", e)
        return 1
    print(f"Added '{name}' to config.local.toml. Testing it now...")
    if args.type == "homeassistant" and not C.get_secret("homeassistant") and sys.stdin.isatty():
        cmd_setsecret(cfg, argparse.Namespace(name="homeassistant"))
    cfg2 = C.load()
    mon = tv.TvMonitor(cfg2, [s for s in cfg2["tv"]["sources"] if s.get("name") == name])
    _print_tv(mon.poll_once(), mon)
    print("Turn the TV on and off and run `python -m kitchen tv test` to confirm both states. Restart the "
          "'Kitchen Capture' task (or sign out and in) so the listener picks up the change.")


def cmd_wake(cfg, args):
    from . import commands as K

    c = cfg["commands"]
    if args.action == "set":
        try:
            phrase = K.validate_wake(args.phrase)
        except ValueError as e:
            print("Can't use that:", e)
            return 1
        C.set_local("commands", "wake", phrase)
        C.set_local("commands", "enabled", True)
        if args.aliases:
            C.set_local("commands", "wake_aliases", [K.normalize(a) for a in args.aliases.split(",") if a.strip()])
        print(f"Wake phrase set to: {phrase!r}. Voice commands are ON for enrolled voices only.")
        print("Next: run `wake listen` and say the phrase a few times to see how it is heard, then add the "
              "common mishearings with `wake alias`. Try: \"%s, turn on the TV\"." % phrase)
        if not cfg["tv"]["sources"] and not c["devices"]:
            print("Nothing to control yet. Add a TV (`tv add ...`) or a device (`device add ...`).")
    elif args.action == "off":
        C.set_local("commands", "enabled", False)
        print("Voice commands are off.")
    elif args.action == "alias":
        cur = list(c["wake_aliases"])
        a = K.normalize(args.phrase)
        if a and a not in cur:
            cur.append(a)
        C.set_local("commands", "wake_aliases", cur)
        print("Wake phrase also accepted as:", ", ".join(cur))
    elif args.action == "show":
        print(f"enabled={c['enabled']}  wake={c['wake']!r}  aliases={c['wake_aliases']}  who={c['who']}")
        print("devices:", ", ".join(d["name"] for d in K.build_devices(cfg)) or "none")
    elif args.action == "test":
        nt = K.normalize(args.phrase)
        body = K.match_wake(nt, [c["wake"], *c["wake_aliases"]], c["match_threshold"]) if c["wake"] else None
        if body is None:
            print("No wake phrase heard in that text (so nothing would happen).")
            return
        print("wake phrase: heard; remainder:", repr(body))
        intent = K.parse_intent(body)
        if intent is None:
            print("command: not understood")
            return
        on, spoken = intent
        dev = K.find_device(spoken, K.build_devices(cfg))
        print(f"command: turn {'on' if on else 'off'} '{spoken}' ->",
              f"device '{dev['name']}'" if dev else "unknown device")
        if args.run:
            print(K.run_intent(cfg, on, spoken))
        else:
            print("(add --run to actually do it)")
    elif args.action == "listen":
        import sounddevice as sd
        from faster_whisper import WhisperModel

        from . import speakers as S

        print("Loading speech model...")
        model = WhisperModel(cfg["capture"]["whisper_model"], device="cpu", compute_type="int8")
        input(f"Press Enter, then say your wake phrase and a command (about {args.seconds} seconds)... ")
        audio = sd.rec(int(args.seconds * S.SR), samplerate=S.SR, channels=1, dtype="float32",
                       device=cfg["capture"]["device"] or None)
        sd.wait()
        kw = {"initial_prompt": c["wake"]} if c["bias_whisper"] and c["wake"] else {}
        segs, _ = model.transcribe(audio[:, 0], language=cfg["capture"]["language"] or None, vad_filter=True, **kw)
        heard = " ".join(x.text.strip() for x in segs).strip()
        print("Heard:", repr(heard))
        nt = K.normalize(heard)
        body = K.match_wake(nt, [c["wake"], *c["wake_aliases"]], c["match_threshold"]) if c["wake"] else None
        if body is None:
            n = max(1, len(K.normalize(c["wake"]).split())) if c["wake"] else 2
            guess = " ".join(nt.split()[:n])
            print("Wake phrase NOT recognised. If that is how your phrase tends to come out, accept it with:\n"
                  f'    python -m kitchen wake alias "{guess}"\n'
                  "Or pick a more distinctive phrase, or set bias_whisper = true in the [commands] section.")
        else:
            print("Wake phrase recognised. Command part:", repr(body), "->", K.parse_intent(body) or "not understood")


def cmd_device(cfg, args):
    from . import commands as K
    from . import control

    if args.action == "list":
        for d in K.build_devices(cfg):
            print(f"  {d['name']:20} via " + ", ".join(s.get("type", "?") for s in d["sources"]))
        return
    if args.action == "remove":
        print("removed" if C.remove_block("commands.devices", args.name) else "no device with that name")
        return
    src = _source_from_args(args, args.type, args.target)
    src["name"] = args.name
    if args.aliases:
        src["aliases"] = [a.strip() for a in args.aliases.split(",") if a.strip()]
    try:
        K.add_device(src)
    except ValueError as e:
        print("Could not add that device:", e)
        return 1
    print(f"Added device '{args.name}'. Try: python -m kitchen wake test \"hey whatever turn on {args.name}\" --run")


def cmd_say(cfg, args):
    """Add a fake transcript line (back-dated so the next analyze run picks it up) to test the pipeline."""
    con = connect(cfg)
    con.execute("INSERT INTO transcript(ts,text) VALUES(?,?)", (time.time() - args.ago, args.text))
    con.commit()
    print("added")


def cmd_status(cfg, args):
    from .capture import is_paused
    from .llm import choose_backend

    con = connect(cfg)
    q = lambda s: con.execute(s).fetchall()
    print("paused:", is_paused(cfg))
    print("transcript rows:", q("SELECT COUNT(*) c FROM transcript")[0]["c"],
          "| unanalyzed:", q("SELECT COUNT(*) c FROM transcript WHERE analyzed=0")[0]["c"])
    print("suggestions:", {r["status"]: r["c"] for r in q("SELECT status,COUNT(*) c FROM suggestions GROUP BY status")})
    print("training examples:", q("SELECT COUNT(*) c FROM training")[0]["c"],
          "| local filter trained:", C.data_path(cfg, "filter.joblib").exists())
    print("backend right now (auto mode, before random spot-check):", choose_backend(con, cfg))
    voices = [r["name"] + f" ({r['c']})" for r in con.execute("SELECT name,COUNT(*) c FROM voices GROUP BY name")]
    print("enrolled voices:", ", ".join(voices) or "none (guest detection by voice is off)")
    print("TV sources:", len(cfg["tv"]["sources"]), f"(mode {cfg['tv']['mode']})")
    print("data folder:", cfg["general"]["data_dir"])


def cmd_purge(cfg, args):
    from . import analyze

    print(analyze.purge(connect(cfg), cfg), "old transcript rows deleted")


def cmd_backup(cfg, args):
    from . import backup

    p = backup.make(cfg, args.path)
    print("Backup written:", p)
    print("It does not include your Anthropic key, Google sign-ins, Home Assistant token or approval PIN; you enter those again after a restore.")
    print("It does include your private ntfy topics, so keep it private.")


def cmd_restore(cfg, args):
    from . import backup

    try:
        done = backup.restore(cfg, args.path, force=args.force)
    except (ValueError, OSError) as e:
        sys.exit(str(e))
    print(f"Restored {len(done)} files. Start Kitchen again, then re-enter your key and sign-ins: setkey, setsecret, the Google page and `pin set`.")


def cmd_away(cfg, args):
    import datetime as dt

    from . import away

    con = connect(cfg)
    if args.action == "off":
        away.stop(cfg, con)
        print("Welcome back. Listening is on again.")
    elif args.action == "on":
        back = dt.datetime.strptime(args.until, "%Y-%m-%d").replace(hour=12).timestamp() if args.until else time.time() + 7 * 86400
        away.start(cfg, con, back)
        print("Away mode on until", dt.datetime.fromtimestamp(back).strftime("%a %b %d"), "- listening and suggestions are paused.")
    else:
        print("away:", away.active(con), "| lights/blinds that move:", cfg["away"]["devices"] or "none chosen")


def cmd_digest(cfg, args):
    from . import briefing

    con = connect(cfg)
    print(briefing.build(cfg, con)["body"] if args.which == "morning" else briefing.digest(cfg, con)["body"])


def cmd_pin(cfg, args):
    import getpass

    from . import approvals

    if args.action == "status":
        print("PIN set:", approvals.pin_is_set(), "| approvals on:", cfg["approvals"]["enabled"], "| phone address:",
              cfg["approvals"]["base_url"] or "(not set)")
        return
    if args.action == "clear":
        if approvals.pin_is_set() and not approvals.verify_pin(getpass.getpass("Current PIN: ")):
            sys.exit("That PIN isn't right.")
        approvals.clear_pin()
        print("PIN removed. Locks, doors and alarms can't be controlled by voice until you set a new one.")
        return
    cur = getpass.getpass("Current PIN: ") if approvals.pin_is_set() else None
    new = getpass.getpass("New PIN (6 to 12 digits): ")
    if new != getpass.getpass("Again: "):
        sys.exit("They didn't match.")
    try:
        approvals.set_pin(new, cur)
    except ValueError as e:
        sys.exit(str(e))
    print("PIN saved.")


def cmd_fridge(cfg, args):
    from . import fridge
    from .notify import Notifier

    con = connect(cfg)
    if args.action == "status":
        avg, n = fridge.rolling_agreement(con, cfg)
        print("enabled:", cfg["fridge"]["enabled"], "| cameras:", [c["name"] for c in cfg["fridge"]["cameras"]])
        print("reader audits:", n, "avg agreement:", None if avg is None else round(avg, 2),
              "| reader now:", fridge.choose_reader(con, cfg)[0])
        for r in con.execute("SELECT label, level, count, expires FROM fridge_items WHERE ignored=0 ORDER BY level"):
            print(f"  {r['label']}: {r['level']}", f"x{r['count']}" if r["count"] else "", r["expires"] or "")
        return
    r = fridge.scan(cfg, con, force=args.force)
    print(r)
    if r["ok"]:
        print("suggestions sent:", len(fridge.suggest_all(cfg, con, Notifier(cfg))))


def cmd_ui(cfg, args):
    from .ui import server

    loader = C.load
    if args.demo:
        from .ui import demo

        demo.seed()
        loader = lambda: demo.patch(C.load())  # noqa: E731
        print("Showing sample data only. Nothing real is read or changed.")
    server.serve(loader, port=args.port or cfg["ui"]["port"], lan=args.lan, open_browser=args.open)


def cmd_doctor(cfg, args):
    from . import health

    rep = health.run(cfg, connect(cfg), deep=not args.quick)
    if args.json:
        print(json.dumps(rep, indent=1))
    else:
        mark = {"ok": "  OK  ", "warn": " CHECK", "fail": "  FIX ", "skip": "  --  "}
        for r in rep["results"]:
            print(f"[{mark[r['status']]}] {r['name']}: {r['detail']}")
            if r["fix"] and r["status"] in ("warn", "fail"):
                print(f"          What to do: {r['fix']}")
        print()
        print({"ok": "Everything looks good.", "warn": "Working, with something worth a look above.",
               "fail": "Something needs fixing; see FIX above."}[rep["overall"]])
    return 1 if rep["overall"] == "fail" else 0


def cmd_watchdog(cfg, args):
    from . import watchdog

    print(json.dumps(watchdog.tick(cfg, connect(cfg))))


def cmd_warmup(cfg, args):
    from faster_whisper import WhisperModel

    from .embeddings import FastEmbedder

    from .speakers import ensure_model

    WhisperModel(cfg["capture"]["whisper_model"], device="cpu", compute_type="int8")
    FastEmbedder(cfg)(["warm up"])
    ensure_model(cfg)
    print("models downloaded and ready")


def main() -> int:
    cfg = C.load()
    _setup_logging(cfg)
    ap = argparse.ArgumentParser(prog="kitchen")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("setkey", help="save your Anthropic API key in Windows Credential Manager")
    p.add_argument("--optional", action="store_true", help="skip if already saved; Enter skips")
    p.set_defaults(fn=cmd_setkey)
    p = sub.add_parser("doctor", help="check every part of Kitchen and say how to fix what's wrong")
    p.add_argument("--quick", action="store_true", help="skip the microphone test and the Anthropic key test")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_doctor)
    sub.add_parser("watchdog", help="restart anything that stopped (run every 5 minutes by setup)").set_defaults(fn=cmd_watchdog)
    for name, fn in [("init", cmd_init), ("capture", cmd_capture), ("remind", cmd_remind),
                     ("feedback", cmd_feedback), ("train", cmd_train), ("resume", cmd_resume),
                     ("status", cmd_status), ("purge", cmd_purge), ("warmup", cmd_warmup)]:
        sub.add_parser(name).set_defaults(fn=fn)
    p = sub.add_parser("analyze")
    p.add_argument("--dry-run", action="store_true", help="show what would be sent; call nothing")
    p.set_defaults(fn=cmd_analyze)
    p = sub.add_parser("pause")
    p.add_argument("--minutes", type=int, default=0)
    p.set_defaults(fn=cmd_pause)
    p = sub.add_parser("enroll")
    p.add_argument("name")
    p.add_argument("--seconds", type=int, default=60)
    p.add_argument("--replace", action="store_true", help="discard this person's earlier samples first")
    p.set_defaults(fn=cmd_enroll)
    p = sub.add_parser("forget")
    p.add_argument("name")
    p.set_defaults(fn=cmd_forget)
    sub.add_parser("voices").set_defaults(fn=cmd_voices)
    p = sub.add_parser("setsecret")
    p.add_argument("name", help="for example: homeassistant")
    p.set_defaults(fn=cmd_setsecret)
    p = sub.add_parser("tv", help="add / test / list / remove TV sources")
    p.add_argument("action", choices=["add", "test", "list", "remove"])
    p.add_argument("type", nargs="?", help="add: shelly|tasmota|roku|samsung|homeassistant|http|command|tcp; "
                                          "remove: the source name")
    p.add_argument("target", nargs="?", help="host/IP (or URL for homeassistant/http)")
    _add_source_opts(p)
    p.set_defaults(fn=cmd_tv)
    p = sub.add_parser("wake", help="choose your wake phrase")
    p.add_argument("action", choices=["set", "show", "off", "alias", "test", "listen"])
    p.add_argument("phrase", nargs="?", help="the phrase (set/alias) or the text to test")
    p.add_argument("--aliases", help="set: comma-separated extra phrases that should also count")
    p.add_argument("--run", action="store_true", help="test: actually perform the command")
    p.add_argument("--seconds", type=int, default=6)
    p.set_defaults(fn=cmd_wake)
    p = sub.add_parser("device", help="things voice commands can switch on and off")
    p.add_argument("action", choices=["add", "list", "remove"])
    p.add_argument("name", nargs="?")
    p.add_argument("type", nargs="?", help="homeassistant|roku|shelly|tasmota|command|http")
    p.add_argument("target", nargs="?", help="host/IP (or URL for homeassistant/http)")
    p.add_argument("--aliases", help="other things you might call it, comma-separated")
    p.add_argument("--cmd-on", dest="cmd_on", help="command device: program to run for 'on'")
    p.add_argument("--cmd-off", dest="cmd_off", help="command device: program to run for 'off'")
    p.add_argument("--url-on", dest="url_on")
    p.add_argument("--url-off", dest="url_off")
    _add_source_opts_no_name(p)
    p.set_defaults(fn=cmd_device)
    p = sub.add_parser("backup", help="save everything the kitchen has learned, plus lists and recipes, to one file")
    p.add_argument("path", nargs="?", default=None)
    p.set_defaults(fn=cmd_backup)
    p = sub.add_parser("restore", help="put a backup back (on a new computer, for example)")
    p.add_argument("path")
    p.add_argument("--force", action="store_true", help="replace data that is already here (a safety copy is made first)")
    p.set_defaults(fn=cmd_restore)
    p = sub.add_parser("away", help="pause listening and move lights and blinds while nobody is home")
    p.add_argument("action", nargs="?", choices=["on", "off", "status"], default="status")
    p.add_argument("--until", help="the day you are back, like 2026-12-20")
    p.set_defaults(fn=cmd_away)
    p = sub.add_parser("digest", help="print what the morning message or the weekly summary would say right now")
    p.add_argument("which", nargs="?", choices=["morning", "week"], default="week")
    p.set_defaults(fn=cmd_digest)
    p = sub.add_parser("pin", help="the PIN that approves unlocking doors and similar from your phone")
    p.add_argument("action", nargs="?", choices=["set", "clear", "status"], default="set")
    p.set_defaults(fn=cmd_pin)
    p = sub.add_parser("fridge", help="read the fridge camera now, or show what it has seen")
    p.add_argument("action", nargs="?", choices=["scan", "status"], default="scan")
    p.add_argument("--force", action="store_true", help="ignore the spacing and daily limits")
    p.set_defaults(fn=cmd_fridge)
    p = sub.add_parser("ui", help="open the dashboard")
    p.add_argument("--open", action="store_true", help="open it in your browser")
    p.add_argument("--port", type=int, default=0)
    p.add_argument("--lan", action="store_true", help="also allow phones on your home network (needs the private link)")
    p.add_argument("--demo", action="store_true", help="preview with sample data")
    p.set_defaults(fn=cmd_ui)
    p = sub.add_parser("say")
    p.add_argument("text")
    p.add_argument("--ago", type=int, default=300)
    p.set_defaults(fn=cmd_say)
    args = ap.parse_args()
    try:
        return args.fn(cfg, args) or 0
    except Exception:
        logging.getLogger("kitchen").exception("command %s failed", args.cmd)
        return 1


if __name__ == "__main__":
    sys.exit(main())
