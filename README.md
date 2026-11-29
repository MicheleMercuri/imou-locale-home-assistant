# Imou Locale for Home Assistant

[Guida in italiano](docs/README.it.md)

**View your Imou camera, receive motion events and control its settings from Home Assistant over your local network.** The integration runs on the Home Assistant server. It uses the camera’s own username and password and connects directly to its local IP address.

Tested with the **Imou IPC-K2EC-4H1W** on **Home Assistant Core 2026.11.3**. Other models may expose a different set of controls.

![Imou Locale camera controls and sensors in Home Assistant](docs/screenshots/overview.png)

*Example dashboard with simulated camera states.* To recreate it, open the raw configuration editor of a new dashboard, paste the [example YAML](docs/dashboard-example.yaml) and replace the demo entity IDs with those shown on your camera’s device page.

## What you can do

| Feature | Available in Home Assistant |
| --- | --- |
| Live video | Open the main or secondary stream and take snapshots. The tested camera provides H.265 on the main stream and H.264 on the secondary stream. |
| Detections | Use motion, person and vehicle events in automations. Each has a separate sensor for the time of the last event. **Event connection** shows whether Home Assistant has an active subscription to camera events. |
| Motion settings | Enable detection, recording or snapshots on motion. Adjust sensitivity and edit each of four detection areas on a 22 × 18 grid. |
| Pan, tilt and zoom | Move the camera in short steps, stop it or read its position. Choose a preset slot, then press the recall button to move. The tested model reports slots 1–25. |
| Image and sound | Adjust image settings by profile, including brightness, contrast, saturation and hue. Supported controls also include night vision, microphone and speaker volume, and a short siren pulse with a separate stop button. |
| microSD | Check capacity, usage and free space. List recordings for a given date and hour. When the camera omits free space, Home Assistant calculates it from capacity and used space and sets the `estimated` attribute to `true`. |

<!-- ha-marketplace:exclude-start -->
## Installation

### Add the custom repository

**[Open Imou Locale in Home Assistant](https://my.home-assistant.io/redirect/hacs_repository/?owner=MicheleMercuri&repository=imou-locale-home-assistant&category=integration)**. This link opens the built-in Marketplace on Home Assistant 2026.11 or later, or HACS on earlier installations that use it. Both stores require a public GitHub repository. During private review, use the ZIP installation below.

To add the repository by hand, copy this URL.

```text
https://github.com/MicheleMercuri/imou-locale-home-assistant
```

- In **Home Assistant 2026.11 or later**, open **Settings → Marketplace → Add from link**. Connect GitHub if prompted, paste the URL and select **Add**. If asked for a type, choose **Integration**. Open **Imou Locale** and select **Install**.
- In **HACS on earlier installations**, open **HACS → ⋮ → Custom repositories**. Paste the URL, choose **Integration** and select **Add**. Open **Imou Locale**, select **Download** and restart Home Assistant.

### Install from the release ZIP

1. Download **`imou-locale-2.0.7.zip`** from the [2.0.7 release](https://github.com/MicheleMercuri/imou-locale-home-assistant/releases/tag/v2.0.7).
2. Extract it into the Home Assistant configuration directory, alongside `configuration.yaml`. Check that the resulting path is `custom_components/imou_locale/manifest.json`, then restart Home Assistant.
<!-- ha-marketplace:exclude-end -->

## Connect your camera

After installation, complete the setup form. You can also open it under **Settings → Devices & services → Add integration → Imou Locale**. Enter the camera’s **local IPv4 address**, **TCP port** (default `37777`), **local username** and **local password**. Home Assistant checks these credentials against the camera before adding it.

<img src="docs/screenshots/setup.png" alt="Imou Locale setup with camera IP address, TCP port, local username and password" width="520">

The Home Assistant server needs access to the control port and, for live video, to the camera’s RTSP port (usually `554/TCP`). You can close the browser after setup.

## Using the integration

**Motion automations.** Use the motion, person or vehicle *binary sensor* to trigger an automation. A start or pulse turns it on. A stop turns it off. If a stop is lost, it clears 15 minutes after the last start or pulse. If the event feed disconnects, the live detection sensors become `unavailable`. The separate *last detection* sensors retain the last time Home Assistant received an event. On first installation each timestamp shows `unknown` until that type of event arrives.

**Preset recall.** Selecting a slot in the PTZ selector does not move the camera. Press **Recall selected preset** to move to a saved position. The selector lists the slot numbers the firmware supports. The tested camera does not report which slots already contain a position.

**Actions.** Open **Developer tools → Actions** and filter by `imou_locale`.

| Action | Use |
| --- | --- |
| `imou_locale.get_position` | Read pan and tilt in the camera’s native units. |
| `imou_locale.goto_preset` / `imou_locale.save_preset` | Recall a slot or save the current position. Saving to an occupied slot, or one whose contents cannot be checked, requires explicit overwrite confirmation. |
| `imou_locale.get_motion_region` / `imou_locale.set_motion_region` | Read or replace the grid for one detection area. |
| `imou_locale.list_recordings` | Get clip start times, end times and durations for a local date and hour. The response includes `complete` to indicate whether the camera confirmed the end of the list. |

## Troubleshooting and firmware limits

- **Setup cannot connect.** Check the address and control port from the Home Assistant server. Use the credentials for local access to the camera. Setup also checks that the account can read motion-detection settings.
- **The main stream does not play in the browser.** Try the secondary stream. On the tested model it uses H.264, which is useful with browsers that cannot decode H.265.
- **An expected control is missing.** Available entities depend on the firmware. The status LED is read-only. On the tested model, local privacy control, automatic tracking, talkback and microSD clip playback or export have no verified working implementation.

When reporting a problem, include the camera model, firmware, Home Assistant version and the action that failed. Remove credentials and authenticated stream URLs from logs before sharing them.

## Credits and license

Imou Locale is an independent project licensed under the [MIT License](LICENSE). The local transport is adapted from [open-dahua-h5a](https://github.com/wojciehm/open-dahua-h5a/tree/3f39442d3c27c0cee89542ec6e30745fd1ff65f7) by Wojciech Marusiak, whose [original MIT notice](custom_components/imou_locale/_vendor/LICENSE) is included.
