# How well does the burst detector do?

FlareSense was compared with e-CALLISTO's published burst list on 17 days in a row, 1 to 17 December 2026.
The list has no bursts at all on five of them: 1, 14, 15, 16 and 17 December. The threshold (0.426) and the
receivers were fixed beforehand, using other days. FlareSense was trained on data up to May 2024, so it
had not seen these days.

| | Glasgow 01 | Australia-ASSA 63 | Both |
|---|---|---|---|
| Daytime files of 15 minutes | 462 | 858 | 1320 |
| Bursts listed for that station | 2 | 24 | 26 |
| **Found** | 2 | 17 | **19 (73%)** |
| **Missed** | 0 | 7 | **7** |
| Files marked as a burst | 7 | 30 | 37 |
| of which in the list | 2 | 17 | 19 (51%) |
| **of which not in the list** | 5 | 13 | **18** |

The paper reports 73% found, and 93% of detections correct. The first figure matches here. By the list, the
second does not: only about half were in it.

## What the 18 that are not in the list look like

They were all looked at by an AI, not by a radio astronomer, so treat this as an opinion.

- **Australia, 13:** most look like real bursts. They show the usual shape, a streak that slides down in
  frequency within seconds. The clearest is 1 December at 07:23, on a day listed as quiet. The one on
  3 December at 20:00 is too faint to tell. The list only takes bursts that several stations saw, so
  it leaves out weak ones.
- **Glasgow, 5:** three (4, 9 and 14 December) look like radio interference near the station: straight up
  and down, with sharp edges and no slide. Two (3 and 17 December) are too faint to tell.

So a detection in Australia is fairly trustworthy, and **one in Glasgow is more likely to be interference
than a burst**, unless the list confirms it. With only 2 listed bursts, the Glasgow figures are rough.

## Missed

All seven are in Australia, type III: 3 December 00:13 and 04:11, 6 December 00:25, 00:33 and 00:46, and
11 December 00:13 and 01:14. Five have the lowest intensity (1 of 3) and two have 2. The picture below
shows that even a clear but very short one can be missed.

## Quiet days

On the five days with nothing listed there were five detections: three in Australia that look real
(1 December 06:15 and 07:23, 17 December 03:51) and two in Glasgow (14 and 17 December).

## A higher threshold

At 0.5, one more burst is missed (18 of 26 found) and 13 detections are not in the list instead of 18.
Change `minimum_radio_score` in `config.toml` to try it.

## Examples

**Found**, and in the list: 9 December, 04:41

![Several bright streaks at 04:41 to 04:42](docs/radio_check/found.png)

**Missed**: 3 December, 00:13

![One thin streak at 00:13](docs/radio_check/missed.png)

**Not in the list, but looks real**: 1 December, 07:23

![A group of streaks at 07:23](docs/radio_check/not_listed.png)

**Probably a false alarm**: Glasgow, 9 December

![Upright bars with sharp edges](docs/radio_check/false_alarm.png)

Pictures: made from e-CALLISTO data, Institute for Data Science FHNW Brugg/Windisch, Switzerland.

## Run it again

This downloads about 280 MB, so it takes 10 to 20 minutes the first time. It needs the detector installed,
and the engine started once to fetch the model.

```
uv run python scripts/check_radio.py 2026-12-01 2026-12-17 GLASGOW_01 Australia-ASSA_63
```

A burst counts as found if a file covering its listed time (give or take a minute) scored at or above the
threshold, at a station the list names for it.
