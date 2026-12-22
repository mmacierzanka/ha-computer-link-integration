# HA Computer Link integration

Home Assistant integration for [HA Computer Link](https://github.com/mmacierzanka/ha-computer-link): one switch that wakes your PC with Wake-on-LAN and shuts it down after a countdown that can be cancelled.

## Installation

Requires Home Assistant 2026.10 or newer, and HA Computer Link running on the computer.

1. Copy the `custom_components/ha_computer_link` directory from this repository to `custom_components/ha_computer_link` in your Home Assistant configuration directory.
2. Restart Home Assistant.

Installation through HACS is planned.

## Setup

1. On the computer, open the HA Computer Link settings and create a token.
2. In Home Assistant, go to **Settings → Devices & services → Add integration** and choose **HA Computer Link**. The computer must be on.
3. Enter the host name or IP address, the port (8127 by default) and the token. Turn **Use HTTPS** on only if it is on in the agent. Leave **Broadcast address** empty unless the computer is in [another subnet](#waking-doesnt-work).

Give the computer a fixed address in your router, or use its host name. If the address, port or HTTPS setting changes later, choose **Reconfigure** in the menu of the integration entry.

Waking needs Wake-on-LAN turned on in the computer's firmware and network card. The `wake_on_lan` integration is not needed.

## Entities

| Entity | Description |
|---|---|
| Switch, named after the computer | On when the computer is on and isn't about to shut down. Turning it off starts the countdown. Turning it on cancels the countdown, or wakes the computer when it is off. |
| Binary sensor **Connectivity** | Connected as long as the computer answers. |
| Button **Cancel shutdown** | Available only during a countdown. |
| Button **Power button** | Wakes the computer when it is off, starts the countdown when it is on. Does nothing during a countdown: it neither cancels nor extends it. |
| Sensor **Scheduled shutdown** | Time of the pending shutdown, unknown when there is none. |

During a countdown the switch is already off, but the binary sensor stays connected until the computer stops answering. It also stays connected when the agent answers with an error, such as a rejected token, while the switch is unknown.

The status is checked every 10 seconds. The power button checks it again when pressed, and ignores presses that come before it has finished. A separate press right after the computer has started begins a shutdown countdown.

After waking, the switch stays off until the computer has started.

## Troubleshooting

### The computer doesn't answer

- Allow incoming TCP connections to the agent's port (8127 by default) in the computer's firewall, at least from the address of Home Assistant.
- Open `http://<host>:8127/v1/ping` (`https://` with HTTPS) from another device. The agent answers `{"status":"ok"}`.

A computer that can't be reached looks the same as one that is off, so a blocked port also shows the switch as off and the binary sensor as disconnected.

### A new token was created

The previous token stops working immediately and Home Assistant asks for the new one. Enter it in the notification under **Settings**. If the agent's address or HTTPS changed at the same time, use **Reconfigure** instead, which also accepts a new token.

### HTTPS with a self-signed or private CA certificate

Home Assistant rejects a certificate it can't verify. Either use a certificate from an authority that Home Assistant trusts, issued for the host name you entered, or turn **Verify the certificate** off. Without verification the connection is still encrypted, but another device on the network could pretend to be the computer and capture the token.

To keep verification on with your own CA or a self-signed certificate, you can also try adding it to Home Assistant with [Additional CA](https://github.com/Athozs/hass-additional-ca), a third-party custom integration. Home Assistant then trusts it for all its connections, not only for this computer. The certificate must still match the host name you entered. It is trusted after a restart of Home Assistant, sometimes two, which are needed again after every Home Assistant update.

After turning HTTPS on or off in the agent, change it in Home Assistant with **Reconfigure**. Until then the switch is unknown or unavailable.

### Waking doesn't work

- Check that Wake-on-LAN is on in the firmware and for the network card. Many computers don't wake over Wi-Fi.
- If Home Assistant runs in Docker, it needs host networking (`network_mode: host`) to send broadcasts to your network.
- By default the packet is a broadcast in the network of Home Assistant, and routers don't pass it on. For a computer in another subnet, enter the broadcast address of that subnet as **Broadcast address** (**Reconfigure** in the menu of the integration entry), e.g. `192.0.2.255` for `192.0.2.0/24`. The router must forward directed broadcasts (UDP port 9), which most routers block by default.

## Development

```sh
python -m venv .venv
.venv/bin/pip install -r requirements_test.txt
.venv/bin/ruff check && .venv/bin/ruff format --check && .venv/bin/pytest
```

## License

[MIT](LICENSE)
