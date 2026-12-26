# The sandbox

Runs the code of agents, for the `code` tool. Each use gets a new Kata VM without a network. See
[ADR 0011](../../docs/adr/0011-sandbox.md) for why, and for what it does not protect against.

## What it needs

- Linux on x86_64 with KVM (`/dev/kvm`), systemd, and a running containerd, which Docker brings along.
- About 5 GB of disk, and 1.3 GB of free memory for each of its two VMs.

## Install

```sh
sudo deploy/sandbox/install.sh
sudo deploy/sandbox/test_host.py   # attacks it from the inside; every line must say PASS
```

This adds nerdctl and Kata Containers (`/usr/local/bin`, `/opt/kata`), a group and a service named `consuly-sandbox`, and an image
in containerd's own `consuly-sandbox` namespace. It does not change or restart Docker or containerd.

Then switch it on:

1. In `.env`, set `COMPOSE_FILE=compose.yaml:compose.sandbox.yaml`, and `CONSULY_SANDBOX_GID` to the number that the installer printed.
2. In `config/tools.toml`, set `[code]` to `approval` or `automatic`. Run `make up`.
3. Register workers with `"tools": ["code"]`.

For Python and Node packages that the image does not have, also switch on `[packages]` and register the workers with
`"tools": ["code", "packages"]`. See [ADR 0013](../../docs/adr/0013-packages.md).

To let workers look at the web pages they build, also switch on `[screenshot]`, set `images = true` for their model in
`config/models.toml`, and add `"screenshot"` to their tools. See [ADR 0014](../../docs/adr/0014-screenshots.md).

To run the app without a container, add your user to the group `consuly-sandbox` and sign in again. Members of the group
can run code in VMs, but cannot change how.

## Look after it

- Log: `journalctl -u consuly-sandbox`. It says when and how long, never what ran.
- After a change to the image or the runner, run `install.sh` again. For a new version of Kata or nerdctl, change the version and
  checksum in it, remove the old files, and run both commands again. Watch their security advisories.
- Remove: `sudo deploy/sandbox/uninstall.sh`. If nothing else uses them, also remove `/opt/kata`,
  `/usr/local/bin/containerd-shim-kata-v2`, `/usr/local/bin/nerdctl` and `/var/lib/nerdctl`.
