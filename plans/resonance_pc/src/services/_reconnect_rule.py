"""Detect and dismiss the PC reconnect dialog; the prompt authorizes the click."""
from __future__ import annotations

import asyncio
from pathlib import Path

import cv2
import numpy as np

from packages.aura_core.observability.runtime_trace import log_event
from ....aura_base.src.services.observation_service import Observation


_REGION = (450, 248, 560, 294)
_PROMPT = (462, 334, 366, 52)
_CONFIRM = (887, 470, 123, 68)
_LINE = (450, 255, 380, 17)
_ASSETS = Path(__file__).resolve().parents[2] / "templates" / "status_observation"


def _template(name):
    data = cv2.imdecode(np.frombuffer((_ASSETS / f"{name}.png").read_bytes(), np.uint8), cv2.IMREAD_GRAYSCALE)
    if data is None:
        raise ValueError(f"Invalid reconnect template {name}")
    return data


def _match(frame, rect, template):
    image = cv2.cvtColor(frame.crop(rect).rgb_image(), cv2.COLOR_RGB2GRAY)
    _, score, _, point = cv2.minMaxLoc(cv2.matchTemplate(image, template, cv2.TM_CCOEFF_NORMED))
    h, w = template.shape
    return score, (rect[0] + point[0] + w // 2, rect[1] + point[1] + h // 2)


def reconnect_rule(rule_type):
    prompt = _template("reconnect_prompt")
    confirm = _template("reconnect_confirm")

    def probe(frame):
        image = frame.rgb_image()
        if int(image.max()) <= 12 or int(np.ptp(image)) < 8:
            return Observation("unknown", reason="blank_frame")
        score, _ = _match(frame, _PROMPT, prompt)
        line = frame.crop(_LINE).rgb_image().astype(np.int16)
        blue = (line[:, :, 2] > 125) & (line[:, :, 2] - line[:, :, 0] > 65)
        has_panel = float(np.max(np.mean(blue, axis=1))) >= .8
        if score < .72:
            return Observation("absent", value={"prompt_score": score})
        if score < .86 or not has_panel:
            return Observation("unknown", reason="uncertain_reconnect_prompt")
        button_score, center = _match(frame, _CONFIRM, confirm)
        return Observation("present", value={"prompt_score": score, "confirm_score": button_score},
                           client_center=center if button_score >= .86 else None)

    return rule_type("reconnect", _REGION, probe, handler=_handle, priority=100, pause_state="reconnecting")


async def _handle(watcher, rule, identity, first):
    started = watcher.now()
    attempts = 0
    next_click = started
    absent = 0
    last_absent = None
    result = first
    while not watcher.closed and not watcher.control.stopped:
        now = watcher.now()
        can_click = now < started + 20 and attempts < 3
        if now >= started + 20 or (attempts == 3 and now >= next_click):
            watcher.control.pause("waiting_manual_reconnect")
        if result.state == "absent":
            if result.frame_id != last_absent:
                absent += 1
                last_absent = result.frame_id
            if absent >= 2:
                log_event("status_observation.recovered", rule=rule.name, attempts=attempts,
                          paused_sec=round(now - started, 3))
                return
        else:
            absent = 0
            last_absent = None
        if (can_click and now >= next_click and result.state == "present"
                and result.client_center is not None and not watcher.control.in_flight):
            attempts += 1
            submitted = await watcher.confirm(rule, identity)
            next_click = watcher.now() + 5
            log_event("status_observation.confirm", rule=rule.name, attempt=attempts, submitted=submitted)
        await asyncio.sleep(.5)
        result = await watcher.sample(rule, identity)
