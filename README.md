<p align="center">
  <img src="docs/readme/hero.webp" alt="Raven Analog G3: analog FPV inside your DJI Goggles 3" width="100%">
</p>

<p align="center">
  <a href="#-install"><img src="https://img.shields.io/badge/Goggles_3-01.00.1600-ed0101?style=for-the-badge" alt="Goggles 3 firmware 01.00.1600"></a>
  <a href="https://github.com/raven-analog/raven-webflasher"><img src="https://img.shields.io/badge/Install-web_flasher-13181e?style=for-the-badge" alt="Install with the web flasher"></a>
  <a href="https://discord.gg/dETRDc6Jw2"><img src="https://img.shields.io/badge/Discord-join-5865F2?style=for-the-badge&logo=discord&logoColor=white" alt="Join the Raven Discord"></a>
  <a href="NOTICE"><img src="https://img.shields.io/badge/License-AGPL--3.0-13181e?style=for-the-badge" alt="AGPL-3.0-or-later"></a>
</p>

<p align="center">
  <b>5.8 GHz analog on the receiver already in your goggles.</b><br>
  Open <b>ANALOG</b> in <i>Select Aircraft</i>, press <b>5D</b> for the menu. That's it.
</p>

<br>

## ✦ QuadFusion

All four antennas are combined **coherently** on the radio chip, not switched. The goggles decode
the picture in fixed-point NEON and put it straight on the video layer under the DJI OSD.

<p align="center">
  <img src="docs/readme/pipeline.png" alt="Raven pipeline: four antennas, QuadFusion on the Sparrow2, CVBS decode on the goggles, VIDEO0 and the OLED" width="720">
</p>

## ✦ On the goggles

| Quick menu | Band scan |
| :---: | :---: |
| <img src="docs/readme/menu.webp" alt="Quick menu"> | <img src="docs/readme/scan.webp" alt="Scan result with spectrum"> |
| **Channel grid** | **Receiver · Auto / 4:3 / 16:9** |
| <img src="docs/readme/grid.webp" alt="Channel grid of all bands"> | <img src="docs/readme/receiver.webp" alt="Receiver settings"> |

<p align="center"><sub>Rendered with Raven's own UI code (<a href="docs/readme/render.py">docs/readme/render.py</a>) · <a href="docs/ui/raven/README.md">more screens</a></sub></p>

## ✦ Install

Plug the goggles into a computer, open the **[web flasher](https://github.com/raven-analog/raven-webflasher)**
in Chrome or Edge, connect, and **Try in RAM** (gone after a reboot) or **Install** (starts at every
power-on). Raven brings its own small runtime ([`standalone/`](standalone/README.md)): no mod loader
needed, and the only thing it adds to DJI's menus is **ANALOG** in *Select Aircraft*.

- Use the web flasher on stock goggles. It refuses to install alongside another mod loader.
- Already running TinkerGlass on Goggles 3 firmware 01.00.1600? Use the separate
  [Raven Analog mod build](tinkerglass/README.md) (alpha, host-tested). **Install only one
  analog mod at a time.** Deselect Analog FPV before selecting Raven Analog.
- **Don't upgrade or downgrade the DJI firmware** while Raven is on the goggles: Raven only works on
  01.00.1600, and after a firmware change it no longer starts (the goggles start stock).
- **Remove:** flasher → connect → **Remove RAVEN**, then restart the goggles once. For one flight
  without Raven: exit to digital in the Raven menu, or hold BACK while powering on.

Deep dive: **[How QuadFusion works](docs/CP-FUSION.md)** · questions and flight reports: **[Discord](https://discord.gg/dETRDc6Jw2)**

Goggles N3 (`zv300`) is **not a supported target yet** (**bring-up**): stock firmware clocks only two RXDFE chains (`RXDFE2/3`), the N3 loader patch enables all four (`RXDFE0..3`), and a live four-chain 60 FPS `VIDEO0` bring-up was verified on 2026-12-17; the on-goggles install path is still unverified. Details are in **[N3 port notes](docs/N3-PORT.md)**.

## ✦ For developers: try on tinkerglass

```sh
git clone https://github.com/raven-analog/raven.git && cd raven/host
pip install ziglang
python -m raven_analog.tryout doctor
python -m raven_analog.tryout go F4
```

A RAM try of this checkout on top of a tinkerglass install: nothing is written to `/system`, a
reboot puts everything back. Guide: **[Try Raven on tinkerglass](docs/TRY-ON-TINKERGLASS.md)**.

<br>

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/readme/logo-dark.png">
    <img src="docs/readme/logo-light.png" alt="Raven" width="180">
  </picture><br>
  <sub>AGPL-3.0-or-later · runtime derived from <a href="https://github.com/tinkerglass-org/tinkerglass">tinkerglass</a> · credits in <a href="NOTICE">NOTICE</a> · background photo by michasager on Pixabay, free for use under the Pixabay Content License</sub>
</p>
