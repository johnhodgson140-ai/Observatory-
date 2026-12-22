"""Run in this folder with: uv run --with pytest pytest

There is no microphone in these tests. The program's own voice says the words, so they show that the
parts work together, not how well it hears you across a room.
"""

from collections.abc import Iterator
from pathlib import Path

import httpx
import jarvis_voice as jv
import numpy as np
import pytest

models = pytest.mark.skipif(
    any(not (jv.MODELS / name).exists() for name in jv.FILES), reason="models not downloaded"
)


def silence(seconds: float) -> jv.Sound:
    noise = np.random.default_rng(1).normal(0, 30, int(seconds * jv.RATE))
    return noise.astype(np.int16)


@pytest.fixture(scope="module")
def ears() -> jv.Ears:
    return jv.Ears()


@pytest.fixture(scope="module")
def mouth() -> jv.Mouth:
    return jv.Mouth()


def spoken(mouth: jv.Mouth, text: str) -> jv.Sound:
    sound, rate = mouth.say(text)
    at = np.arange(0, len(sound), rate / jv.RATE)
    return np.interp(at, np.arange(len(sound)), sound).astype(np.int16)


def run(ears: jv.Ears, *sounds: jv.Sound) -> tuple[list[str], list[str]]:
    whole = np.concatenate(sounds)
    asked: list[str] = []
    said: list[str] = []

    def frames() -> Iterator[jv.Sound]:
        for at in range(0, len(whole) - jv.FRAME, jv.FRAME):
            yield whole[at : at + jv.FRAME]

    def answer(question: str) -> str:
        asked.append(question)
        return "An answer."

    ears.forget()
    jv.converse(ears, frames(), answer, said.append, lambda: None)
    return asked, said


@models
def test_wakes_and_understands(ears: jv.Ears, mouth: jv.Mouth) -> None:
    turn = [silence(2), spoken(mouth, "Hey Jarvis!"), silence(0.8),
            spoken(mouth, "Were there any strong solar flares today?"), silence(2)]  # fmt: skip
    asked, said = run(ears, *turn, *turn)
    assert len(asked) == 2 and said == ["An answer."] * 2
    assert all("solar flares today" in question.lower() for question in asked)


@models
def test_other_talk_does_not_wake_it(ears: jv.Ears, mouth: jv.Mouth) -> None:
    talk = (
        "Hey, have you seen the news? The service was terrible. "
        "An M2.1 solar flare peaked at 20:41 UTC. Jupiter is high in the south tonight. "
        "There was a possible radio burst, but it is not confirmed."
    )
    assert run(ears, silence(1), spoken(mouth, talk), silence(3)) == ([], [])


@models
def test_no_question(ears: jv.Ears, mouth: jv.Mouth) -> None:
    asked, said = run(ears, silence(1), spoken(mouth, "Hey Jarvis!"), silence(8))
    assert asked == [] and said == ["I did not hear a question."]


@pytest.mark.parametrize(("reply", "words"), [
    ({"data": {"answer": "Yes.", "citations": []}}, "Yes."),
    ({"error": {"code": "jarvis_off", "message": "Jarvis is off."}}, "Jarvis is off."),
    ({"data": {}}, "The observatory engine gave a reply that I do not understand."),
    ([], "The observatory engine gave a reply that I do not understand."),
])  # fmt: skip
def test_only_says_what_the_engine_says(reply: object, words: str) -> None:
    transport = httpx.MockTransport(lambda _: httpx.Response(200, json=reply))
    assert jv.ask("http://127.0.0.1:1", "x", httpx.Client(transport=transport)) == words


def test_engine_is_off() -> None:
    assert "cannot reach" in jv.ask("http://127.0.0.1:1", "x")


def test_wrong_file_is_thrown_away(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    client = httpx.Client(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, content=b"x"))
    )
    monkeypatch.setattr(jv, "MODELS", tmp_path)
    monkeypatch.setattr(jv.httpx, "stream", client.stream)
    with pytest.raises(SystemExit, match="thrown away"):
        jv.download()
    assert not [p for p in tmp_path.rglob("*") if p.is_file()]


@models
def test_microphone_and_speaker(mouth: jv.Mouth, monkeypatch: pytest.MonkeyPatch) -> None:
    """The real listening loop, with a stand-in sound card that uses the second channel."""
    words = [silence(1), spoken(mouth, "Hey Jarvis!"), silence(0.8),
             spoken(mouth, "Is there a geomagnetic storm?"), silence(2)]  # fmt: skip
    sound = np.concatenate(words)
    played: list[int] = []

    class Card:
        def __init__(self, rate: int, block: int, device: object, **options: object) -> None:
            assert (rate, block, options["channels"], options["dtype"]) == (16000, 1280, 2, "int16")
            self.arrived = options["callback"]

        def __enter__(self) -> None:
            for at in range(0, len(sound) - jv.FRAME, jv.FRAME):
                part = sound[at : at + jv.FRAME]
                self.arrived(np.stack([part * 0, part], axis=1), jv.FRAME, None, None)

        def __exit__(self, *_: object) -> None: ...

        @staticmethod
        def play(data: jv.Sound, rate: int, device: object) -> None:
            played.append(len(data))

        @staticmethod
        def wait() -> None:
            if len(played) == 2:
                raise KeyboardInterrupt

        InputStream: object

    Card.InputStream = Card
    heard: list[str] = []
    monkeypatch.setattr(jv, "sound_card", lambda: Card)
    # The stand-in sends everything at once, so what waits in the queue is still the question.
    monkeypatch.setattr(jv.queue.Queue, "empty", lambda self: True)
    monkeypatch.setattr(jv, "ask", lambda engine, q: heard.append(q) or "No.")
    args = jv.argparse.Namespace(channel=2, microphone=None, speaker=None, engine="x")
    with pytest.raises(KeyboardInterrupt):
        jv.listen(args)
    assert len(heard) == 1 and "geomagnetic storm" in heard[0].lower()
