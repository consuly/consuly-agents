#!/bin/sh
# Installs the sandbox on this computer. Read README.md first, then run with sudo.
# Safe to run again, for example after a change to the image or the runner.
# Does not change or restart Docker or containerd.
set -eu
umask 022
here=$(cd "$(dirname "$0")" && pwd)
engine=${CONTAINER_ENGINE:-$(command -v docker || command -v podman)}
bin=/usr/local/bin
lib=/usr/local/lib/consuly-sandbox

kata_version=4.5.0
kata_url=https://github.com/kata-containers/kata-containers/releases/download/$kata_version/kata-static-$kata_version-amd64.tar.zst
kata_sum=959bbddf993cfb1d6ea2be6f1247f580d0ce6a27e6e1f63a9622b0cb751e10ad
nerdctl_version=2.4.3
nerdctl_url=https://github.com/containerd/nerdctl/releases/download/v$nerdctl_version/nerdctl-$nerdctl_version-linux-amd64.tar.gz
nerdctl_sum=d1a82bae6efc4f69bc00e891d958ff7b477b51d4b3c07ea257c00f35acfa1ddd

stop() { echo "$*" >&2; exit 1; }
[ "$(id -u)" = 0 ] || stop "run this with sudo"
[ "$(uname -m)" = x86_64 ] || stop "only x86_64 was tested"
[ -c /dev/kvm ] || stop "this computer has no /dev/kvm"
[ -S /run/containerd/containerd.sock ] || stop "containerd is not running"

work=$(mktemp -d /var/tmp/consuly-sandbox.XXXXXX)
trap 'rm -rf "$work"' EXIT
download() { # url sum file
  curl --fail --silent --show-error --location --proto '=https' --output "$3" "$1"
  echo "$2  $3" | sha256sum --check --quiet -
}

if [ ! -e $bin/nerdctl ]; then
  download "$nerdctl_url" "$nerdctl_sum" "$work/nerdctl.tar.gz"
  tar --no-same-owner -xzf "$work/nerdctl.tar.gz" -C $bin nerdctl
fi
$bin/nerdctl --version | grep -qF " $nerdctl_version" || stop "$bin/nerdctl is not version $nerdctl_version"

if [ ! -e /opt/kata ]; then
  echo "Downloading Kata Containers, 1 GB"
  download "$kata_url" "$kata_sum" "$work/kata.tar.zst"
  tar --zstd --no-same-owner -xf "$work/kata.tar.zst" -C / ./opt/kata
fi
[ -e $bin/containerd-shim-kata-v2 ] || ln -s /opt/kata/runtime-rs/bin/containerd-shim-kata-v2 $bin/
$bin/containerd-shim-kata-v2 --version | grep -qF "version: $kata_version" || stop "Kata is not version $kata_version"

"$engine" build -t consuly-sandbox:local -f "$here/image/Containerfile" "$here/image"
"$engine" save -o "$work/image.tar" consuly-sandbox:local
$bin/nerdctl --namespace consuly-sandbox load -i "$work/image.tar"

getent group consuly-sandbox >/dev/null || groupadd --system consuly-sandbox
install -D -m 755 "$here/runner.py" $lib/runner.py
install -m 644 "$here/consuly-sandbox.service" /etc/systemd/system/
systemctl daemon-reload
systemctl enable consuly-sandbox
# The folder of the socket stays, so an old socket would look like a service that is ready.
systemctl stop consuly-sandbox
rm -f /run/consuly-sandbox/runner.sock
systemctl start consuly-sandbox
echo "Starting a first VM to check its isolation"

tries=0
until [ -S /run/consuly-sandbox/runner.sock ] && systemctl is-active --quiet consuly-sandbox; do
  tries=$((tries + 1))
  [ $tries -lt 120 ] || { journalctl -u consuly-sandbox -n 20 --no-pager >&2; stop "the sandbox did not start"; }
  sleep 1
done
echo "The sandbox runs. For .env: CONSULY_SANDBOX_GID=$(getent group consuly-sandbox | cut -d: -f3)"
