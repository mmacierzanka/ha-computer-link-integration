# HA Computer Link integration

Home Assistant integration for [HA Computer Link](https://github.com/mmacierzanka/ha-computer-link), which connects your computer to Home Assistant.

- **Turn on** with Wake-on-LAN.
- **Shut down** and **restart** after a countdown that can be cancelled. At its end Windows closes programs by force, and **unsaved work is lost**.
- **Restart into another system** of a computer with several, e.g. from Linux into Windows.
- **Lock** the screen, and on Linux **unlock** it if you allow that on the computer.
- **Notifications** on the computer, with a priority and buttons, in the format of the companion app.
- **State** of the computer, also whether it is locked or asleep, and the name of its operating system.
- **More coming soon.**

The computer runs Linux or Windows: see the installation of the program on [Linux](https://github.com/mmacierzanka/ha-computer-link/blob/main/docs/install.md) or [Windows](https://github.com/mmacierzanka/ha-computer-link/blob/main/docs/install-windows.md). It connects to Home Assistant, never the other way round, so it needs no open port, firewall rule or fixed address.

## Installation

Requires Home Assistant 2026.10 or newer, and HA Computer Link 0.2.0 or newer on the computer. Locking the screen and showing that it is locked need 0.4.0. Restarting, notifications, unlocking the screen and the name of the operating system need 0.5.0. [Restarting into another system](#restarting-into-another-system) needs 0.6.0. These versions apply to Linux. On Windows you need version 0.6.0 of the program or newer.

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

Prefer an `https://` address. With `http://` anyone who can read the traffic in your network can take over the key of the computer and read the notifications, and anyone who can change it can shut the computer down.

### Pairing again

| Situation | What to do |
|---|---|
| The computer was disconnected in its settings | Home Assistant asks for a new pairing under **Settings**. Open the request, submit it and enter the code on the computer. With [several systems](#dual-boot) only this one is removed: choose **Reconfigure**, then **Add another system**. |
| The system was reinstalled, or another computer takes its place | Choose **Reconfigure** in the menu of the integration entry, then **Pair again or replace a system**, and enter the code on the computer. Entities, automations and options stay. |
| The address of Home Assistant changed | Pair again with the new address, the same way. |
| The computer was disconnected in its settings, but Home Assistant doesn't ask for a new pairing | It couldn't be reached then and still has the old key. Pair again the same way. |

The previous key stops working as soon as the new code is used.

A code from **Add integration** doesn't work for a computer that is still paired, so that nobody can use it to take the place of that computer.

### Dual boot

A computer with several operating systems, of which one runs at a time, can be one device in Home Assistant. The entities, automations and the action for notifications then work with whichever system is running, and the sensor **Operating system** shows which one it is.

1. Pair the first system as [above](#pairing-a-computer).
2. Start the other system and install HA Computer Link in it.
3. In Home Assistant, choose **Reconfigure** in the menu of the integration entry, then **Add another system**, and enter the code in that system.

**Remove a system** in the same menu removes one of them, also when it isn't running. Disconnecting a system in its own settings does the same.

- If the other system already has an entry of its own, delete that entry first.
- Waking only turns the computer on. Which system starts is up to its boot loader.
- Two systems that run at the same time, e.g. one of them in a virtual machine, need an entry each: use **Add integration** for the second one. If it is already a system of this entry, choose **Remove a system** first, otherwise it stays here.
- After a downgrade of the integration to 0.5.0 only the first system can connect.

#### Restarting into another system

An entry with several systems has a button **Restart into …** for each of them, once the system has connected with version 0.5.0 of the program or newer. It restarts the computer straight into that system, after the same countdown as **Restart**. On the computer this needs:

- firmware with UEFI. It doesn't work on a computer that starts in the BIOS mode.
- version 0.6.0 of the program in the system you restart from.
- a chosen boot entry. In the system you restart from, open the HA Computer Link settings and choose the boot entry of the other system in the tab **Other systems**. Do the same in the other system if you want to come back this way.

A button is available only when the system that runs now can start its system. From version 0.6.4 of the program this includes the running system itself: choose its boot entry in the same tab, and its button restarts the computer back into it, also when another system is first in the boot order. **Restart** always follows that order. The usual order of starting doesn't change, only the next start does.

If the restart doesn't come at the end of the countdown, the computer stays on and a repair issue under **Settings** tells the reason.

The entity ID of a button stays when the system is renamed or reinstalled. After a reinstallation choose its boot entry again.

## Entities

| Entity | Description |
|---|---|
| Switch, named after the computer | On when the computer is connected and isn't about to shut down. Turning it off starts the countdown. Turning it on cancels the countdown, or wakes the computer when it is off. It stays on while the computer is starting or restarting, and turning it on doesn't cancel the countdown to a restart. Its attributes `computer_state` and `operating_system` have the same values as the two sensors below, so that one card can show everything. |
| Sensor **State** | What the computer is doing, see below. |
| Sensor **Operating system** | The name of the system, e.g. `Debian GNU/Linux` or `Windows`. Unknown when the computer isn't connected. |
| Button **Restart** | Starts the countdown to a restart. Available only when the computer is connected and has version 0.5.0 of the program. |
| Buttons **Restart into …** | Start the countdown to a restart into the named system. Only for a computer with [several systems](#restarting-into-another-system). |
| Lock **Screen lock** | Locks the screen, and unlocks it if you [allow that](#unlocking-the-screen) on the computer. Available only when the computer is connected and someone is logged in to its desktop. |
| Button **Cancel countdown** | Cancels a shutdown or a restart. Available only during a countdown. |
| Button **Power button** | Wakes the computer when it is off, starts the countdown when it is on. Does nothing during a countdown: it neither cancels nor extends it. |
| Notify entity **Notifications** | Shows a notification with a title and a message. For more use the [action](#notifications). |

| **State** | Value in automations | When |
|---|---|---|
| Off | `off` | The computer isn't connected. |
| Starting | `starting` | The computer was woken and hasn't connected yet, see [Computer startup time](#computer-startup-time). |
| On | `on` | The computer is connected and isn't locked. |
| Locked | `locked` | The screen is locked. The switch stays on. |
| Shutting down | `shutting_down` | A countdown to a shutdown is running, also when the screen is locked. |
| Restarting | `restarting` | A countdown to a restart is running, or the computer is restarting and hasn't connected again yet. |
| Asleep | `asleep` | The computer went to sleep. Shown until it connects or is starting, or until Home Assistant restarts. |

The computer reports every change at once. When it shuts down or goes to sleep, it is shown as off or asleep immediately. When the connection breaks for another reason, the entities keep the last state for 10 seconds, and a computer that vanished without a word, e.g. after losing power, is noticed after at most 25 seconds. After a start of Home Assistant the state is unknown until the computer connects, for up to a minute. With fast startup, on by default, **Shut down** in the Start menu of Windows shows the computer as asleep, not off, so automations that wait for `off` don't fire. A restart from the Start menu or by Windows Update shows it as off until it is back, see the [differences on Windows](https://github.com/mmacierzanka/ha-computer-link/blob/main/docs/install-windows.md#differences-from-linux).

### Unlocking the screen

Home Assistant can't unlock the screen unless you allow it in the HA Computer Link settings on the computer, which needs Linux, version 0.5.0 and an `https://` address of Home Assistant. Windows has no unlocking. Without that you can still lock it with **Screen lock**, but unlocking ends with an error.

**Once you allow it, whoever controls Home Assistant gets into your session without your password.** That means every user of Home Assistant who can use the lock, every automation and script, and anyone who takes over an account or Home Assistant itself. It also means people who use the lock through a voice assistant or a bridge such as HomeKit, which may include locks by default. Allow it only if you trust all of them as much as someone who knows your password.

### Dashboard example

A section with the switch, the state of the computer, its operating system and the time of the last change on one [tile card](https://www.home-assistant.io/dashboards/tile/). Below it is the lock, and during a countdown or a restart also the button that cancels the countdown. Change the entity IDs to yours.

```yaml
type: grid
cards:
  - type: tile
    entity: switch.my_pc
    state_content:
      - computer_state
      - operating_system
      - last_updated
    features_position: inline
    features:
      - type: toggle
    grid_options:
      columns: full
  - type: tile
    entity: lock.my_pc_screen_lock
    features:
      - type: lock-commands
    grid_options:
      columns: full
  - type: tile
    entity: button.my_pc_cancel_countdown
    hide_state: true
    features:
      - type: button
    grid_options:
      columns: full
    visibility:
      - condition: state
        entity: sensor.my_pc_state
        state:
          - shutting_down
          - restarting
```

### Computer startup time

After Home Assistant has sent a Wake-on-LAN packet, the switch stays on and **State** shows **Starting** for 60 seconds by default, although the computer isn't connected yet. As soon as the computer connects, both show its actual state. If it doesn't connect in that time, both go back to off.

To change the time, choose **Configure** at the integration entry and set **Computer startup time**, from 0 to 600 seconds. With 0 both always show the actual state.

When the computer restarts, **State** shows **Restarting** for this time and 90 seconds more, because the system may need a while to stop. With 0 a restarting computer is shown as off until it connects.

## Notifications

Every computer has an action `notify.ha_computer_link_<computer>`. It takes the same data as `notify.mobile_app_<device>` of the [companion app](https://companion.home-assistant.io/docs/notifications/notifications-basic), so one script can send the same notification to your phone and the computer. It needs version 0.5.0 of the program on the computer.

```yaml
sequence:
  - variables:
      notification:
        title: Washing machine
        message: The laundry is done.
        data:
          tag: laundry
          url: /lovelace/laundry # Opened by a click on the computer and on iOS.
          clickAction: /lovelace/laundry # The same on Android.
  - action: notify.mobile_app_my_phone
    data: "{{ notification }}"
  - action: notify.ha_computer_link_my_pc
    data: "{{ notification }}"
```

**The name follows the name of the integration entry**, not that of the device: for an entry called `My PC` it is `notify.ha_computer_link_my_pc`. After renaming the entry, change it in your automations and scripts too. If several entries have the same name, the oldest one keeps it and the next ones get `_2`, `_3` and so on. The action is there also when the computer is off, but not when its entry is disabled.

**When the computer is off**, asleep or not connected, or nobody is using its desktop, the notification isn't shown and nothing is kept for later. The action doesn't fail and doesn't wait for the computer, so the script goes on to the next device. The reason is in the log of Home Assistant, without the text of the notification.

### Buttons

A click on a button fires the event `mobile_app_notification_action`, the same one as from a phone. So a script can wait for an answer without knowing where it comes from:

```yaml
sequence:
  - variables:
      open: "{{ 'OPEN_' ~ context.id }}"
      notification:
        title: Front door
        message: Someone is at the door.
        data:
          tag: door
          actions:
            - action: "{{ open }}"
              title: Open
            - action: URI
              title: Camera
              uri: /lovelace/door
  - action: notify.mobile_app_my_phone
    data: "{{ notification }}"
  - action: notify.ha_computer_link_my_pc
    data: "{{ notification }}"
  - wait_for_trigger:
      - trigger: event
        event_type: mobile_app_notification_action
        event_data:
          action: "{{ open }}"
    timeout: "00:02:00"
    continue_on_timeout: false
  - action: lock.unlock
    target:
      entity_id: lock.front_door
```

`context.id` makes the name of the button different in each run, so that an answer to an older notification doesn't count. To remove the notification from the other device after an answer, send `message: clear_notification` with the same `tag`.

Each notification can be answered once. Buttons of the last 100 notifications of a computer work until Home Assistant or the service on the computer restarts.

### Supported fields

| Field | On the computer |
|---|---|
| `title`, `message` | Plain text, up to 200 and 2000 characters. Longer ones are cut. |
| `data.tag` | Replaces the notification with the same tag. Up to 200 characters. |
| `data.clickAction`, `data.url` | Opened by a click on the notification: a path in Home Assistant, e.g. `/lovelace/door`, or an address with `http://` or `https://`. The first one that is valid counts. |
| `data.actions` | The first three buttons that can be shown, with `action`, `title` up to 100 characters and `uri` as above. A button that asks for text (`REPLY` or `behavior: textInput`), or one with `action: URI` and an address the computer can't open, is left out. |
| `data.push.interruption-level` | How important the notification is, as on an iPhone: `passive` is a low priority. `active` and `time-sensitive` are a normal one: such a notification disappears from the screen by itself and stays in the history. Only `critical` is critical: in KDE Plasma it appears also during Do Not Disturb and stays on the screen until you close it. On Windows it also stays on the screen until you close it. Any other value counts as `active`. |
| `message: clear_notification` | Removes the notification with the given `data.tag`. |

All other fields are ignored, and so are commands for a phone, such as `command_screen_on` or `TTS`. The event still contains the ignored fields of `data`, e.g. `action_data`.

## Limitations

- A computer without a connection can't be shut down or restarted. Turning the switch off then gives an error, and nothing is kept for later: a computer that connects afterwards doesn't shut down by surprise.
- When the computer doesn't confirm a command within 10 seconds, the action fails, but the computer may still have received it. Check the state a moment later.
- When the desktop doesn't confirm that it locked or unlocked the screen, the action fails too. The screen may be locked or not.
- Waking works only after the computer has connected at least once, because that is how Home Assistant learns its MAC address.
- Wake-on-LAN must be turned on in the computer's firmware and network card. The `wake_on_lan` integration isn't needed.
- After **Shut down** in the Start menu with fast startup Windows turns Wake-on-LAN off.

## Troubleshooting

### A button to restart into another system is unavailable

The computer must be connected, with version 0.6.0 of the program and a boot entry chosen for that system, see [Restarting into another system](#restarting-into-another-system). If the entry was deleted or changed, e.g. by an update of the boot loader, choose it again.

### The computer can't be paired or doesn't connect

The settings of HA Computer Link on the computer show the reason. The most common ones:

- **Wrong code.** It was used, has expired, or its window in Home Assistant was closed. Get a new one.
- **The integration wasn't found.** The address leads to something else, or the integration isn't installed, or Home Assistant hasn't been restarted since. Check it by opening the same address in a browser on the computer.
- **Redirect.** Enter the final address, often the one with `https://`.
- **Certificate.** The computer must trust it. Add your own CA or self-signed certificate to the system's CA list on the computer, on Windows to the trusted root authorities of the local computer, and restart the service. The certificate must be issued for the name in the address.
- **WebSocket blocked.** A reverse proxy in front of Home Assistant must pass WebSocket connections on (the `Upgrade` and `Connection` headers).
- **The computer is blocked.** Check `ip_bans.yaml` in Home Assistant and the rules of the proxy.
- **Another computer uses the same key.** It is usually a clone of the disk. Give one of them a new machine ID (Linux: `/etc/machine-id`, [Windows](https://github.com/mmacierzanka/ha-computer-link/blob/main/docs/install-windows.md#problems): `MachineGuid`), restart its service and pair it. If you added [another system](#dual-boot) to the computer, both may be running at the same time. Then give one of them an entry of its own.

### The pairing page shows "Invalid flow specified" or keeps showing an old code

The phone or browser with the code was asleep or offline for a while and missed the result. Reload the page: after a successful pairing the computer is there and connected. If it isn't, the code was no longer valid, so start again.

### Home Assistant reports an outdated version

A repair issue under **Settings** says which side to update. After updating the program on the computer it connects by itself within a few minutes.

### Waking doesn't work

- Check that Wake-on-LAN is on in the firmware and for the network card. Many computers don't wake over Wi-Fi.
- After **Shut down** in the Start menu of Windows with fast startup, Wake-on-LAN is off. [Turn fast startup off](https://github.com/mmacierzanka/ha-computer-link/blob/main/docs/install-windows.md#wake-on-lan).
- If Home Assistant runs in Docker, it needs host networking (`network_mode: host`) to send broadcasts to your network.
- By default the packet is a broadcast in the network of Home Assistant, and routers don't pass it on. For a computer in another subnet, choose **Configure** at the integration entry and enter the broadcast address of that subnet, e.g. `192.0.2.255` for `192.0.2.0/24`. The router must forward directed broadcasts (UDP port 9), which most routers block by default.

### Reporting a problem

Download the diagnostics from the menu of the integration entry. They contain neither the key nor the MAC address, nor any notifications. For more details turn on debug logging there.

## Development

```sh
python -m venv .venv
.venv/bin/pip install -r requirements_test.txt
.venv/bin/ruff check && .venv/bin/ruff format --check && .venv/bin/pytest
```

## License

[MIT](LICENSE)
