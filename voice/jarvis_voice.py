"""Talk to Jarvis: say "Hey Jarvis", then your question.

A separate program. All it knows about the engine is its published API, and it opens no port.
The wake phrase, speech recognition and voice all run on this computer's processor, not its
graphics card. Sound is never saved and never leaves the computer. The words of your question go to
the engine, which passes them to ChatGPT.

    uv run jarvis_voice.py --download     fetch the models, once (205 MB)
    uv run jarvis_voice.py --list         show the microphones and speakers
    uv run jarvis_voice.py                listen
"""

import argparse
import hashlib
import queue
import sys
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import httpx
import numpy as np

MODELS = Path(__file__).parent / "models"
RATE = 16_000
FRAME = 1_280  # 80 ms, which is what openWakeWord expects
SURE = 0.5  # its own suggested level
QUIET_FRAMES = 13  # about a second of silence ends the question
START_FRAMES = 60  # give up if nothing is said for about 5 seconds
LONGEST_FRAMES = 190  # about 15 seconds

_WAKE = "https://github.com/dscripka/openWakeWord/releases/download/v0.5.1/"
_WHISPER = (
    "https://huggingface.co/Systran/faster-whisper-base.en/resolve/"
    "3d3d5dee26484f91867d81cb899cfcf72b96be6c/"
)
_PIPER = (
    "https://huggingface.co/rhasspy/piper-voices/resolve/"
    "97f2183611472245675bc257b5849a85ad0e853e/en/en_GB/cori/medium/"
)
# Where each file is saved, where it comes from, and what it must be, to the last byte.
FILES = {
    "hey_jarvis_v0.1.onnx": (
        _WAKE, "94a13cfe60075b132f6a472e7e462e8123ee70861bc3fb58434a73712ee0d2cb"),
    "melspectrogram.onnx": (
        _WAKE, "ba2b0e0f8b7b875369a2c89cb13360ff53bac436f2895cced9f479fa65eb176f"),
    "embedding_model.onnx": (
        _WAKE, "70d164290c1d095d1d4ee149bc5e00543250a7316b59f31d056cff7bd3075c1f"),
    "whisper/config.json": (
        _WHISPER, "f3bc3821e9fc76a27bae538e11ae5b677dcdd352b4600429ce7951d398569aeb"),
    "whisper/model.bin": (
        _WHISPER, "2a166925539a16005f14ff328359f9b9adb9dc4fb631bb3b227526862e93e2ef"),
    "whisper/tokenizer.json": (
        _WHISPER, "929c5252409436dce1b38a75d1abbcb5e132d170d8e324e4e04ed915fa2d22df"),
    "whisper/vocabulary.txt": (
        _WHISPER, "ff77588746d3a2595d32ab5b69ffd7b95ce2441ac57533cb66fc3eb575a115cf"),
    "en_GB-cori-medium.onnx": (
        _PIPER, "2e0a55e140de672aa19b182602b407607bd2e6c35fc6020c0b1516053c02e995"),
    "en_GB-cori-medium.onnx.json": (
        _PIPER, "7204f5ead17759278419129290e51ebb414f09f7ac6cd0e567532592956bbbac"),
}  # fmt: skip
LARGEST = 160_000_000

Sound = np.ndarray[Any, np.dtype[np.int16]]


def download() -> None:
    for name, (base, digest) in FILES.items():
        target = MODELS / name
        if target.exists():
            continue
        print(f"Fetching {name}")
        target.parent.mkdir(parents=True, exist_ok=True)
        part = target.with_name(target.name + ".part")
        seen, size = hashlib.sha256(), 0
        url = base + target.name
        with (
            httpx.stream("GET", url, follow_redirects=True, timeout=60) as reply,
            part.open("wb") as out,
        ):
            reply.raise_for_status()
            for block in reply.iter_bytes():
                size += len(block)
                if size > LARGEST:
                    break
                seen.update(block)
                out.write(block)
        if seen.hexdigest() != digest:
            part.unlink()
            sys.exit(f"{name} is not the file that was tested, so it was thrown away.")
        part.replace(target)
    print("All models are ready.")


class Ears:
    """Waits for the wake phrase, then returns the words that follow it."""

    def __init__(self) -> None:
        from faster_whisper import WhisperModel
        from openwakeword.model import Model
        from pysilero_vad import SileroVoiceActivityDetector

        self.wake = Model(
            wakeword_models=[str(MODELS / "hey_jarvis_v0.1.onnx")],
            inference_framework="onnx",
            melspec_model_path=str(MODELS / "melspectrogram.onnx"),
            embedding_model_path=str(MODELS / "embedding_model.onnx"),
        )
        self.voice = SileroVoiceActivityDetector()
        self.words = WhisperModel(
            str(MODELS / "whisper"), device="cpu", compute_type="int8", local_files_only=True
        )

    def called(self, frame: Sound) -> bool:
        if max(self.wake.predict(frame).values()) < SURE:
            return False
        self.wake.reset()
        return True

    def forget(self) -> None:
        """Clears what it has heard, so an answer spoken aloud cannot wake it."""
        self.wake.reset()
        for _ in range(20):
            self.wake.predict(np.zeros(FRAME, np.int16))

    def question(self, frames: Iterator[Sound]) -> str:
        self.voice.reset()
        kept: list[Sound] = []
        spoken, quiet = False, 0
        rest = np.zeros(0, np.int16)
        step = self.voice.chunk_samples()
        for frame in frames:
            kept.append(frame)
            rest = np.concatenate([rest, frame])
            talking = False
            while len(rest) >= step:
                chance = self.voice.process_chunk(rest[:step].astype("<i2").tobytes())
                talking, rest = talking or chance > 0.5, rest[step:]
            quiet = 0 if talking else quiet + 1
            spoken = spoken or talking
            if (spoken and quiet >= QUIET_FRAMES) or len(kept) >= LONGEST_FRAMES:
                break
            if not spoken and len(kept) >= START_FRAMES:
                break
        if not spoken:
            return ""
        sound = np.concatenate(kept).astype(np.float32) / 32768
        parts, _ = self.words.transcribe(sound, language="en", beam_size=5, vad_filter=True)
        return " ".join(part.text.strip() for part in parts).strip()


class Mouth:
    def __init__(self) -> None:
        from piper_tts import PiperVoice

        self.voice = PiperVoice.load(MODELS / "en_GB-cori-medium.onnx")

    def say(self, text: str) -> tuple[Sound, int]:
        parts = [chunk.audio_int16_array for chunk in self.voice.synthesize(text)]
        rate = self.voice.config.sample_rate
        return (np.concatenate(parts) if parts else np.zeros(0, np.int16)), rate


def ask(engine: str, question: str, client: httpx.Client | None = None) -> str:
    """What to say aloud. Only ever the engine's own words, or a plain problem."""
    caller = client or httpx.Client()
    try:
        address = f"{engine}/api/v1/jarvis/ask"
        reply = caller.post(address, json={"question": question[:500]}, timeout=700).json()
        if "error" in reply:
            return str(reply["error"]["message"])
        data = reply["data"]
        for cited in data["citations"]:
            print("   ", cited["title"], "|", cited["status"] or "", "|", cited["url"] or "")
        return str(data["answer"])
    except httpx.HTTPError:
        return "I cannot reach the observatory engine. Is it running?"
    except (ValueError, KeyError, TypeError):
        return "The observatory engine gave a reply that I do not understand."


def converse(
    ears: Ears,
    frames: Iterator[Sound],
    answer: Callable[[str], str],
    speak: Callable[[str], None],
    ready: Callable[[], None],
) -> None:
    """Runs until the sound ends."""
    for frame in frames:
        if not ears.called(frame):
            continue
        ready()
        heard = ears.question(frames)
        if heard:
            print("You:", heard)
            text = answer(heard)
            print("Jarvis:", text)
            speak(text)
        else:
            speak("I did not hear a question.")
        ears.forget()


def sound_card() -> Any:
    try:
        import sounddevice
    except OSError:
        sys.exit("The sound library is missing. On Ubuntu: sudo apt install libportaudio2")
    return sounddevice


def listen(args: argparse.Namespace) -> None:
    sd = sound_card()
    ears, mouth = Ears(), Mouth()
    sounds: queue.Queue[Sound] = queue.Queue(maxsize=250)  # 20 seconds

    def arrived(data: Sound, _count: int, _time: Any, _status: Any) -> None:
        if not sounds.full():
            sounds.put_nowait(data[:, args.channel - 1].copy())

    def frames() -> Iterator[Sound]:
        while True:
            yield sounds.get()

    def empty() -> None:
        while not sounds.empty():
            sounds.get_nowait()

    def play(sound: Sound, rate: int) -> None:
        sd.play(sound, rate, device=args.speaker)
        sd.wait()
        empty()  # whatever the microphone heard meanwhile was this program

    def beep() -> None:
        wave = 6_000 * np.sin(2 * np.pi * 880 * np.arange(int(0.12 * RATE)) / RATE)
        play(wave.astype(np.int16), RATE)

    with sd.InputStream(
        RATE, FRAME, args.microphone, channels=args.channel, dtype="int16", callback=arrived
    ):
        print('Listening. Say "Hey Jarvis", wait for the beep, then ask. Ctrl+C stops.')
        converse(ears, frames(), lambda q: ask(args.engine, q), lambda t: play(*mouth.say(t)), beep)


def device(text: str) -> int | str:
    return int(text) if text.isdigit() else text


def main() -> None:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    parser.add_argument("--download", action="store_true", help="fetch the models, then stop")
    parser.add_argument("--list", action="store_true", help="show microphones and speakers")
    parser.add_argument("--microphone", type=device, help="its number, or part of its name")
    parser.add_argument("--speaker", type=device, help="its number, or part of its name")
    parser.add_argument("--channel", type=int, default=1, help="which microphone channel, from 1")
    parser.add_argument("--engine", default="http://127.0.0.1:8787")
    args = parser.parse_args()
    if args.download:
        return download()
    if args.list:
        return print(sound_card().query_devices())
    if args.channel < 1:
        sys.exit("Channels are counted from 1.")
    if any(not (MODELS / name).exists() for name in FILES):
        sys.exit("The models are missing. Run: uv run jarvis_voice.py --download")
    try:
        listen(args)
    except KeyboardInterrupt:
        print("Stopped.")
    except ValueError as exc:  # no such microphone, or more than one with that name
        sys.exit(f"{exc}. Run with --list to see them.")


if __name__ == "__main__":
    main()
