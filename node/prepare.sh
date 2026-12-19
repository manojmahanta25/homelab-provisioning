#!/bin/bash
# Install containerd, Kubernetes and what Longhorn storage needs. Safe to run again after a failure.
set -euo pipefail
# shellcheck source=/dev/null
. /opt/provision/node.env

if systemctl is-enabled --quiet firewalld 2> /dev/null; then
  systemctl disable --now firewalld
fi

cat > /etc/modules-load.d/kubernetes.conf <<'CONF'
overlay
br_netfilter
nf_conntrack
iscsi_tcp
CONF
modprobe -a overlay br_netfilter nf_conntrack iscsi_tcp || {
  dnf install -y "kernel-modules-extra-$(uname -r)"
  modprobe -a overlay br_netfilter nf_conntrack iscsi_tcp
}
cat > /etc/sysctl.d/90-kubernetes.conf <<'CONF'
net.ipv4.ip_forward = 1
net.bridge.bridge-nf-call-iptables = 1
net.bridge.bridge-nf-call-ip6tables = 1
CONF
sysctl --system > /dev/null

# NetworkManager would otherwise take over the interfaces Calico creates.
cat > /etc/NetworkManager/conf.d/calico.conf <<'CONF'
[keyfile]
unmanaged-devices=interface-name:cali*;interface-name:vxlan.calico
CONF
systemctl reload NetworkManager

cat > /etc/yum.repos.d/provision-docker.repo <<CONF
[provision-docker]
name=Docker (for containerd)
baseurl=https://download.docker.com/linux/centos/$ROCKY_MAJOR/x86_64/stable
gpgcheck=1
gpgkey=https://download.docker.com/linux/centos/gpg
CONF
# The exclude line stops a routine "dnf upgrade" from upgrading Kubernetes.
cat > /etc/yum.repos.d/kubernetes.repo <<CONF
[kubernetes]
name=Kubernetes
baseurl=https://pkgs.k8s.io/core:/stable:/v$K8S_MINOR/rpm/
gpgcheck=1
gpgkey=https://pkgs.k8s.io/core:/stable:/v$K8S_MINOR/rpm/repodata/repomd.xml.key
exclude=kubelet kubeadm kubectl
CONF
dnf install -y --setopt=disable_excludes=kubernetes containerd.io \
  "kubelet-$K8S_VERSION" "kubeadm-$K8S_VERSION" "kubectl-$K8S_VERSION" \
  iscsi-initiator-utils nfs-utils

containerd config default | sed 's/SystemdCgroup = false/SystemdCgroup = true/' > /etc/containerd/config.toml
grep -q 'SystemdCgroup = true' /etc/containerd/config.toml
systemctl enable containerd kubelet
systemctl enable --now iscsid
systemctl restart containerd
