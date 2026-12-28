"""Her mood: moved by her cues and the user's words, fading to a baseline, shown as a note and a resting face."""

from __future__ import annotations

import time
from datetime import datetime

from fastapi.testclient import TestClient

from hikari_core.config import Config
from hikari_core.engines import Engines
from hikari_core.engines.mock import MockLLM, MockSTT, MockTTS
from hikari_core.mood import HALF_LIFE_S, MoodEngine, describe, nearest, sentiment
from hikari_core.protocol import PROTOCOL_VERSION, AvatarEmotion

NOON = datetime(2026, 12, 10, 12, 0).timestamp()
NIGHT = datetime(2026, 12, 10, 2, 0).timestamp()


class Clock:
    def __init__(self, t):
        self.t = t

    def __call__(self):
        return self.t


def engine(at=NOON):
    clock = Clock(at)
    return MoodEngine(clock=clock), clock


def test_starts_at_her_baseline_and_says_nothing_about_it():
    m, _ = engine()
    mood = m.get("mao")
    assert (mood.valence, mood.arousal) == (0.25, 0.4)
    assert m.note("mao") is None and m.resting("mao") is None


def test_night_baseline_is_sleepier_but_still_her_normal_self():
    m, _ = engine(NIGHT)
    assert m.get("mao").arousal == 0.2
    assert m.note("mao") is None  # measured from her baseline, not from neutral


def test_happy_replies_lift_her_mood_and_one_sad_line_barely_moves_it():
    m, _ = engine()
    for _ in range(4):
        m.felt("mao", "joy", 0.9)
    happy = m.get("mao")
    assert happy.valence > 0.5
    assert "cheerful" in m.note("mao") or "very happy" in m.note("mao")
    rest = m.resting("mao")
    assert rest["name"] in ("joy", "fun") and 0 < rest["intensity"] <= 0.35
    AvatarEmotion.model_validate(rest)
    m.felt("mao", "sorrow", 0.4)
    assert m.get("mao").valence > 0.4


def test_the_user_rubs_off_on_her_in_three_languages():
    for text in ("I'm so sad and lonely today", "aaj main bahut udaas hoon", "मैं बहुत उदास हूँ"):
        m, _ = engine()
        before = m.get("mao").valence
        assert m.heard("mao", text).valence < before, text
    m, _ = engine()
    assert m.heard("mao", "thank you, I love it!").valence > 0.25
    m, _ = engine()
    assert m.heard("mao", "what time is it").valence == 0.25  # nothing to feel


def test_sad_news_after_a_happy_streak_sobers_her():
    m, _ = engine()
    for _ in range(5):
        m.felt("mao", "joy", 1.0)
    assert m.resting("mao")["name"] in ("joy", "fun")
    before = m.get("mao").valence
    m.heard("mao", "I'm feeling really sad today, my best friend moved away.")
    assert m.get("mao").valence < before - 0.25
    assert m.resting("mao") is None  # no happy resting face right after sad news
    m.heard("mao", "main khush nahi hoon")  # negated happiness reads as unhappy
    assert m.user_down["mao"]


def test_mood_fades_back_to_baseline():
    m, clock = engine()
    for _ in range(5):
        m.felt("mao", "angry", 1.0)
    upset = m.get("mao").valence
    assert upset < -0.2
    clock.t += HALF_LIFE_S
    half = m.get("mao").valence
    assert abs((half - 0.25) - (upset - 0.25) / 2) < 0.01
    clock.t += 10 * HALF_LIFE_S
    assert abs(m.get("mao").valence - 0.25) < 0.01 and m.resting("mao") is None


def test_moods_are_per_character():
    m, _ = engine()
    m.felt("mao", "joy", 1.0)
    assert m.get("reze").valence == 0.25


def test_helpers():
    assert nearest(0.8, 0.65)[0] == "joy" and nearest(-0.7, 0.2)[0] == "sorrow"
    assert describe(0.7, 0.8) == "very happy, excited" and describe(-0.5, 0.1) == "upset, sleepy"
    assert sentiment("ok") is None and sentiment("yay!")[1] > sentiment("yay")[1]


# ---------- hub ----------


def env(type_, payload, **kw):
    return {"v": PROTOCOL_VERSION, "type": type_, "ts": time.time() * 1000, "payload": payload, **kw}


class Joyful(MockLLM):
    def __init__(self):
        super().__init__(reply="[joy:1] Yay, that's wonderful! [fun] I'm so happy for you!")
        self.requests = []

    async def stream(self, messages):
        self.requests.append(messages[-1]["content"])
        async for d in super().stream(messages):
            yield d


def test_hub_mood_colours_cues_notes_the_llm_and_rests_her_face(monkeypatch, assert_valid):
    import hikari_core.server as server
    from hikari_core.server import create_app

    monkeypatch.setattr(server, "REST_AFTER_S", 0.0)
    monkeypatch.setattr(server, "REST_EVERY_S", 0.05)
    llm = Joyful()
    app = create_app(
        Config(engines="mock", memory=False), engines=Engines(stt=MockSTT(), llm=llm, tts=MockTTS()), warmup=False
    )
    hub = app.state.hub
    hub.mood.clock = lambda: NOON
    hub.output_latency_s = 0.0
    frames = []
    with TestClient(app) as client, client.websocket_connect("/ws") as ws:
        ws.send_json(env("hello", {"role": "ui", "protocolVersion": PROTOCOL_VERSION}))
        ws.receive_json()
        for text in ("I got the job, thank you!", "We celebrate tonight!", "And tomorrow too!"):
            ws.send_json(env("text.in", {"text": text}))
            while (f := ws.receive_json())["type"] != "tts.end":
                frames.append(f)
        hub.sched_until = 0.0  # pretend the app finished playing
        deadline = time.time() + 3
        rest = None
        while time.time() < deadline:
            f = ws.receive_json()
            if f["type"] == "avatar.emotion" and "seq" not in f["payload"]:
                rest = f
                break
    cued = [f["payload"] for f in frames if f["type"] == "avatar.emotion"]
    assert cued and all("valence" in p and "arousal" in p for p in cued)
    assert cued[-1]["valence"] > cued[0]["valence"]  # her mood climbed during the conversation
    assert "Your mood right now" not in llm.requests[0] and "Your mood right now" in llm.requests[-1]
    assert rest is not None and rest["payload"]["name"] in ("joy", "fun") and rest["payload"]["intensity"] <= 0.35
    assert_valid([*frames, rest])


def test_infer_emotion_when_the_model_forgets_cues():
    from hikari_core.mood import infer_emotion

    assert infer_emotion("Congratulations, that's amazing!")[0] in ("joy", "fun")
    assert infer_emotion("I'm so sorry, that sounds lonely.")[0] == "sorrow"
    assert infer_emotion("Wait, are you kidding me?")[0] == "surprised"
    assert infer_emotion("The meeting is at five.") is None
    # the user is down: "Arre nahi!" is sympathy, not surprise
    assert infer_emotion("Arre nahi! Chalo break lete hain.", "aaj bahut thak gayi hoon") == ("sorrow", 0.4)


def test_contraction_and_existing_negations():
    from hikari_core.mood import infer_emotion

    for apos in ("'", "’"):
        assert infer_emotion(f"I don{apos}t love this")[0] in ("sorrow", "angry")
        assert infer_emotion(f"That isn{apos}t great")[0] in ("sorrow", "angry")
        assert infer_emotion(f"I don{apos}t hate you")[0] == "joy"
        assert infer_emotion(f"you aren{apos}t stupid")[0] == "joy"
        assert sentiment(f"I didn{apos}t enjoy it") is None
        assert sentiment(f"can{apos}t be happy")[0] < 0
        assert sentiment(f"won{apos}t be great")[0] < 0
    assert infer_emotion("not great") == ("sorrow", 0.5)
    assert sentiment("not happy")[0] < 0
    assert sentiment("khush nahi")[0] < 0
    assert sentiment("खुश नहीं")[0] < 0


def test_reply_without_cues_still_shows_an_emotion_and_no_emoji(assert_valid):
    from hikari_core.server import create_app

    llm = MockLLM(reply="Oh, congratulations, that's amazing! 🎉 Tell me more.")
    app = create_app(
        Config(engines="mock", memory=False), engines=Engines(stt=MockSTT(), llm=llm, tts=MockTTS()), warmup=False
    )
    frames = []
    with TestClient(app) as client, client.websocket_connect("/ws") as ws:
        ws.send_json(env("hello", {"role": "ui", "protocolVersion": PROTOCOL_VERSION}))
        ws.receive_json()
        ws.send_json(env("text.in", {"text": "I got the job"}))
        while (f := ws.receive_json())["type"] != "tts.end":
            frames.append(f)
    emotions = [f["payload"] for f in frames if f["type"] == "avatar.emotion"]
    assert len(emotions) == 1 and emotions[0]["name"] in ("joy", "fun") and emotions[0]["seq"] == 0
    said = "".join(f["payload"]["delta"] for f in frames if f["type"] == "llm.token")
    assert "🎉" not in said and "amazing!" in said
    assert all("🎉" not in f["payload"]["text"] for f in frames if f["type"] == "tts.chunk")
    assert_valid(frames)


def test_her_names_are_never_the_users():
    from hikari_core.memory.extract import Op, apply_ops, build_prompt, misnames_user
    from hikari_core.memory.store import MemoryStore
    from hikari_core.prompt import system_prompt

    assert '"Hiyori" and "Hikari" are your names, never the user\'s' in system_prompt("# Hiyori", "Hiyori")
    assert '"Hikari" is your name, never the user\'s' in system_prompt("", "Hikari")
    assert '"Hiyori" and "Hikari" are Hiyori\'s names' in build_prompt("Hiyori", [], [])
    assert misnames_user("The user's name is Hikari.", "Hiyori")
    assert not misnames_user("The user's name is Riya.", "Hiyori")
    store = MemoryStore()
    ops = [Op("add", "The user's name is Hikari."), Op("add", "The user's name is Riya.")]
    done = apply_ops(store, "hiyori", ops, name="Hiyori")
    assert [m.text for m in store.query()[0]] == ["The user's name is Riya."] and len(done) == 1
