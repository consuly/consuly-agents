# 0011: Agents run code in Kata VMs without a network

Status: accepted, 2026-12-25

## Context

Agents should write and test code. That code is as untrusted as the model and the pages it read. The
[threat model](../threat-model.md) asks for a decision on isolation before a tool runs code.

## Decision

**A VM for each use.** `code` writes files and runs one command in a new [Kata Containers](https://katacontainers.io)
VM with its own kernel. It has no network, no folder of the host and no secret. Its memory, CPU, processes and time are
limited, its system is read-only, and it is removed afterwards. Nothing leaves it but the exit code, the output and
small text files, which are untrusted like any tool result.

**A small runner.** Starting VMs takes root, and the app must not have it. A root service of our own,
[`deploy/sandbox/runner.py`](../../deploy/sandbox/runner.py), listens on a Unix socket that only one group may use. It takes files, a
command and a time limit. The image and every option are fixed in its code. It does not start if its first VM has our own kernel
or a network, so a wrong runtime cannot go unnoticed.

**Not OpenSandbox**, which we planned first. On Docker, it filters the network by sharing a network namespace with a second
container, and [Kata does not support that](https://github.com/kata-containers/kata-containers/blob/main/docs/Limitations.md). It
would have needed Kubernetes. Without a network there is nothing to filter.

**Not Docker** for the VMs. Kata recommends containerd with `nerdctl`. Docker is not changed or restarted.

**The same computer as the app.** That is simple, and enough for supervised tests. It is weaker than a separate host.

**Dependencies.** Kata Containers and nerdctl (both Apache-2.0) are installed on the host at fixed versions and checksums, not in
our image. Kata includes QEMU and a Linux kernel (both GPL-2.0). [0005](0005-dependencies-and-licences.md) refuses that licence
for what we ship, but these are separate programs that the installer downloads, and we neither change nor distribute them. The
app has no new dependency.

This changes rule 5 of the [architecture](../architecture.md): the model's own code may run, but only in the sandbox. Everything
outside it still needs a request, a decision and tested code.

## Consequences

- A flaw in KVM, QEMU or Kata would reach the computer that also holds the app, the database and the keys. With confidential data,
  use a separate host.
- Packages cannot be installed. The image has the common ones. Registries need a filtering proxy and a new decision.
- A VM keeps nothing. What agents pass on is stored outside it: see [0012](0012-stored-files.md).
- A VM needs about eight seconds to start and 220 MB, plus what the code uses. Two run at a time.
- Kata 4.5.0 [ignores the limit for processes](https://github.com/kata-containers/kata-containers/issues/13824), so we use `nproc`, a
  limit for each user, which code without root rights cannot raise.
- A pause does not stop a running command. It ends at its time limit, like every other action.
- Somebody has to update Kata and nerdctl: no package manager does it.
