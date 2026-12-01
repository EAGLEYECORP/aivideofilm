Files copied to `/opt/` in the GPU image:

- `lipsync/run.py` — wrapper around your audio-driven lip-sync model (MuseTalk or LatentSync)
  accepting `--video --audio --out`. Check each model's license before commercial use.
- `assets/driving_talking_neutral.mp4` — a licensed 10–20 s "neutral presenter talking" clip
  used by LivePortrait as the driving video (head motion, blinks).

Neither is committed: both depend on licensing choices you need to make.
