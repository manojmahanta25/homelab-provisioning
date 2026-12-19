#!/bin/bash
# Run prepare.sh twice in a Rocky container, with the real package sources.
# Only the kernel and systemd commands are faked.
# Usage: tests/prepare-in-rocky.sh ROCKY_MAJOR K8S_VERSION
set -euo pipefail
export MSYS_NO_PATHCONV=1
here=$(cd "$(dirname "$0")/.." && { pwd -W 2> /dev/null || pwd; })
docker run --rm -i -v "$here/node:/src:ro" "rockylinux/rockylinux:$1" bash -s "$1" "$2" <<'INNER'
set -euo pipefail
for c in systemctl modprobe sysctl; do
  printf '#!/bin/sh\nexit 0\n' > "/usr/local/sbin/$c"
  chmod +x "/usr/local/sbin/$c"
done
export PATH=/usr/local/sbin:$PATH
mkdir -p /opt/provision /etc/sysctl.d /etc/NetworkManager/conf.d /etc/modules-load.d
printf 'ROCKY_MAJOR=%s\nK8S_VERSION=%s\nK8S_MINOR=%s\n' "$1" "$2" "${2%.*}" > /opt/provision/node.env
bash /src/prepare.sh > /tmp/log 2>&1 && bash /src/prepare.sh >> /tmp/log 2>&1 || { tail -20 /tmp/log; exit 1; }
[[ $(kubeadm version -o short) == "v$2" ]]
[[ $(kubelet --version) == "Kubernetes v$2" ]]
containerd config dump | grep 'SystemdCgroup = true'
rpm -q iscsi-initiator-utils nfs-utils
for m in overlay br_netfilter nf_conntrack iscsi_tcp; do
  grep -qx "$m" /etc/modules-load.d/kubernetes.conf || { echo "$m is not loaded at boot"; exit 1; }
done
echo "Rocky $1 with Kubernetes $2: OK ($(containerd --version | cut -d' ' -f3))"
INNER
