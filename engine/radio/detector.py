"""FlareSense, the burst detector. The engine runs this file as a separate program.

    python -m engine.radio.detector MODEL_FILE < list of files, one JSON object on each line

It has no network code, and gets no keys. If it crashes, the engine carries on without it.

The method follows the example published with the model (MIT licence):
https://huggingface.co/i4ds/flaresense-v2
"""

import json
import math
import sys
from pathlib import Path
from typing import Any

from engine.radio.spectrum import Spectrum, read_spectrum

SIZE = (128, 512)  # frequencies, times
TEMPERATURE = 0.4974  # the authors' correction, which turns the raw output into a probability


def prepare(spectrum: Spectrum) -> Any:
    """The same steps as in training: remove the background, resize, scale to 0..1."""
    import torch

    data = torch.from_numpy(spectrum.data.astype("float32"))
    data = data - data.median(dim=1, keepdim=True).values
    data = torch.nn.functional.interpolate(
        data[None, None], size=SIZE, mode="bilinear", align_corners=False, antialias=True
    )
    low, high = data.min(), data.max()
    if high <= low:
        raise ValueError("the picture is blank")
    return ((data - low) / (high - low)).expand(1, 3, *SIZE)


def load(path: Path) -> Any:
    import torch
    from torchvision.models import resnet34

    # weights_only refuses anything but plain numbers, so the file cannot run code.
    saved = torch.load(path, weights_only=True, map_location="cpu")
    weights = {
        name.replace("_orig_mod.", "").removeprefix("resnet."): value
        for name, value in saved.get("state_dict", saved).items()
    }
    model = resnet34(weights=None, num_classes=1)
    model.load_state_dict(weights)  # strict: every weight must fit
    return model.eval()


def main() -> None:
    import torch

    torch.set_num_threads(max(1, torch.get_num_threads() // 2))  # leave room for other work
    model = load(Path(sys.argv[1]))
    for line in sys.stdin:
        job = json.loads(line)
        answer: dict[str, Any] = {"id": job["id"]}
        try:
            spectrum = read_spectrum(job["name"], Path(job["path"]).read_bytes())
            with torch.inference_mode():
                output = float(model(prepare(spectrum)).item())
            answer["score"] = round(1 / (1 + math.exp(-output / TEMPERATURE)), 4)
        except (ValueError, OSError, OverflowError) as exc:
            answer["error"] = str(exc)[:200]
        print(json.dumps(answer), flush=True)


if __name__ == "__main__":
    main()
