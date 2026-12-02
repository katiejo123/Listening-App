"""Switching devices on and off. Deliberately narrow: only a short allowlist of device types and Home Assistant
domains, and a hard block on anything that sounds like security or heat."""
from __future__ import annotations

import json
import os
import re
import subprocess
import urllib.request

from . import config as C
from .tv import _base, _fetch

CAPABLE = {"roku", "homeassistant", "shelly", "tasmota", "command", "http"}
PRIORITY = {"roku": 0, "homeassistant": 1, "command": 2, "http": 3, "tasmota": 4, "shelly": 5}  # TV: best first
HA_DOMAINS = {"media_player", "light", "switch", "fan", "scene", "humidifier", "vacuum", "input_boolean", "cover", "climate"}
BLOCKED = re.compile(r"lock|garage|door|gate|alarm|siren|camera|security|oven|stove|furnace", re.I)
# Things that can only be controlled when added as "protected", and where the risky direction needs a PIN approval.
PROTECTED_DOMAINS = {"lock", "alarm_control_panel", "camera"}  # blinds and thermostats are ordinary; garage doors are caught by name
HA_SERVICE = {  # (domain, action) -> service
    ("cover", "on"): "open_cover", ("cover", "off"): "close_cover",
    ("lock", "lock"): "lock", ("lock", "unlock"): "unlock", ("cover", "open"): "open_cover", ("cover", "close"): "close_cover",
    ("alarm_control_panel", "arm"): "alarm_arm_away", ("alarm_control_panel", "disarm"): "alarm_disarm",
}
ACTIONS = ("on", "off", "lock", "unlock", "open", "close", "arm", "disarm", "set", "up", "down")
SAFE_ACTIONS = {"lock", "close", "arm"}  # the secure direction never needs a PIN
HEAT = re.compile(r"oven|stove|furnace", re.I)


class ControlError(Exception):
    pass


def _text(name: str, source: dict) -> str:
    return " ".join(str(x) for x in (name, source.get("name"), source.get("entity"), source.get("url")) if x)


def is_sensitive(name: str, source: dict) -> bool:
    ent = str(source.get("entity", ""))
    return bool(BLOCKED.search(_text(name, source))) or ent.split(".")[0] in PROTECTED_DOMAINS


def needs_pin(name: str, source: dict, action: str) -> bool:
    """Locks, doors, alarms, cameras and heat can only be controlled when added as protected, and anything that
    makes the house less safe (unlock, open, disarm, camera off, oven on) must be approved with a PIN on the phone."""
    if not is_sensitive(name, source) or action in SAFE_ACTIONS:
        return False
    text = _text(name, source)
    if HEAT.search(text) and action == "off":
        return False
    if re.search(r"camera", text, re.I) and action == "on":
        return False
    return True


def check_allowed(name: str, source: dict, action: str = "on", approved: bool = False) -> None:
    if not is_sensitive(name, source):
        return
    if not source.get("protected"):
        raise ControlError("blocked for safety: locks, doors, garage, alarms, cameras and heating appliances can only be "
                           "controlled when added as protected devices, with a PIN approval on your phone")
    if needs_pin(name, source, action) and not approved:
        raise ControlError("this needs your PIN approval")


def _send(url: str, method: str = "GET", headers: dict | None = None, body: dict | None = None) -> None:
    data = json.dumps(body).encode() if body is not None else (b"" if method == "POST" else None)
    h = dict(headers or {})
    if body is not None:
        h["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=h, method=method)
    urllib.request.urlopen(req, timeout=6).read()


def set_power(source: dict, on: bool, name: str = "") -> str:
    return set_action(source, "on" if on else "off", name)


def _ha_get(source: dict, path: str) -> dict:
    token = C.get_secret("homeassistant") or os.environ.get("HASS_TOKEN")
    if not token:
        raise ControlError("no Home Assistant token; run: python -m kitchen setsecret homeassistant")
    req = urllib.request.Request(f"{source['url'].rstrip('/')}{path}", headers={"Authorization": f"Bearer {token}"})
    return json.loads(urllib.request.urlopen(req, timeout=6).read())


def _ha_level(source: dict, action: str, value: float | None, limits: dict) -> str:
    entity = source["entity"]
    domain = entity.split(".")[0]
    token = C.get_secret("homeassistant") or os.environ.get("HASS_TOKEN")
    auth = {"Authorization": f"Bearer {token}"}
    try:
        if domain == "climate":
            if action == "set":
                target = value
            else:
                attrs = _ha_get(source, f"/api/states/{entity}").get("attributes", {})
                now_t = attrs.get("temperature") or attrs.get("current_temperature")
                if now_t is None:
                    raise ControlError("the thermostat didn't say what it is set to")
                step = value if value else float(limits.get("temp_step", 2))
                target = float(now_t) + (step if action == "up" else -step)
            if target is None:
                raise ControlError("say what temperature to set")
            target = clamp_temp(limits, float(target))
            _send(f"{source['url'].rstrip('/')}/api/services/climate/set_temperature", "POST", auth,
                  {"entity_id": entity, "temperature": target})
            return f"set to {target:g}"
        if domain == "cover":
            if action in ("up", "down") and value is None:
                svc = "open_cover" if action == "up" else "close_cover"
                _send(f"{source['url'].rstrip('/')}/api/services/cover/{svc}", "POST", auth, {"entity_id": entity})
                return "opened" if action == "up" else "closed"
            if value is None or not 0 <= value <= 100:
                raise ControlError("blinds take a position from 0 to 100 percent")
            pos = int(value)
            _send(f"{source['url'].rstrip('/')}/api/services/cover/set_cover_position", "POST", auth,
                  {"entity_id": entity, "position": pos})
            return f"set to {pos} percent"
    except ControlError:
        raise
    except Exception as e:
        raise ControlError(f"could not reach it ({e.__class__.__name__})") from e
    raise ControlError(f"a {domain} can't be set to a level")


def clamp_temp(cfg_commands: dict, value: float) -> float:
    lo, hi = float(cfg_commands.get("temp_min", 60)), float(cfg_commands.get("temp_max", 80))
    if not lo <= value <= hi:
        raise ControlError(f"I only set the thermostat between {lo:g} and {hi:g}")
    return value


def set_action(source: dict, action: str, name: str = "", approved: bool = False, value: float | None = None,
               limits: dict | None = None) -> str:
    """on/off for most things; open, close or a position for blinds; a temperature for thermostats; lock, unlock,
    arm, disarm for protected ones. Returns a short word describing what was done."""
    if action not in ACTIONS:
        raise ControlError(f"unknown action '{action}'")
    check_allowed(name, source, action, approved)
    if source.get("type") == "homeassistant" and action in ("set", "up", "down"):
        return _ha_level(source, action, value, limits or {})
    t = source.get("type")
    on = action != "off"
    word = action
    try:
        if t == "roku":
            _send(f"{_base(source, 8060)}/keypress/{'PowerOn' if on else 'PowerOff'}", "POST")
        elif t == "homeassistant":
            entity = source["entity"]
            domain = entity.split(".")[0]
            if domain not in HA_DOMAINS and not (source.get("protected") and domain in PROTECTED_DOMAINS):
                raise ControlError(f"'{domain}' devices are not allowed (allowed: {', '.join(sorted(HA_DOMAINS))})")
            if domain == "scene" and action == "off":
                raise ControlError("scenes can only be turned on")
            service = HA_SERVICE.get((domain, action))
            if service is None and action not in ("on", "off"):
                raise ControlError(f"a {domain} can't be asked to {action}")
            service = service or f"turn_{word}"
            token = C.get_secret("homeassistant") or os.environ.get("HASS_TOKEN")
            if not token:
                raise ControlError("no Home Assistant token; run: python -m kitchen setsecret homeassistant")
            _send(f"{source['url'].rstrip('/')}/api/services/{domain}/{service}", "POST",
                  {"Authorization": f"Bearer {token}"}, {"entity_id": entity})
        elif t == "shelly":
            ch, gen = int(source.get("channel", 0)), str(source.get("gen", "auto"))
            base = _base(source)
            if gen in ("2", "auto"):
                try:
                    _send(f"{base}/rpc/Switch.Set?id={ch}&on={'true' if on else 'false'}")
                    return word
                except Exception:
                    if gen == "2":
                        raise
            _send(f"{base}/relay/{ch}?turn={word}")
        elif t == "tasmota":
            _fetch(f"{_base(source)}/cm?cmnd=Power%20{'On' if on else 'Off'}")
        elif t == "command":
            cmd = source.get(f"cmd_{action}")
            if not cmd:
                raise ControlError(f"this command device has no cmd_{word}")
            p = subprocess.run(cmd, capture_output=True, timeout=float(source.get("timeout", 10)),
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            if p.returncode != 0:
                raise ControlError(f"the command exited with {p.returncode}")
        elif t == "http":
            url = source.get(f"url_{action}")
            if not url:
                raise ControlError(f"this http device has no url_{word}")
            _send(url)
        else:
            raise ControlError(f"can't switch '{t}' devices from here; add the device through Home Assistant")
    except ControlError:
        raise
    except Exception as e:
        raise ControlError(f"could not reach it ({e.__class__.__name__})") from e
    return word
