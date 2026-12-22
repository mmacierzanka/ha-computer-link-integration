# ha-computer-link-integration

Home Assistant custom integration for HA Computer Link (`ha-computer-link` repository). The agent's `docs/api.md` is the contract; this repository only consumes it.

## Fixed names

| What | Value |
|---|---|
| Domain | `ha_computer_link` |
| Path | `custom_components/ha_computer_link/` |
| Integration name | HA Computer Link |
| Default port | `8127` |

## Behavior

- One config entry is one computer. Setup in the UI only: host, port, token, HTTPS, certificate verification, optional broadcast address.
- The unique ID is the MAC address from `GET /v1/status`. It is stored in the entry, because a computer that is off can't be asked for it, and updated when it changes.
- One coordinator polls `GET /v1/status` every 10 seconds. A computer that doesn't answer is **off**, not an error: nothing is logged above debug level.
- `401` starts the reauthentication flow, because the user has created a new token on the computer.
- Entities:
  - **switch** (main entity): on when the agent answers and no shutdown is pending. Turning off calls `POST /v1/shutdown`. Turning on cancels a pending shutdown, or sends a magic packet when the computer is off, to the broadcast address of the entry or `255.255.255.255`. Always available.
  - **binary sensor** (connectivity): on when anything answers, also during a countdown or with an error such as a rejected token. Always available.
  - **button** "Cancel shutdown": available only while a shutdown is pending.
  - **button** "Power button": reads the status first, then wakes the computer, calls `POST /v1/shutdown`, or does nothing while a shutdown is pending. On any error other than no answer it sends nothing. Presses during an unfinished one are ignored, not queued: the first one may have changed the state. Always available.
  - **sensor** "Scheduled shutdown": timestamp of the pending shutdown.

## Conventions

- Code, docs, examples and tests stay generic: no details of a particular developer's machine or network (host names, paths, addresses).
- Everything in the repository is in English. UI texts are translated to English and Polish.
- Follow the current Home Assistant developer documentation and quality scale rules where they apply to custom integrations.
- Feature branches and PRs into `main`, Conventional Commits, small and focused.
