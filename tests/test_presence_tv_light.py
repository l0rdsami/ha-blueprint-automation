import asyncio
import shutil
from datetime import timedelta
from pathlib import Path

import pytest
from homeassistant.core import Context
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import (
    async_fire_time_changed,
    async_mock_service,
)

BLUEPRINT = Path(__file__).parent.parent / "presence_tv_light.yaml"
ROOM, COUCH = "binary_sensor.room", "binary_sensor.couch"
ROOM_COUNT, COUCH_COUNT = "sensor.room_count", "sensor.couch_count"
TV, LIGHT = "media_player.tv", "light.lamp"
COUNTS = {"couch_count_sensor": COUCH_COUNT, "room_count_sensor": ROOM_COUNT}


class Room:
    def __init__(self, hass, freezer):
        self.hass, self.freezer = hass, freezer
        self.scenes = async_mock_service(hass, "scene", "turn_on")
        self.pauses = async_mock_service(hass, "media_player", "media_pause")
        self.plays = async_mock_service(hass, "media_player", "media_play")
        self.offs = async_mock_service(hass, "light", "turn_off")

    async def start(self, **inputs):
        folder = Path(self.hass.config.path("blueprints/automation/test"))
        folder.mkdir(parents=True)
        shutil.copy(BLUEPRINT, folder)
        for scene in ("dim", "day", "night", "tv"):
            self.hass.states.async_set(f"scene.{scene}", "x", {"entity_id": [LIGHT]})
        self.hass.states.async_set(LIGHT, "on")
        self.people(couch=2, room=2)
        self.hass.states.async_set(TV, "playing")
        assert await async_setup_component(self.hass, "automation", {"automation": {
            "alias": "t",
            "use_blueprint": {"path": "test/presence_tv_light.yaml", "input": {
                "presence_sensors": [ROOM], "couch_sensor": COUCH, "tv_entity": TV,
                "dim_scene": "scene.dim", "bright_day_scene": "scene.day",
                "bright_night_scene": "scene.night", "tv_scene": "scene.tv",
                "ramp_up_wait": 10, "off_wait": 60, **inputs}}}})
        await self.hass.async_block_till_done()
        assert self.hass.states.get("automation.t").state == "on"
        await self.wait(120)
        self.scenes.clear()

    async def settle(self):
        for _ in range(40):
            await asyncio.sleep(0)

    def people(self, couch, room):
        self.hass.states.async_set(COUCH_COUNT, str(float(couch)))
        self.hass.states.async_set(COUCH, "on" if couch else "off")
        self.hass.states.async_set(ROOM, "on" if room else "off")
        self.hass.states.async_set(ROOM_COUNT, str(float(room)))

    async def wait(self, seconds):
        for _ in range(seconds):
            self.freezer.tick(timedelta(seconds=1))
            async_fire_time_changed(self.hass)
            await self.settle()
            if self.pauses and self.hass.states.get(TV).state == "playing" and len(self.pauses) > len(self.plays):
                self.hass.states.async_set(TV, "paused")
            if self.plays and self.hass.states.get(TV).state == "paused" and len(self.plays) >= len(self.pauses):
                self.hass.states.async_set(TV, "playing")
            await self.settle()

    async def move(self, couch, room, seconds):
        self.people(couch, room)
        await self.wait(seconds)

    def last_scene(self):
        return self.scenes[-1].data["entity_id"][0]


@pytest.fixture
async def room(hass, freezer, tmp_path):
    hass.config.config_dir = str(tmp_path)
    freezer.move_to("2026-12-29 20:00:00+00:00")
    r = Room(hass, freezer)
    yield r
    await hass.services.async_call("automation", "turn_off", {"entity_id": "all"}, blocking=True)


async def test_default_couch_wait_is_two_seconds(room):
    await room.start()
    await room.move(0, 2, 4)
    assert len(room.pauses) == 1
    assert room.last_scene() in ("scene.day", "scene.night")


async def test_defaults_ignore_counts_and_never_resume(room):
    await room.start()
    await room.move(1, 2, 60)
    assert not room.pauses
    await room.move(0, 2, 10)
    await room.move(2, 2, 60)
    assert len(room.pauses) == 1 and not room.plays


async def test_couch_dropout_shorter_than_wait_is_ignored(room):
    await room.start(couch_wait=30)
    await room.move(0, 2, 25)
    await room.move(2, 2, 60)
    assert not room.pauses and not room.scenes


async def test_couch_empty_longer_than_wait_pauses(room):
    await room.start(couch_wait=30)
    await room.move(0, 2, 28)
    assert not room.pauses
    await room.wait(5)
    assert len(room.pauses) == 1


async def test_one_person_getting_up_pauses(room):
    await room.start(couch_wait=30, **COUNTS)
    await room.move(1, 2, 5)
    assert len(room.pauses) == 1


async def test_lost_person_does_not_pause(room):
    await room.start(couch_wait=30, **COUNTS)
    room.hass.states.async_set(COUCH_COUNT, "1.0")
    await room.wait(1)
    await room.move(1, 1, 120)
    assert not room.pauses


async def test_brief_stand_up_does_not_pause(room):
    await room.start(couch_wait=30, person_left_wait=5, **COUNTS)
    await room.move(1, 2, 3)
    await room.move(2, 2, 60)
    assert not room.pauses


@pytest.mark.parametrize("state", ["unknown", "unavailable"])
async def test_count_becoming_unavailable_does_not_pause(room, state):
    await room.start(**COUNTS)
    room.hass.states.async_set(COUCH_COUNT, state)
    await room.wait(10)
    room.hass.states.async_set(COUCH_COUNT, "1.0")
    await room.wait(10)
    assert not room.pauses


async def test_person_returning_resumes(room):
    await room.start(couch_wait=30, resume_window=600, **COUNTS)
    await room.move(1, 2, 20)
    await room.move(1, 1, 120)
    await room.move(1, 2, 5)
    assert not room.plays
    await room.move(2, 2, 10)
    assert len(room.plays) == 1 and room.last_scene() == "scene.tv"


async def test_couch_refilled_resumes(room):
    await room.start(couch_wait=30, resume_window=600)
    await room.move(0, 2, 60)
    assert len(room.pauses) == 1
    await room.move(1, 2, 10)
    assert len(room.plays) == 1 and room.last_scene() == "scene.tv"


async def test_whole_room_dropout_resumes_when_couch_reports_first(room):
    await room.start(couch_wait=30, resume_window=600)
    await room.move(0, 0, 20)
    assert len(room.pauses) == 1
    room.hass.states.async_set(COUCH, "on")
    await room.settle()
    await room.move(1, 1, 10)
    assert len(room.plays) == 1 and room.last_scene() == "scene.tv"


async def test_returning_after_window_does_not_resume(room):
    await room.start(couch_wait=30, resume_window=60)
    await room.move(0, 2, 120)
    await room.move(1, 2, 30)
    assert len(room.pauses) == 1 and not room.plays


async def test_manual_pause_before_leaving_stays_paused(room):
    await room.start(couch_wait=30, resume_window=600, **COUNTS)
    room.hass.states.async_set(TV, "paused")
    await room.wait(10)
    await room.move(1, 2, 20)
    await room.move(2, 2, 20)
    await room.move(0, 2, 60)
    await room.move(2, 2, 20)
    assert not room.plays


async def test_pause_from_ha_while_away_stays_paused(room, hass_admin_user):
    await room.start(couch_wait=30, resume_window=600)
    await room.move(0, 2, 20)
    room.hass.states.async_set(TV, "paused", context=Context(user_id=hass_admin_user.id))
    await room.wait(30)
    await room.move(2, 2, 20)
    assert not room.plays


async def test_late_pause_while_away_stays_paused(room):
    await room.start(couch_wait=5, resume_window=600)
    await room.move(0, 2, 10)
    room.hass.states.async_set(TV, "playing")
    room.plays.append(None)
    await room.wait(60)
    room.hass.states.async_set(TV, "paused")
    await room.wait(10)
    await room.move(2, 2, 20)
    assert room.plays == [None]


async def test_tv_turned_off_while_away_is_not_resumed(room):
    await room.start(couch_wait=30, resume_window=600)
    await room.move(0, 2, 40)
    room.hass.states.async_set(TV, "off")
    await room.move(2, 2, 20)
    assert not room.plays


async def test_empty_room_still_pauses_after_two_seconds(room):
    await room.start(couch_wait=30, resume_window=600, **COUNTS)
    await room.move(0, 0, 4)
    assert len(room.pauses) == 1 and room.last_scene() == "scene.dim"
    await room.wait(80)
    assert room.offs
