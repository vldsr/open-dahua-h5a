# open-dahua-h5a (`aio-dahua-h5a` & Home Assistant HACS Integration)

<p align="center">
  <img src="assets/dahua-h5a-camera.webp" alt="Dahua H5A / Hero Series Indoor PT Camera" width="220" />
</p>

<p align="center">
  <a href="https://github.com/vldsr/open-dahua-h5a/releases"><img src="https://img.shields.io/github/v/release/vldsr/open-dahua-h5a?style=for-the-badge&logo=github" alt="GitHub Release" /></a>
  <a href="https://github.com/vldsr/open-dahua-h5a/actions/workflows/validate.yaml"><img src="https://img.shields.io/github/actions/workflow/status/vldsr/open-dahua-h5a/validate.yaml?branch=main&style=for-the-badge&logo=homeassistant&label=HACS%20%26%20Hassfest" alt="HACS & Hassfest Validation" /></a>
  <a href="https://www.home-assistant.io/"><img src="https://img.shields.io/badge/Home%20Assistant-2024.11%2B-41BDF5.svg?style=for-the-badge&logo=homeassistant" alt="Home Assistant 2024.11+" /></a>
  <img src="https://img.shields.io/badge/IoT%20Class-local__push-00B050.svg?style=for-the-badge" alt="IoT Class: local_push" />
  <a href="#supported-languages--community-translations"><img src="https://img.shields.io/badge/Languages-13-8A2BE2.svg?style=for-the-badge" alt="13 Supported Languages" /></a>
  <a href="LICENSE"><img src="https://img.shields.io/github/license/wojciehm/open-dahua-h5a?style=for-the-badge" alt="MIT License" /></a>
</p>

Clean-room, dependency-free **Home Assistant Custom Integration (`custom_components/dahua_h5a`)**, **async Python library (`aio_dahua_h5a`)**, and **CLI (`dahua-h5a`)** for 100% local control of **Dahua H5A 5MP 360° Indoor Wi-Fi 6 (`DH-H5A` / `IPC-H5A`)** and Hero-series cameras over **TCP Port `37777` (NetSDK DVR2 `0xa0` + Embedded JSON-RPC `0xf6`)** and **RTSP Port `554`**.

> **Legal & Interoperability Notice (EU Directive 2009/24/EC Art. 6 & § 69e UrhG) & Disclaimer (Use at Your Own Risk):**  
> This clean-room open-source project was created **solely for interoperability**—enabling legal owners of Dahua H5A / Hero-series cameras to integrate their own hardware with open-source smart home systems (**Home Assistant**) on a local network, in accordance with **Article 6 of EU Directive 2009/24/EC** and **§ 69e of the German Copyright Act (UrhG)**.  
> - **Use at your own risk (`AS IS`, No Warranty):** This software communicates directly with the camera's internal NetSDK configuration tables and flash NVRAM over TCP Port `37777`. It is provided **"AS IS"** without warranty of any kind. You use this integration and CLI entirely at your own risk; the authors are not responsible for any configuration corruption, hardware/firmware quirks, or device issues.  
> - **No circumvention of security or access controls:** Valid administrator credentials (`username` and `password`) for the device are strictly required.  
> - **Zero vendor code:** This repository contains **no** proprietary Dahua SDK libraries, binary blobs, or firmware files—only an independent Python `asyncio` implementation built from scratch by **Google Antigravity (Gemini 4 Argon High)**.  
> - **No affiliation:** Not affiliated with, endorsed by, or supported by Dahua Technology.

---

## Why Port `37777` Instead of HTTP Port `80`?

On the consumer/IoT **Dahua H5A (`DH-H5A`)**, firmware `V2.860.0000000.26.R` explicitly disables the legacy HTTP Web UI and `/cgi-bin/*.cgi` API (`"DeviceWebCaps": {"SupportLocalWebSource": false, "SupportWebService": false}`). Port `80` only runs an embedded `gSOAP/2.8` ONVIF endpoint, while **Port `37777`** exposes the complete JSON-RPC control plane encapsulated inside 32-byte DVR2 binary frames (`0xa0` login + `0xf6` JSON-RPC).

See [`docs/PROTOCOL_SPEC.md`](docs/PROTOCOL_SPEC.md) for the full byte-level specification, including the `DH_Superencipherment` Base62 password hash and `0xf6` frame reassembly rules, and [`docs/h5a_capabilities.json`](docs/h5a_capabilities.json) for the complete camera capability and RPC method dump.

---

## Home Assistant Integration (HACS — Multi-Camera UI Workflow)

[![Open your Home Assistant instance and open a repository inside the Home Assistant Community Store.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=vldsr&repository=open-dahua-h5a&category=integration)

The repository is structured as a ready-to-install **HACS Integration** (`custom_components/dahua_h5a` + `hacs.json`) with a full UI `ConfigFlow` (no YAML or static files required):

1. Open **HACS → Custom repositories** and add `https://github.com/vldsr/open-dahua-h5a` as **Integration**, or use the **Open in HACS** button above.
2. Open the fork in HACS, click **Download**, and restart Home Assistant. An existing Dahua H5A configuration is reused because the fork has the same integration domain.
3. Go to **Settings -> Devices & Services -> Add Integration** and search for **Dahua H5A (Local NetSDK)**.
4. Enter your camera's **IP / Hostname**, **NetSDK Port (`37777`)**, **RTSP Port (`554`)**, **Username (`admin`)**, and **Password**.
5. Repeat **Add Integration** for as many cameras as you have—each camera is uniquely identified by its hardware serial number (`magicBox.getSerialNo`) and maintains its own isolated TCP `37777` connection and real-time event stream.

SD card recordings are available under **Media → Dahua H5A**, grouped by camera and date. The integration serves recordings as HLS without re-encoding video.

This fork is maintained by [vldsr](https://github.com/vldsr). The original project was created by [Wojciech Marusiak](https://github.com/wojciehm/open-dahua-h5a).

### Exposed Home Assistant Entities (per camera)

![Dahua H5A Live Device View in Home Assistant](assets/dahua-h5a-home-assistant-live-device.webp)

- **Camera**: 5MP H.265 Live Stream (`subtype=0`) or Sub Stream (`subtype=1`), RTSP JPEG Snapshots, Turn On/Off mapped to physical Privacy Shutter, plus entity services (`dahua_h5a.ptz_move`, `dahua_h5a.ptz_goto_preset`, `dahua_h5a.ptz_set_preset`, `dahua_h5a.ptz_remove_preset`, `dahua_h5a.trigger_siren`).
- **Switches (9)**: Privacy Mask (Hide Lens), AI Human Detection, AI Pet Detection, AI Smart Auto-Tracking, Motion Detection, Abnormal Sound / Baby Cry Detection, Stream Audio Recording, Image Mirror, Image Flip (180° Ceiling Mount).
- **Selects (2)**: Night Vision IR Mode (`auto` / `off` / `on`), Dynamic PTZ Preset Selector.
- **Numbers (3)**: Speaker Volume (`0–100%`), Microphone Sensitivity (`0–100%`), Sound Detection Sensitivity (`1–100%`).
- **Buttons (6)**: PTZ Up, PTZ Down, PTZ Left, PTZ Right, Trigger Siren, Calibrate PTZ.
- **Binary Sensors (5)**: Motion (`VideoMotion`), Person Detected (`SmartMotionHuman`), Sound / Cry Detected (`AudioMutation` / `BabyCry`), Privacy Shutter Closed, Status Indicator LED (read-only diagnostic).
- **Sensors (5)**: MicroSD Card Status, MicroSD Used (`%`), MicroSD Free Space (`GB`), PTZ Pan Angle, PTZ Tilt Angle.

> [!CAUTION]
> **Known Firmware Bug on `DH-H5A` (`V2.860.0000000.26.R`) — Front Green Status LED (`LightGlobal`):**  
> In Home Assistant, `Status Indicator LED` is intentionally exposed **only as a read-only diagnostic binary sensor** (`binary_sensor.<camera>_status_led`), with no writable switch entity.  
> On `DH-H5A` firmware `V2.860.0000000.26.R`, calling `configManager.setConfig("LightGlobal", ...)` over Port `37777` JSON-RPC (even with `{"Enable": true}`) overwrites an internal 16-byte block in the camera's encrypted flash configuration at offset `0x23760` (`4d85760d2339312ec949ed08e6d75ec7` → `37afe76e65aafaac7cecf9270520d4d6`), which **permanently turns off the front green status LED** across reboots even though `getConfig("LightGlobal")` still reports `Enable: true`.  
> Do **not** run `odh led` via CLI on `DH-H5A` unless you intend to keep the green status LED permanently off (or have backed up your `146,240`-byte binary flash configuration via `await client.export_pack_config()` / `await client.import_pack_config(pack_bytes)`).

---

## Supported Camera Features

| Feature | Port `37777` RPC / Config Table | CLI Subcommand (`odh`) |
| :--- | :--- | :--- |
| **Privacy Mode (Physical Lens Mask)** | `AELensMask` (`Status: true/false`) | `odh privacy [on\|off]` |
| **AI Human Detection** | `SmartMotionDetect` (`ObjectTypes.Human`) | `odh human-detect [on\|off]` |
| **AI Pet / Animal Detection** | `SmartMotionDetect` (`ObjectTypes.Animal`) | `odh pet-detect [on\|off]` |
| **Smart Auto-Tracking (PTZ)** | `SmartMotionDetect` (`SmartTrack`) | `odh smart-track [on\|off]` |
| **Motion Detection & Sensitivity** | `MotionDetect` + `SmartMotionDetect` (`Low`/`Middle`/`High`) | `odh motion-detect [on\|off] [--sensitivity ...]` |
| **Abnormal Sound / Baby Cry Detection** | `AudioDetect` (`Enable`, `AnomalyDetect`, `AnomalySensitive`) | `odh audio-detect [on\|off] [--sensitivity 1..100]` |
| **Front Status Indicator LED** | `LightGlobal` (`Enable`) | `odh led [on\|off]` |
| **Night Vision & ICR Filter** | `Lighting` (`Auto`/`Manual`/`Off`) + `VideoInDayNight` (`Brightness`/`Color`/`BlackWhite`) | `odh night-vision [auto\|night\|day]` |
| **Image 180° Flip & Horizontal Mirror** | `VideoInOptions` + `VideoImageControl` | `odh flip [on\|off]`, `odh mirror [on\|off]` |
| **Mic / Speaker Volume & Denoise** | `AudioInputVolume`, `AudioOutputVolume`, `AudioInDenoise`, `Encode` | `odh volume [--mic N] [--speaker N] [--denoise on\|off]` |
| **Built-in Siren / Audio Alarm** | `CoaxialControlIO` + `speak` + `Sound` | `odh siren [status\|on\|off] [--duration S] [--volume N]` |
| **PTZ Pan / Tilt / Presets / Calibration** | `ptz.factory.instance` -> `ptz.start`, `ptz.stop`, `ptz.gotoPreset`, `ptz.restartPtz` | `odh ptz <up\|down\|left\|right\|preset\|calibrate>` |
| **MicroSD Storage Telemetry** | `storage.getDeviceAllInfo` | `odh storage` |
| **Real-Time Event Stream** | `eventManager.attach` -> `client.notifyEventStream` & `eventManager.getEventIndexes` | `odh events` |
| **5MP RTSP Snapshot & Streams** | `rtsp://<host>:554/cam/realmonitor?channel=1&subtype=0\|1` | `odh snapshot -o snap.jpg` |

---

## Local camera time synchronization

After a power loss, a camera may lose its clock and fail ONVIF authentication.
Home Assistant checks UTC after login and periodically on the same local DVRIP
session (TCP 37777). No cloud, external NTP service or extra container is needed.
The integration leaves camera NTP, time zone and daylight saving settings alone.

Each camera has its own **Configure** options. Saving reloads that entry.

| Option | Default | Range or effect |
| --- | --- | --- |
| Time sync interval | 600 s | 30 to 3600 s, independent of state polling |
| Time drift threshold | 5 s | 1 to 300 s, inclusive tolerance |
| Sync on reconnect | On | Check immediately when the coordinator reconnects |

**Automatic Time Sync** is the only clock entity. It defaults to on and
retains its state across restarts. Turning it off keeps diagnostic reads
active. Turning it back on checks immediately. Drift is camera UTC minus
server UTC at the midpoint of the read RPC.

The integration reads `global.getCurrentTime` and uses only `params.utc`.
Automatic writes use `global.setCurrentUTC` when absolute drift exceeds the
threshold. A second read must be within tolerance. Check the HA host clock
first. Writes are blocked for host dates outside 2020 through 2099.
Capability detection uses `global.listMethod` where available and actual RPC
responses otherwise. Unsupported writes disable the switch while reads
continue. Three rejected or ineffective writes also suspend writes until the
entry is reloaded. No local-time setter is used.

**Archive caution.** Large clock jumps can cause gaps or overlapping times
on microSD. Old recordings retain their original timestamps. Search both
time ranges when looking for clips around a correction.

With the CLI credentials configured, run `odh time` to see the camera's
local display string, camera and system Unix timestamps, and signed drift.
`odh time sync` uses the CLI host clock and reports before/after readings.

## Standalone Python Library & CLI Installation

```bash
uv venv .venv
uv pip install --python .venv/bin/python -e ".[dev]"
```

---

## CLI Usage (`odh` / `dahua-h5a`)

> **Note:** The CLI binary is available as **`odh`** (Open Dahua) or **`dahua-h5a`**. Both commands accept identical flags and subcommands.

```bash
# Hardware, firmware, and RTSP URLs
odh info

# Complete camera state (privacy, AI, LED, night vision, volumes, PTZ, MicroSD, active alarms)
odh status

# Toggle Privacy Mode (physical lens mask)
odh privacy on
odh privacy off

# Toggle AI Human / Pet Detection & Auto-Tracking
odh human-detect on
odh pet-detect on
odh smart-track on

# Status LED & Night Vision
odh led off
odh night-vision auto

# PTZ Control & Presets
odh presets
odh ptz left --speed 4 --duration 0.35
odh ptz preset --index 1

# Capture 5MP JPEG Snapshot via RTSP
odh snapshot -o snapshot.jpg

# Subscribe to real-time motion / human / pet / cry events
odh events
```

---

## Python Async API Usage

```python
import asyncio
from aio_dahua_h5a import DahuaH5AClient


async def main() -> None:
    async with DahuaH5AClient(
        host="172.16.60.46",
        username="admin",
        password="...",
    ) as cam:
        info = await cam.get_device_info()
        print(f"Connected to {info.device_type} ({info.machine_name}) FW {info.software_version}")

        state = await cam.get_full_state()
        print("Privacy Mode:", state.privacy_mode)
        print("PTZ Position:", state.ptz.pan, state.ptz.tilt)
        print("SD Card Used %:", state.storage.used_percent)


asyncio.run(main())
```

---

## Supported Languages & Community Translations

The Home Assistant integration includes native UI translations (`custom_components/dahua_h5a/translations/`) for **13 languages**:

- 🇬🇧 English (`en.json`)
- 🇷🇺 Russian (`ru.json`)
- 🇵🇱 Polski (`pl.json`)
- 🇩🇪 Deutsch (`de.json`)
- 🇪🇸 Español (`es.json`)
- 🇫🇷 Français (`fr.json`)
- 🇮🇹 Italiano (`it.json`)
- 🇳🇱 Nederlands (`nl.json`)
- 🇵🇹 Português (`pt.json`)
- 🇨🇿 Čeština (`cs.json`)
- 🇺🇦 Українська (`uk.json`)
- 🇯🇵 日本語 (`ja.json`)
- 🇨🇳 简体中文 (`zh-Hans.json`)

### Contributing a New Translation
1. Copy `custom_components/dahua_h5a/translations/en.json` to `custom_components/dahua_h5a/translations/<lang>.json` (using a standard BCP-47 / ISO 639-1 language code supported by Home Assistant).
2. Translate the string values while keeping all JSON keys identical to `strings.json`.
3. Run `.venv/bin/pytest -v` to verify key parity across all translation files and open a Pull Request.

---

## Running Tests

```bash
.venv/bin/pytest -v
```
