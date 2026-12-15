"""Atomic room limits and controls across local workers. No transcripts or user IDs."""

from hashlib import sha256
from datetime import datetime
from pathlib import Path
import json
import re
from contextlib import contextmanager

from . import diagnostics
from .facts import ZONE, quiet
from .storage import locked, save


def digest(value):
    return sha256(value.encode()).hexdigest()


def managers(settings):
    return set(re.split(r"[\s,]+", settings.ROO_ROOM_MANAGERS)) - {""}


def command(text, bot):
    value = re.sub(r"\s+", " ", text.strip())
    prefix = rf"(?:<@{re.escape(bot)}(?:\|[^>]+)?>|roo)[, :]+"
    if not re.match(prefix, value, re.I):
        return None
    return {
        "shush": "mute",
        "be quiet": "mute",
        "tags only": "tags",
        "resume": "resume",
        "forget my messages": "forget",
        "forget me": "forget",
        "where did that come from": "source",
        "source": "source",
        "that's out of date": "dispute",
        "that’s out of date": "dispute",
    }.get(re.sub("^" + prefix, "", value, count=1, flags=re.I).casefold().strip(".!? "))


class Controls:
    def __init__(self, settings, room):
        path = Path(settings.ROO_ROOM_STATE_DIR) / "controls"
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.path = path / (digest(room) + ".json")

    @contextmanager
    def state(self, now):
        with locked(self.path):
            state = (
                json.loads(self.path.read_text())
                if self.path.exists()
                else {
                    "muted": {},
                    "seen": {},
                    "used": [],
                    "tags": False,
                    "sent": {},
                }
            )
            for key in ("muted", "seen"):
                state[key] = {k: v for k, v in state[key].items() if v > now}
            state["leases"] = {
                key: lease for key, lease in state.get("leases", {}).items() if key in state["seen"]
            }
            state["used"] = [m for m in state["used"] if m[0] > now - 90000]
            state["sent"] = {k: v for k, v in state["sent"].items() if v[0] > now - 90000}
            yield state
            save(self.path, state)

    def apply(self, action, root, in_thread, manager, now):
        with self.state(now) as s:
            if action == "mute":
                s["muted"][digest(root) if in_thread else "*"] = now + 14400
                return (
                    "I’ll leave this thread quiet for four hours."
                    if in_thread
                    else ("I’ll wait for tags in this channel for four hours.")
                )
            if not manager:
                return "Only a designated channel manager can change the room setting."
            if action == "resume":
                s["tags"] = False
                s["muted"].clear()
                return "I’ve restored this channel’s configured reply settings."
            if action == "tags":
                s["tags"] = True
                return "I’ll wait for a tag in this channel."

    def remember_post(self, post_id, root, now, source=""):
        with self.state(now) as s:
            s["sent"][digest(post_id)] = [now, digest(root), source]

    def reserve_meme_reward(self, scene, image_keys, now):
        """Only one post can claim this member-day and these rendered images."""
        day = datetime.fromtimestamp(float(scene.ts), ZONE).date()
        key = digest(f"{scene.room}:{scene.author}:{day}")
        with self.state(now) as s:
            recent = {k: t for k, t in s.get("meme_rewards", {}).items() if t > now - 30 * 86400}
            if key in recent or any(k in recent for k in image_keys):
                return None
            recent.update(dict.fromkeys([key, *image_keys], now))
            s["meme_rewards"] = recent
            return "meme:" + key

    def last_source(self, root, now):
        with self.state(now) as s:
            receipts = [v for v in s["sent"].values() if v[1] == digest(root)]
            last = max(receipts, default=[])
            return last[2] if len(last) == 3 else ""

    def dispute(self, root, now):
        with self.state(now) as s:
            if any(v[1] == digest(root) for v in s["sent"].values()):
                s["muted"][digest(root)] = now + 14400
                return True
            return False

    def muted(self, root, now):
        with self.state(now) as s:
            return s["tags"] or "*" in s["muted"] or digest(root) in s["muted"]

    def feedback(self, post_id, now):
        with self.state(now) as s:
            prior = s["sent"].get(digest(post_id))
            if prior:
                s["muted"][prior[1]] = now + 14400
                return True
            return False

    @staticmethod
    def allowed(s, scene, now, *, rating=False):
        if scene.tagged:
            return True
        if s["tags"] or "*" in s["muted"] or digest(scene.root) in s["muted"]:
            diagnostics.record("muted")
            return False
        if scene.invited or rating:
            return True
        local = datetime.fromtimestamp(now, ZONE)
        if quiet(local) and not (scene.active and 21 <= local.hour < 23):
            diagnostics.record("quiet_hours")
            return False
        interval = (12 if scene.active else 30) * 60
        if any(now - t < interval for t, _, _ in s["used"]):
            diagnostics.record("cooldown")
            return False
        return True

    def claim(self, scene, now, *, control=False, rating=False):
        from .inbox import current_lease

        lease = current_lease(scene.event_id)
        with self.state(now) as s:
            key = digest(scene.event_id)
            prior = s["leases"].get(key)
            if key in s["seen"] and not (lease and prior and prior[1] <= now):
                diagnostics.record("duplicate")
                return False
            if (lease and lease[1] <= now) or (
                not control and not self.allowed(s, scene, now, rating=rating)
            ):
                return False
            if rating or not scene.invited:
                # Limit model work independently of the much smaller reply budget.
                attempts = [t for t in s.get("attempts", ()) if t > now - 3600]
                if len(attempts) >= 60 or sum(t > now - 60 for t in attempts) >= 6:
                    diagnostics.record("attempt_limit")
                    return False
                s["attempts"] = attempts + [now]
            s["seen"][key] = now + 1800
            if lease:
                s["leases"][key] = list(lease)
            return True

    def reserve(self, scene, reply, now):
        from .inbox import current_lease

        lease = current_lease(scene.event_id)
        with self.state(now) as s:
            key = digest(scene.event_id)
            if lease or key in s["leases"]:
                if not lease or s["leases"].get(key) != list(lease) or lease[1] <= now:
                    return False
            if key not in s["seen"] or (
                reply.kind != "control" and not self.allowed(s, scene, now, rating=reply.kind == "meme")
            ):
                return False
            # One effect per event. Uncertain provider outcomes never auto-retry.
            if s["seen"][key] > now + 1800:
                return False
            if reply.volunteered:
                age = now - float(scene.ts)
                if not (5 <= age < 90 if reply.kind == "joke" else 45 <= age < 180):
                    diagnostics.record("stale")
                    return False
                local_day = datetime.fromtimestamp(now, ZONE).date()
                today = [m for m in s["used"] if datetime.fromtimestamp(m[0], ZONE).date() == local_day]
                if any(m[1] == digest(scene.root) for m in today):
                    diagnostics.record("thread_limit")
                    return False
                total_limit, joke_limit = (8, 4) if scene.active else (5, 2)
                if len(today) >= total_limit:
                    diagnostics.record("daily_limit")
                    return False
                if reply.kind == "joke" and sum(m[2] == "joke" for m in today) >= joke_limit:
                    diagnostics.record("joke_limit")
                    return False
                s["used"].append([now, digest(scene.root), reply.kind])
            s["leases"].pop(key, None)
            s["seen"][key] = now + 86400
            return True
