# Samsung Soundbar **Local** – Home Assistant Integration

> **Local IP control for 2024-line Samsung Wi-Fi soundbars**
> HW-Q990D · HW-Q800D · HW-QS730D · HW-S800D · HW-S801D · HW-S700D · HW-S60D · HW-S61D · HW-LS60D

Fork of [ZtF/hass-samsung-soundbar-local](https://github.com/ZtF/hass-samsung-soundbar-local), reworked in 2.0 (see [What changed in 2.0](#what-changed-in-20)).

---

## What is it?

`soundbar_local` talks **directly** to your 2024 Samsung soundbar over the LAN (HTTPS on TCP 1516, the JSON-RPC API used by the SmartThings app).
No cloud, no SmartThings integration in Home Assistant: everything stays on your network.

| Entity | What it does |
|--------|--------------|
| Media player | power on/off, volume set/step/mute, input, sound mode; the current codec as an attribute; title, artist and album over Wi-Fi ([optional](#track-info-and-sound-settings-optional)) |
| Buttons | subwoofer level up / down |
| Volume (number) | the volume as a 0–100 slider, readable and settable in standby too |

The bar answers in standby too, so the media player shows **off** when the bar is off and **unavailable** only when it cannot be reached. Home Assistant hides a media player's volume while it is off; the Volume entity keeps showing it, and the bar accepts a new volume in standby.

Inputs: TV (eARC), TV (ARC), HDMI 1, HDMI 2, Optical, Bluetooth, Wi-Fi. **Configure** on the integration chooses which of them the input list offers and gives HDMI 1 and HDMI 2 a name of your own (e.g. the console plugged in there). While a phone streams to the bar with AirPlay the input shows as **AirPlay**; it is not in the input list, because it cannot be selected from Home Assistant.
Sound modes: Adaptive, Standard, Surround, Game, Movie, Music, Clear Voice, DTS Virtual:X. Models whose real list is known only show those: the HW-Q990D applies Adaptive, Standard, Surround and Game (it refuses Movie and Clear Voice and ignores Music, DTS Virtual:X and Night). Dolby Atmos is not a mode: the bar decodes it on its own, and the `codec` attribute shows what it receives (`MAT_PCM_ATMOS` for Atmos over eARC, `MAT_PCM` for multichannel without Atmos and while paused).

---

## Requirements

* Home Assistant 2025.4 or newer
* The soundbar added to the **SmartThings app**, connected to Wi-Fi, with **"IP control" enabled** in its settings
* Home Assistant must reach the bar on TCP 1516 (allow it in your firewall if the bar lives on an IoT VLAN)

---

## Installation

### HACS

1. HACS → ⋮ → **Custom repositories** → add `https://github.com/fedem95/hass-samsung-soundbar-local`, category **Integration**.
2. Install **Samsung Soundbar Local** and restart Home Assistant.

### Manual

Copy `custom_components/soundbar_local` into `<config>/custom_components/` and restart Home Assistant.

### Setup

**Settings → Devices & Services → + Add Integration → Samsung Soundbar Local**, enter the soundbar's IP address.
The flow checks that the bar answers before creating the entry.

Upgrading from the original integration keeps your entities: domain and unique ids are unchanged.

### Track info and sound settings (optional)

The API on port 1516 says nothing about the track. The bar has a second local channel that does (OCF: CoAP over DTLS, on UDP), and it opens only with the pre-shared key SmartThings created when the bar was added. With that key the media player shows title, artist and album of what plays over Wi-Fi and gets play/pause and skip, and these entities appear: night mode, voice amplifier, subwoofer level, bass, treble and the level of each speaker pair. A setting is unavailable while the bar is off or the speaker is detached. Tried with AirPlay on a HW-Q990D; AirPlay gives the bar no artwork and no duration.

1. Get the owner identity (a UUID) and the key of the soundbar. LocalThings documents how, for example from a local encrypted iPhone backup: [credential acquisition](https://github.com/mbillow/localthings/blob/main/docs/credential-acquisition.md).
2. Enter them under **Configure** on the integration. They stay in Home Assistant's own storage. Treat the key like a password.

The bar picks a new UDP port every time it is powered up, so the first time, and after a power cut, the integration looks for it when the bar is on: about a minute, one small packet per port from 32768 to 60999. Home Assistant must be allowed to reach the bar on those UDP ports. The port is then remembered.

**Cover** (off by default): with *Look up the cover* on, the integration searches each new track by artist and title in Apple's public iTunes search and shows the cover it finds, or none when artist and title do not both match. Artist and title leave your network for this; no account is needed. Home Assistant downloads the picture and serves it to your devices.

---

## What changed in 2.3

* **Night mode, voice amplifier, subwoofer, tone and speaker levels**, play/pause and skip, with the same key as the track info. The channel now stays open while the bar is on.
* 2.3.1: a HW-Q990D copies the bass level to the subwoofer when the bass changes; the integration puts the subwoofer back.

## What changed in 2.2

* **Cover lookup**, optional, see [above](#track-info-and-sound-settings-optional).

## What changed in 2.1

* **Track info** over the local OCF channel, see [above](#track-info-and-sound-settings-optional). It needs [smartthings-local](https://pypi.org/project/smartthings-local/), the library LocalThings uses too; without a key nothing changes.

## What changed in 2.0

* **Token renewal**: when the bar refuses the access token (after a reboot, for example) a new one is requested and the call is retried, instead of failing until Home Assistant restarts.
* **Mandatory `Accept: application/json` header**: the bar answers `400 Bad Request` without it.
* **Direct volume and mute**: `volumeControl` / `muteControl` set the value in one call instead of pressing volume up/down N times.
* **Standby is off, not unavailable**; errors from the bar are typed and surface as unavailable or as a failed action.
* **Connection check in the config flow**, device named after the model (`Samsung HW-Q990D`), readable input and sound mode names, English and Italian translations.
* Modern Home Assistant APIs (`runtime_data`, typed coordinator, `asyncio.timeout`, `ConfigFlowResult`); the folder name now matches the `soundbar_local` domain.
* Tests (`pytest` with `pytest-homeassistant-custom-component`).

## API notes

Observed on a HW-Q990D: `<name>Control` methods read the value when called without it and set it when called with it (`volumeControl` takes an integer, `muteControl` a boolean, `powerControl` `powerOn`/`powerOff`). A missing or expired token is answered with a bare `{"code": -32700, "message": "Parse error"}`. Details in [`api.py`](custom_components/soundbar_local/api.py).
