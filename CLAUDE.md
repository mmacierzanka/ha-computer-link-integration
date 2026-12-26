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
- `systems.py`: the operating systems of one computer. The only place that knows where the entry keeps them.
- `config_flow.py`: shows the code in a progress step. Its last step is run by the browser or, 10 seconds later, by the integration, and must take effect once.
- `coordinator.py`: the connection, its commands and the state for the entities, which outlives a short interruption.
- `notifications.py`: turns a notification written for the companion app into what is sent to the computer and what the event contains.
- `services.py`: one `notify` action for each loaded entry, named after the entry.
- `protocol.py`: versions and validation of messages.

## Rules that are easy to break

- One config entry is one computer with one or several systems (dual boot). The unique ID is the `agent_id` of the first one; entity and device IDs use the entry ID, because the first system can be replaced or removed.
- An `agent_id` is at most once in all entries. Look for it with `async_find_entry`: Home Assistant knows only the unique IDs. Read and write systems only with the functions of `systems.py`. Two things use the entry directly: a new one is created with its first system, and `CONF_KEY_HASH in entry.data` tells whether any system is still paired.
- The buttons **Restart into …** belong to the `button_id` of a system, never to its name, `agent_id` or place in the list, so that their entity IDs stay. `coordinator.async_entry_updated` runs after every change of the entry: it shows the new names and sends `hello` again.
- 0.5.0 must still work with the first system after a downgrade, so its fields stay where they are and there is no migration.
- Never queue or repeat a command, and keep `PARALLEL_UPDATES = 0`: a command must not reach the computer late.
- Don't reload the entry when its systems or the MAC address change: it aborts the open reauthentication.
- The handler of the WebSocket is cancelled when the connection breaks, so its `finally` must not await. Never wait for an old connection to close.
- The action that sends a notification never raises because of the computer or its data, and never waits: one script sends to several devices.
- Don't add a legacy notify platform for it. It would also register `notify.notify` when it comes first.
- The code and the key never appear in logs, diagnostics or addresses, the content of notifications never in logs or diagnostics.

## Conventions

- Code, docs, examples and tests stay generic: no details of a particular developer's machine or network (host names, paths, addresses).
- Everything in the repository is in English. UI texts are translated to English and Polish.
- Never inflect "Home Assistant" in Polish translations.
- Follow the current Home Assistant developer documentation and quality scale rules where they apply to custom integrations.
- Feature branches and PRs into `main`, Conventional Commits, small and focused.
