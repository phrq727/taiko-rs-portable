# taiko.rs Portable

PSP homebrew adaptation of [taiko.rs](https://github.com/taiko-rs/taiko-rs). Made for PSP and tested in PPSSPP. Version 1.0.0.

![taiko.rs Portable preview](preview.png)

Play taiko charts with modifiers, practice start points, local scores and replays. Includes three skins. Charts are not included.

## Run

Open `TAIKORS/EBOOT.PBP` in PPSSPP, or copy `TAIKORS` to `PSP/GAME/` on PSP.

## Import charts

Windows: install Python 3.10+ and FFmpeg, then run `Import.cmd` with `.osz`, `.rsz`, `.olz`, `.osu`, `.tja`, or `.tko` files. Charts are written to `TAIKORS/Songs`.

Supports osu!taiko and basic TJA charts. No online play, chart downloader, osu!standard conversion, or background video.
