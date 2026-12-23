# ha-computer-link-integration

Home Assistant custom integration for HA Computer Link (`ha-computer-link` repository). `docs/protocol.md` there is the contract; this repository only implements the Home Assistant side of it. Change the contract first, then the code.

The program and the integration always have the same version number, raised in both repositories together.

## Fixed names

| What | Value |
|---|---|
| Domain | `ha_computer_link` |
| Path | `custom_components/ha_computer_link/` |
| Integration name | HA Computer Link |
| Addresses | `POST /api/ha_computer_link/pair`, `GET /api/ha_computer_link/connect` |

## Architecture

- The computer opens one WebSocket to Home Assistant and keeps it open. Home Assistant never connects to the computer and polls nothing.
- `views.py`: both addresses, in the order of checks from the protocol. `401` and `403` are returned, never raised: raising counts as a failed login and can ban the computer.
- `pairing.py`: codes of the open config flows (memory only) and the keys given out for them. The entry stores only the SHA-256 hash of the key.
- `config_flow.py`: shows the code in a progress step. Its last step is run by the browser or, 10 seconds later, by the integration, and must take effect once.
- `coordinator.py`: the connection, its commands and the state for the entities, which outlives a short interruption.
- `notifications.py`: turns a notification written for the companion app into what is sent to the computer and what the event contains.
- `services.py`: one `notify` action for each loaded entry, named after the entry.
- `protocol.py`: versions and validation of messages.

## Rules that are easy to break

- One config entry is one computer. The unique ID is the `agent_id`; entity and device IDs use the entry ID, because a replaced computer has another `agent_id`.
- Never queue or repeat a command, and keep `PARALLEL_UPDATES = 0`: a command must not reach the computer late.
- Don't reload the entry when the key, the `agent_id` or the MAC address changes: it aborts the open reauthentication.
- The handler of the WebSocket is cancelled when the connection breaks, so its `finally` must not await. Never wait for an old connection to close.
- The action that sends a notification never raises because of the computer or its data, and never waits: one script sends to several devices.
- Don't add a legacy notify platform for it. It would also register `notify.notify` when it comes first.
- The code and the key never appear in logs, diagnostics or addresses, the content of notifications never in logs or diagnostics.

## Conventions

- Code, docs, examples and tests stay generic: no details of a particular developer's machine or network (host names, paths, addresses).
- Everything in the repository is in English. UI texts are translated to English and Polish.
- Follow the current Home Assistant developer documentation and quality scale rules where they apply to custom integrations.
- Feature branches and PRs into `main`, Conventional Commits, small and focused.
