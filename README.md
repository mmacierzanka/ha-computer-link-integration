# HA Computer Link integration

Home Assistant integration for [HA Computer Link](https://github.com/mmacierzanka/ha-computer-link), which connects your computer to Home Assistant.

- **Turn on** with Wake-on-LAN.
- **Shut down** after a countdown that can be cancelled.
- **Lock** the screen.
- **State** of the computer, also whether it is locked or asleep.
- **More coming soon.**

The computer connects to Home Assistant, never the other way round, so it needs no open port, firewall rule or fixed address.

## Installation

Requires Home Assistant 2026.10 or newer, and HA Computer Link 0.2.0 or newer on the computer. Locking the screen and showing that it is locked need 0.4.0.

### From the Marketplace or HACS

The Marketplace is part of Home Assistant since 2026.11. On 2026.10 you need [HACS](https://www.hacs.xyz/docs/use/) instead. The button works with both.

[![Open this integration in the Marketplace or HACS of your Home Assistant.](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=mmacierzanka&repository=ha-computer-link-integration&category=integration)

1. Open the repository with the button and confirm that you want to add it. The Marketplace may ask you to connect GitHub first. If it does, open the button again afterwards.
2. Select **Install** (**Download** in HACS).
3. Restart Home Assistant.
4. Add the integration with the button below and [pair your computer](#pairing-a-computer).

[![Add the integration to your Home Assistant.](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=ha_computer_link)

If you don't use My Home Assistant, add `https://github.com/mmacierzanka/ha-computer-link-integration` as a custom repository yourself, then continue from step 2:

- **Marketplace:** go to **Settings → Marketplace**, select **Add from link** and enter the address.
- **HACS:** open the menu with three dots, select **Custom repositories**, enter the address and choose the type **Integration**.

### Manually

1. Download the source code of the [latest release](https://github.com/mmacierzanka/ha-computer-link-integration/releases/latest) and unpack it.
2. Copy its `custom_components/ha_computer_link` directory to `custom_components/ha_computer_link` in your Home Assistant configuration directory.
3. Restart Home Assistant and [pair your computer](#pairing-a-computer).

### Updating from 0.3.0

The sensor **State** replaces the binary sensor **Connectivity** and the sensor **Scheduled shutdown**. The update removes both, and the pairing and the other entities stay. Automations, scripts and dashboards that use the removed entities need a change:

| Before | Now |
|---|---|
| **Connectivity** turned on | **State** changed from `off`, `asleep` or `starting` to `on` or `locked` |
| **Connectivity** turned off | **State** changed to `off` or `asleep` |
| **Scheduled shutdown** got a time | **State** changed to `shutting_down` |

"Changed from `off`" alone also matches `starting`, when the computer has been woken but isn't connected yet. In YAML write `"off"` and `"on"` in quotes. The time of the shutdown is no longer available.

## Pairing a computer

1. In Home Assistant, go to **Settings → Devices & services → Add integration** and choose **HA Computer Link**. It shows a code such as `1234-5678`.
2. On the computer, open the HA Computer Link settings and enter the address of Home Assistant and the code. The address is the one you open Home Assistant with, e.g. `http://homeassistant.local:8123` or `https://ha.example.com`.
3. The computer appears in Home Assistant under its host name.

The code works once, for 10 minutes, and only while its window is open. After five wrong codes it stops working and you need a new one.

Prefer an `https://` address. With `http://` anyone who can read the traffic in your network can take over the key of the computer, and anyone who can change it can shut the computer down.

### Pairing again

| Situation | What to do |
|---|---|
| The computer was disconnected in its settings | Home Assistant asks for a new pairing under **Settings**. Open the request, submit it and enter the code on the computer. |
| The system was reinstalled, or another computer takes its place | Choose **Reconfigure** in the menu of the integration entry and enter the code on the computer. Entities, automations and options stay. |
| The address of Home Assistant changed | Pair again with the new address, through **Reconfigure** or **Add integration**. A computer that is already known isn't added twice. |

The previous key stops working as soon as the new code is used.

## Entities

| Entity | Description |
|---|---|
| Switch, named after the computer | On when the computer is connected and isn't about to shut down. Turning it off starts the countdown. Turning it on cancels the countdown, or wakes the computer when it is off. After waking it stays on while the computer is starting. |
| Sensor **State** | What the computer is doing, see below. |
| Button **Lock** | Locks the screen. Available only when someone is logged in to the desktop and the screen is unlocked. There is no unlocking. |
| Button **Cancel shutdown** | Available only during a countdown. |
| Button **Power button** | Wakes the computer when it is off, starts the countdown when it is on. Does nothing during a countdown: it neither cancels nor extends it. |

| **State** | Value in automations | When |
|---|---|---|
| Off | `off` | The computer isn't connected. |
| Starting | `starting` | The computer was woken and hasn't connected yet, see [Computer startup time](#computer-startup-time). |
| On | `on` | The computer is connected and isn't locked. |
| Locked | `locked` | The screen is locked. The switch stays on. |
| Shutting down | `shutting_down` | A countdown is running, also when the screen is locked. |
| Asleep | `asleep` | The computer went to sleep. Shown until it connects or is starting, or until Home Assistant restarts. |

The computer reports every change at once. When it shuts down or goes to sleep, it is shown as off or asleep immediately. When the connection breaks for another reason, the entities keep the last state for 10 seconds, and a computer that vanished without a word, e.g. after losing power, is noticed after at most 25 seconds. After a start of Home Assistant the state is unknown until the computer connects, for up to a minute.

### Computer startup time

After Home Assistant has sent a Wake-on-LAN packet, the switch stays on and **State** shows **Starting** for 60 seconds by default, although the computer isn't connected yet. As soon as the computer connects, both show its actual state. If it doesn't connect in that time, both go back to off.

To change the time, choose **Configure** at the integration entry and set **Computer startup time**, from 0 to 600 seconds. With 0 both always show the actual state.

## Limitations

- A computer without a connection can't be shut down. Turning the switch off then gives an error, and nothing is kept for later: a computer that connects afterwards doesn't shut down by surprise.
- When the computer doesn't confirm a command within 10 seconds, the action fails, but the computer may still have received it. Check the state a moment later.
- When the desktop doesn't confirm that it locked the screen, the action fails too. The screen may be locked or not.
- Waking works only after the computer has connected at least once, because that is how Home Assistant learns its MAC address.
- Wake-on-LAN must be turned on in the computer's firmware and network card. The `wake_on_lan` integration isn't needed.

## Troubleshooting

### The computer can't be paired or doesn't connect

The settings of HA Computer Link on the computer show the reason. The most common ones:

- **Wrong code.** It was used, has expired, or its window in Home Assistant was closed. Get a new one.
- **The integration wasn't found.** The address leads to something else, or the integration isn't installed, or Home Assistant hasn't been restarted since. Check it by opening the same address in a browser on the computer.
- **Redirect.** Enter the final address, often the one with `https://`.
- **Certificate.** The computer must trust it. Add your own CA or self-signed certificate to the system's CA list on the computer and restart the service. The certificate must be issued for the name in the address.
- **WebSocket blocked.** A reverse proxy in front of Home Assistant must pass WebSocket connections on (the `Upgrade` and `Connection` headers).
- **The computer is blocked.** Check `ip_bans.yaml` in Home Assistant and the rules of the proxy.
- **Another computer uses the same key.** It is usually a clone of the disk. Give one of them a new `/etc/machine-id`, restart its service and pair it.

### The pairing page shows "Invalid flow specified" or keeps showing an old code

The phone or browser with the code was asleep or offline for a while and missed the result. Reload the page: after a successful pairing the computer is there and connected. If it isn't, the code was no longer valid, so start again.

### Home Assistant reports an outdated version

A repair issue under **Settings** says which side to update. After updating the program on the computer it connects by itself within a few minutes.

### Waking doesn't work

- Check that Wake-on-LAN is on in the firmware and for the network card. Many computers don't wake over Wi-Fi.
- If Home Assistant runs in Docker, it needs host networking (`network_mode: host`) to send broadcasts to your network.
- By default the packet is a broadcast in the network of Home Assistant, and routers don't pass it on. For a computer in another subnet, choose **Configure** at the integration entry and enter the broadcast address of that subnet, e.g. `192.0.2.255` for `192.0.2.0/24`. The router must forward directed broadcasts (UDP port 9), which most routers block by default.

### Reporting a problem

Download the diagnostics from the menu of the integration entry. They contain neither the key nor the MAC address. For more details turn on debug logging there.

## Development

```sh
python -m venv .venv
.venv/bin/pip install -r requirements_test.txt
.venv/bin/ruff check && .venv/bin/ruff format --check && .venv/bin/pytest
```

## License

[MIT](LICENSE)
