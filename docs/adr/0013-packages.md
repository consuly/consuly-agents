# 0013: Packages for agent code are downloaded outside the VM

Status: accepted, 2026-12-25

## Context

Agent code runs in a VM without a network ([0011](0011-sandbox.md)), so it could only use the packages in our image. We had planned
a filtering proxy to PyPI. But agent code could then send data out, for example in the names it asks for, and would run
install scripts with a network.

## Decision

**The VM keeps no network.** A new tool, `packages`, takes names with exact versions. pip downloads them and all they need elsewhere,
and the archives go into the VM with the next `code` request. `pip install` inside a command does not work.

**The result is a list that never changes**, with the SHA-256 of every archive. It is stored like other files
([0012](0012-stored-files.md)). `code` takes its identifier in `packages`, only if the tool `packages` made it: agents could write any list
into their own files. Prompts call it `package_list`, and it is refused in
`start_from`: in our first run, a model confused the two. Whoever approves the code can read exactly what it gets.

**The downloader** is a container without a network, secrets or a database, because pip reads files that strangers wrote. It never
installs or runs them: source packages are refused, since building them runs their code. The app reaches it over a Unix socket and
checks every SHA-256 itself.

**The exit** is a second container and the downloader's only way out. It opens connections to `pypi.org`,
`files.pythonhosted.org` and `registry.npmjs.org`, only on port 443 and only at public addresses. Both use our own image. pip comes with its base image, and
the downloader's image adds Node and npm, unmodified. The app gets no new dependency. npm has the
Artistic-2.0 licence, which is not on our list in [0005](0005-dependencies-and-licences.md). It is an exception for this image only,
which `make up` builds on the operator's computer and which we do not publish.

**For Node,** npm only resolves the versions, into a lockfile. We download the archives ourselves and check npm's SHA-512, so npm never opens
one. Packages from Git or other addresses are refused. The VM only unpacks them: install scripts never run, and it needs no npm.

**Limits:** releases at least seven days old, as for our own packages ([0005](0005-dependencies-and-licences.md)). 20 requested packages of each
kind, 400 with what they need, 100 MB, 350 MB unpacked. With `automatic`, only names on the admin's list, but what those need comes along.

**In the VM,** packages get a folder of their own. It is the only writable one from which compiled code can run, because many packages contain
some. That code is no more trusted than what the agent wrote.

## Consequences

- A malicious package that nobody found in seven days can run, but only in the VM. It can falsify the output and files of that use.
- Names and versions reach PyPI or npm. With `approval`, a person must notice a name that carries data.
- A flaw in pip or npm reaches the downloader and, through the exit, the registries. It can also give wrong archives for a new list.
- Python packages without a wheel for Linux do not work, nor Node packages that need their install script.
- Nobody checks the licences of these packages. They are not part of Consuly, but matter to those who ship what agents wrote.
- An old list needs the registry if its archives are no longer in the cache, which holds 2 GB.
